"""Journalisering i Fasit med filspecifikke checkpoints."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from fasit_sag import _fasit_api
from fasit_sag import _fasit_liste
from fasit_sag import _fasit_nu
from fasit_sag import _fasit_stier
from procesdata import _har_state
from fasit_sag import _hent_fasit_sag
from sharepoint_trin import _hent_msg_filer
from fasit_sag import _uuid
from fasit_sag import _vaerdi
import asyncio
import configuration as cfg
import brev_til_virksomhed_myndighed as myndighed
from procesdata import required_text
from q_haderslev_vbo.automation_server.ats_update_item_data import update_item_data


def _journal_titel(sharepoint_data, navn, prefix):
    item_id = required_text(sharepoint_data, cfg.FIELD_ID)
    return " ".join(f"{prefix} {item_id}: {navn}".split())


def _journal_bekraeftet(journal, stier, case_id, titel, navn):
    poster = [post for post in _fasit_liste(journal, stier["rows"])
              if _vaerdi(post, stier["title"]) == titel]
    if not poster:
        return False
    if len(poster) != 1 or _uuid(_vaerdi(poster[0], stier["case_id"]), "notatets sags-id") != case_id:
        raise RuntimeError("Notatets titel er ikke entydig på den forventede FASIT-sag.")
    bilag = _fasit_liste(poster[0], stier["attachments"])
    if sum(_vaerdi(fil, stier["file_name"]) == navn for fil in bilag) != 1:
        raise RuntimeError("Det forventede bilag kunne ikke bekræftes på notatet.")
    return True


async def _journaliser_sagsakter(item, client, session, page, sharepoint_data,
                               citizen_id, case_id, filer, *, state_prefix, title_prefix):
    from q_fasit.api.borger import JOURNAL_OG_DOKUMENTER
    from q_fasit.functionality.journal_og_dokumenter_opret import nyt_journalnotat
    from q_fasit.functionality.launch import launch_fasit

    stier = _fasit_stier("FASIT_JOURNAL_FIELDS", "rows", "case_id", "title",
                         "attachments", "file_name")
    journal = await JOURNAL_OG_DOKUMENTER(client, citizen_id)
    logget_ind = False
    for navn, indhold in filer.items():
        titel = _journal_titel(sharepoint_data, navn, title_prefix)
        state = state_prefix + navn
        fasit = item.data.get("box", {}).get("fasit", {})
        if not _journal_bekraeftet(journal, stier, case_id, titel, navn):
            if _har_state(item, state):
                raise RuntimeError("Sagsakten blev ikke fundet i journalen på den forventede sag.")
            if fasit.get("journal_pending"):
                raise RuntimeError("En tidligere journalisering er uafklaret. Kontrollér journalen før genkørsel.")
            sag = required_text(sharepoint_data, cfg.FIELD_CASE_TYPE_AND_DATE)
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
            if resultat.get("journal_created") is not True or resultat.get("attachment_count") != 1:
                raise RuntimeError("FASIT bekræftede ikke oprettelse med ét bilag.")
            journal = await JOURNAL_OG_DOKUMENTER(client, citizen_id)
            if not _journal_bekraeftet(journal, stier, case_id, titel, navn):
                raise RuntimeError("Det nye journalnotat er endnu ikke bekræftet på den forventede sag.")
        fasit = item.data.get("box", {}).get("fasit", {})
        ryd_pending = fasit.get("journal_pending") == titel
        if ryd_pending or not _har_state(item, state):
            update_item_data(item.data, item=item, box_field="fasit",
                             box_updates={"journal_pending": None} if ryd_pending else None,
                             state=None if _har_state(item, state) else state)


async def journaliser_sagsakter(item, session, page, sharepoint_data, state_prefix):
    filer = await asyncio.to_thread(_hent_msg_filer, sharepoint_data)
    if not filer:
        raise ValueError("SharePoint viser modtagne sagsakter, men der er ingen mailbilag.")
    async with _fasit_api() as client:
        citizen_id, sag = await _hent_fasit_sag(client, item, sharepoint_data)
        await _journaliser_sagsakter(
            item, client, session, page, sharepoint_data, citizen_id,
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
            item, client, session, page, sharepoint_data, citizen_id,
            _uuid(sag.get("caseId"), "caseId"), {navn: pdf},
            state_prefix=state_prefix, title_prefix=cfg.FASIT_CONSENT_JOURNAL_TITLE_PREFIX,
        )
    return True
