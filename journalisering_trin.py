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

def klargoer_sagsaktbilag(
    filer: dict[str, bytes], mappe: Path
) -> dict[str, list[Path]]:
    """Klargør originalfiler og PDF-bilag fra .msg uden at kalde Fasit."""
    mappe.mkdir(parents=True, exist_ok=True)
    bilag_pr_kilde = {}
    optagne_pdfnavne = set()

    for navn, indhold in filer.items():
        if (
            not navn
            or "/" in navn
            or "\\" in navn
            or any(ord(tegn) < 32 for tegn in navn)
            or Path(navn).suffix.casefold() not in {".msg", ".pdf"}
        ):
            raise ValueError(f"Ugyldigt filnavn til journalisering: {navn!r}")

        # Fasit viser også en .msg som .pdf efter konvertering.
        fasit_navn = Path(navn).with_suffix(".pdf").name.casefold()
        if fasit_navn in optagne_pdfnavne:
            raise ValueError(
                f"To SharePoint-filer får samme PDF-navn i Fasit: {navn!r}."
            )
        optagne_pdfnavne.add(fasit_navn)

        sti = mappe / navn
        with sti.open("xb") as fil:
            fil.write(indhold)
        bilag_pr_kilde[navn] = [sti]

    for navn, indhold in filer.items():
        if Path(navn).suffix.casefold() != ".msg":
            continue

        from extract_msg import openMsg

        try:
            mail = openMsg(indhold)
            try:
                for nr, bilag in enumerate(mail.attachments, start=1):
                    bilagsnavn = (
                        getattr(bilag, "longFilename", None)
                        or getattr(bilag, "shortFilename", None)
                        or ""
                    )
                    # Brug kun filnavnet, aldrig en sti fra mailen.
                    bilagsnavn = bilagsnavn.replace("\\", "/").rsplit("/", 1)[-1]
                    bilagsnavn = bilagsnavn.strip()
                    pdf = bilag.data
                    har_pdf_endelse = bilagsnavn.casefold().endswith(".pdf")
                    har_pdf_indhold = isinstance(pdf, bytes) and pdf.startswith(b"%PDF-")

                    if not har_pdf_endelse and not har_pdf_indhold:
                        continue
                    if not har_pdf_indhold:
                        raise ValueError(f"Bilag {nr} har ikke et gyldigt PDF-hoved.")

                    if not har_pdf_endelse or any(ord(t) < 32 for t in bilagsnavn):
                        bilagsnavn = f"{Path(navn).stem} - bilag {nr}.pdf"

                    kandidat = bilagsnavn
                    suffix = 2
                    while kandidat.casefold() in optagne_pdfnavne:
                        kandidat = f"{Path(bilagsnavn).stem} ({suffix}).pdf"
                        suffix += 1

                    sti = mappe / kandidat
                    with sti.open("xb") as fil:
                        fil.write(pdf)
                    optagne_pdfnavne.add(kandidat.casefold())
                    bilag_pr_kilde[navn].append(sti)
            finally:
                mail.close()
        except Exception as fejl:
            raise ValueError(
                f"Kunne ikke udtrække PDF-bilag fra {navn!r}. "
                "Sagsakterne er ikke sendt til Fasit."
            ) from fejl

    return bilag_pr_kilde


