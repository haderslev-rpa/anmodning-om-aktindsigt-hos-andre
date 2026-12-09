"""Journalisering i Fasit med filspecifikke checkpoints."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID
from fasit_sag import _fasit_api
from fasit_sag import _fasit_nu
from procesdata import _har_state
from fasit_sag import _hent_fasit_sag
from sharepoint_aktindsigt import _hent_msg_filer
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


async def journaliser_sagsakter(item, session, page, sharepoint_data, state_prefix):
    filer = await asyncio.to_thread(_hent_msg_filer, sharepoint_data)
    if not filer:
        raise ValueError("SharePoint viser modtagne sagsakter, men der er ingen mailbilag.")
    async with _fasit_api() as client:
        citizen_id, sag = await _hent_fasit_sag(client, item, sharepoint_data)
        await _journaliser_sagsakter(
            item, session, page, sharepoint_data, citizen_id,
            _uuid(sag.get("caseId"), "caseId"), filer, state_prefix=state_prefix,
            title_prefix=cfg.FASIT_JOURNAL_TITLE_PREFIX,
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

