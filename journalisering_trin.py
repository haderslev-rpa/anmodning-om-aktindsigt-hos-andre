"""Journalisering i Fasit med filspecifikke checkpoints."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID
from fasit_sag import _fasit_api
from fasit_sag import _fasit_nu
from procesdata import _har_state
from fasit_sag import _hent_fasit_sag
from sharepoint_aktindsigt import hent_klassificerede_vedhaeftninger
from fasit_sag import _uuid
import asyncio
import configuration as cfg
import brev_til_virksomhed_myndighed as myndighed
from procesdata import required_text
from q_haderslev_vbo.automation_server.ats_update_item_data import update_item_data


def _journal_titel(sharepoint_data, navn, prefix):
    item_id = required_text(sharepoint_data, cfg.FIELD_ID)
    return " ".join(f"{prefix} {item_id}: {navn}".split())


async def _journaliser_sagsakter(item, session, page, sharepoint_data,
                               citizen_id, case_id, filer, *, state_prefix, title_prefix):
    from q_fasit.functionality.journal_og_dokumenter_opret import nyt_journalnotat
    from q_fasit.functionality.launch import launch_fasit

    sag = required_text(sharepoint_data, cfg.FIELD_CASE_TYPE_AND_DATE)
    fasit = item.data.setdefault("box", {}).setdefault("fasit", {})
    if fasit.get("journal_pending"):
        raise RuntimeError("Tidligere journalisering er uafklaret. Kontrollér journalen i FASIT før genkørsel.")

    logget_ind = False
    for navn, indhold in filer.items():
        state = state_prefix + navn
        if _har_state(item, state):
            continue
        titel = _journal_titel(sharepoint_data, navn, title_prefix)
        if not logget_ind:
            await launch_fasit(page=page, session=session,
                               credential_name=cfg.FASIT_CREDENTIAL_NAME)
            logget_ind = True
        nu = _fasit_nu()
        with TemporaryDirectory(prefix="fasit-sagsakt-") as temp:
            sti = Path(temp) / navn
            sti.write_bytes(indhold)
            update_item_data(item.data, item=item, box_field="fasit",
                             box_updates={"journal_pending": titel})
            resultat = await nyt_journalnotat(
                page=page, session=session, documents=[sti],
                citizen_id=citizen_id, titel=titel, sag=sag,
                notattype=cfg.FASIT_JOURNAL_NOTE_TYPE,
                kilde=cfg.FASIT_JOURNAL_SOURCE, notat=cfg.FASIT_JOURNAL_TEXT,
                haendelsesdato=nu.strftime("%d-%m-%Y"),
                haendelsestidspunkt=nu.strftime("%H:%M"),
            )
        journal_id = resultat.get("journal_id")
        if not journal_id:
            raise RuntimeError(
                f"Ingen FASIT-gemmekvittering ({resultat.get('reason') or 'ukendt'}). "
                "Notatet kan være gemt. Kontrollér journalen før genkørsel."
            )
        journal_id = _uuid(journal_id, "journal_id")
        if UUID(journal_id).int == 0:
            raise RuntimeError("FASIT returnerede et tomt journal-id.")
        bilag = resultat.get("attachments")
        if (resultat.get("attachment_count") != 1 or not isinstance(bilag, list)
                or len(bilag) != 1 or not isinstance(bilag[0], dict)
                or bilag[0].get("file_name") != navn):
            raise RuntimeError("FASIT-kvitteringen matcher ikke det forventede bilag.")
        kvitteringer = dict(fasit.get("journal_kvitteringer", {}))
        kvitteringer[state] = {"journal_id": journal_id, "case_id": case_id,
                                "file_name": navn, "fasit_file_name": bilag[0].get("fasit_file_name")}
        # Filspecifikt checkpoint: ID og state gemmes i samme ATS-opdatering.
        update_item_data(item.data, item=item, box_field="fasit",
                         box_updates={"journal_pending": None, "journal_kvitteringer": kvitteringer},
                         state=state)


async def journaliser_sagsakter(
    item, session, page, sharepoint_data, state_prefix
) -> dict[str, bytes]:
    """Gem alle nye sagsakter på ét notat. Returnér alle fundne sagsakter."""
    from q_fasit.functionality.journal_og_dokumenter_opret import nyt_journalnotat
    from q_fasit.functionality.launch import launch_fasit

    fasit = item.data.setdefault("box", {}).setdefault("fasit", {})
    if fasit.get("journal_pending"):
        raise RuntimeError(
            "Tidligere journalisering er uafklaret. Kontrollér Fasit før genkørsel."
        )

    grupper = await asyncio.to_thread(
        hent_klassificerede_vedhaeftninger, sharepoint_data
    )
    filer = grupper["sagsakter"]
    if not filer:
        raise ValueError(
            "Modtaget sagsakter er sat til Ja, men der er ingen modtagne "
            ".msg- eller PDF-filer på SharePoint-linjen."
        )

    kvitteringer = dict(fasit.get("journal_kvitteringer", {}))
    nye_filer = {
        navn: indhold
        for navn, indhold in filer.items()
        if not _har_state(item, state_prefix + navn)
        and not kvitteringer.get(state_prefix + navn, {}).get("journal_id")
    }
    if not nye_filer:
        return filer

    institution = required_text(sharepoint_data, cfg.FIELD_INSTITUTION)
    titel = f"{cfg.FASIT_JOURNAL_TITLE_PREFIX} {institution}"
    sagstekst = required_text(sharepoint_data, cfg.FIELD_CASE_TYPE_AND_DATE)

    async with _fasit_api() as client:
        citizen_id, sag = await _hent_fasit_sag(client, item, sharepoint_data)
        case_id = _uuid(sag.get("caseId"), "caseId")

    await launch_fasit(
        page=page, session=session, credential_name=cfg.FASIT_CREDENTIAL_NAME
    )
    nu = _fasit_nu()

    with TemporaryDirectory(prefix="fasit-sagsakter-") as temp:
        stier = []
        for navn, indhold in nye_filer.items():
            sti = Path(temp) / navn
            sti.write_bytes(indhold)
            stier.append(sti)

        # Gem spærren før Fasit-kaldet. Fjern den kun ved bekræftet gemning.
        update_item_data(
            item.data,
            item=item,
            box_field="fasit",
            box_updates={"journal_pending": titel},
        )

        resultat = await nyt_journalnotat(
            page=page,
            session=session,
            documents=stier,
            citizen_id=citizen_id,
            titel=titel,
            sag=sagstekst,
            notattype=cfg.FASIT_JOURNAL_NOTE_TYPE,
            kilde=cfg.FASIT_JOURNAL_SOURCE,
            notat=cfg.FASIT_JOURNAL_TEXT,
            haendelsesdato=nu.strftime("%d-%m-%Y"),
            haendelsestidspunkt=nu.strftime("%H:%M"),
        )

    journal_id = _uuid(resultat.get("journal_id"), "journal_id")
    if UUID(journal_id).int == 0:
        raise RuntimeError("Fasit returnerede et tomt journal-id.")

    bilag = resultat.get("attachments")
    if (
        resultat.get("attachment_count") != len(stier)
        or not isinstance(bilag, list)
        or not all(isinstance(post, dict) for post in bilag)
        or [post.get("file_name") for post in bilag] != list(nye_filer)
    ):
        raise RuntimeError(
            "Fasit-svaret matcher ikke de forventede bilag. "
            "Kontrollér notatet før genkørsel."
        )

    for post in bilag:
        navn = post["file_name"]
        kvitteringer[state_prefix + navn] = {
            "journal_id": journal_id,
            "case_id": case_id,
            "file_name": navn,
            "fasit_file_name": post.get("fasit_file_name"),
        }

    update_item_data(
        item.data,
        item=item,
        box_field="fasit",
        box_updates={
            "journal_pending": None,
            "journal_kvitteringer": kvitteringer,
        },
    )
    return filer


async def journaliser_digitalt_samtykke(item, session, page, sharepoint_data, state_prefix):
    navn = cfg.SIGNED_CONSENT_FILE_NAME
    pdf = await asyncio.to_thread(myndighed.hent_pdf_fra_sharepoint, item, navn)
    async with _fasit_api() as client:
        citizen_id, sag = await _hent_fasit_sag(client, item, sharepoint_data)
        await _journaliser_sagsakter(
            item, session, page, sharepoint_data, citizen_id,
            _uuid(sag.get("caseId"), "caseId"), {navn: pdf},
            state_prefix=state_prefix, title_prefix=cfg.FASIT_CONSENT_JOURNAL_TITLE_PREFIX,
        )
    return True