async def journaliser_sagsakter(
    item, session, page, sharepoint_data, state_prefix
) -> dict[str, bytes]:
    """Journalisér nye kildefiler og deres PDF-bilag på ét Fasit-notat."""
    from hashlib import sha256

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
    nye_filer = {}
    for navn, indhold in filer.items():
        filstate = state_prefix + navn
        kvittering = kvitteringer.get(filstate, {})
        tidligere_hash = kvittering.get("kilde_sha256")
        if tidligere_hash and tidligere_hash != sha256(indhold).hexdigest():
            raise ValueError(
                f"Den journaliserede fil {navn!r} er ændret på SharePoint. "
                "Kontrollér filen manuelt før afslutning."
            )
        if not _har_state(item, filstate) and not kvittering.get("journal_id"):
            nye_filer[navn] = indhold

    if not nye_filer:
        return filer

    institution = required_text(sharepoint_data, cfg.FIELD_INSTITUTION)
    titel = f"{cfg.FASIT_JOURNAL_TITLE_PREFIX} {institution}"
    sagstekst = required_text(sharepoint_data, cfg.FIELD_CASE_TYPE_AND_DATE)

    with TemporaryDirectory(prefix="fasit-sagsakter-") as temp:
        bilag_pr_kilde = await asyncio.to_thread(
            klargoer_sagsaktbilag, nye_filer, Path(temp)
        )
        stier = [sti for bilag in bilag_pr_kilde.values() for sti in bilag]

        async with _fasit_api() as client:
            citizen_id, sag = await _hent_fasit_sag(client, item, sharepoint_data)
            case_id = _uuid(sag.get("caseId"), "caseId")

        await launch_fasit(
            page=page, session=session, credential_name=cfg.FASIT_CREDENTIAL_NAME
        )
        nu = _fasit_nu()

        # Behold spærren, hvis Fasit ikke giver en entydig kvittering.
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

    if not resultat.get("journal_id"):
        raise RuntimeError(
            "Ingen gemmekvittering fra Fasit. Kontrollér notatet før genkørsel."
        )
    journal_id = _uuid(resultat["journal_id"], "journal_id")
    if UUID(journal_id).int == 0:
        raise RuntimeError("Fasit returnerede et tomt journal-id.")

    bilag = resultat.get("attachments")
    if (
        resultat.get("attachment_count") != len(stier)
        or not isinstance(bilag, list)
        or not all(isinstance(post, dict) for post in bilag)
        or [post.get("file_name") for post in bilag] != [sti.name for sti in stier]
    ):
        raise RuntimeError(
            "Fasit-svaret matcher ikke de forventede bilag. "
            "Kontrollér notatet før genkørsel."
        )

    bilag_pr_navn = {post["file_name"]: post for post in bilag}
    for navn, kildens_stier in bilag_pr_kilde.items():
        kvitteringer[state_prefix + navn] = {
            "journal_id": journal_id,
            "case_id": case_id,
            "file_name": navn,
            "fasit_file_name": bilag_pr_navn[navn].get("fasit_file_name"),
            "kilde_sha256": sha256(nye_filer[navn]).hexdigest(),
            "bilag": [
                {
                    "file_name": sti.name,
                    "fasit_file_name": bilag_pr_navn[sti.name].get("fasit_file_name"),
                }
                for sti in kildens_stier
            ],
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
    # Returnér kun SharePoint-originalerne til state- og slettekontrollen.
    return filer


async def journaliser_digitalt_samtykke(
    item,
    session,
    page,
    sharepoint_data,
    state_prefix,
) -> bool:
    """
    Journaliserer samtykke i Fasit.

    Understøtter:
    - Digitalt samtykke
    - Mundtligt/skriftligt samtykke

    Samtykket hentes altid fra SharePoint gennem
    myndighed.hent_samtykke_som_pdf().

    Funktionen genbruger eksisterende Fasit-journalisering
    med filspecifikke states og kvitteringer.
    """

    # ==========================================================
    # HENT SAMTYKKEDOKUMENT FRA SHAREPOINT
    # ==========================================================

    navn, pdf = await asyncio.to_thread(
        myndighed.hent_samtykke_som_pdf,
        item,
    )

    # ==========================================================
    # FIND FASIT-SAGEN
    # ==========================================================

    async with _fasit_api() as client:

        citizen_id, sag = await _hent_fasit_sag(
            client,
            item,
            sharepoint_data,
        )

        case_id = _uuid(
            sag.get("caseId"),
            "caseId",
        )

        # ======================================================
        # JOURNALISER SAMTYKKET
        # ======================================================

        await _journaliser_sagsakter(
            item,
            session,
            page,
            sharepoint_data,
            citizen_id,
            case_id,
            {navn: pdf},
            state_prefix=state_prefix,
            title_prefix=cfg.FASIT_CONSENT_JOURNAL_TITLE_PREFIX,
        )

    return True

