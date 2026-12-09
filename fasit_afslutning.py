from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import configuration as cfg
from q_fasit.api.borger import (
    hent_borger_id,
    hent_borgeroverblik_beskaeftigelse,
    opret_borgeropgave,
)
from q_fasit.api.client import FasitApiClient
from q_fasit.api.brugere_og_organisationer import hent_bruger_via_id

from fasit_sag import _fasit_api
from fasit_sag import _fasit_nu
from fasit_sag import _hent_fasit_sag
from fasit_sag import _json_objekter
from fasit_sag import _uuid
from procesdata import required_text
from datetime import datetime, timedelta, timezone
from q_haderslev_vbo.automation_server.ats_update_item_data import update_item_data


async def hent_fasit_borgeroverblik(
    api_client: FasitApiClient,
    cpr: str,
) -> tuple[str, dict[str, Any]]:
    """Returnerer borgerens FASIT-id og det rå borgeroverblik."""
    citizen_id = await hent_borger_id(
        api_client,
        cpr,
        opret_borger_hvis_ikke_findes=False,
    )
    overblik = await hent_borgeroverblik_beskaeftigelse(
        api_client,
        citizen_id,
    )
    return citizen_id, overblik


async def opret_afsluttende_fasit_opgave(
    api_client: FasitApiClient,
    *,
    citizen_id: str,
    case_id: str,
    case_type: str,
    sagsbehandler_id: str,
) -> dict[str, Any]:
    """Opretter opgaven på den sag, processen allerede har matchet."""
    if not cfg.FASIT_ENABLED:
        raise RuntimeError("FASIT er ikke aktiveret i configuration.py.")

    try:
        category_id = str(UUID(cfg.FASIT_TASK_CATEGORY_ID.strip()))
    except ValueError as error:
        raise RuntimeError(
            "Indsæt kategoriens UUID for 'Besked til journalisering' "
            "i FASIT_TASK_CATEGORY_ID."
        ) from error

    bruger = await hent_bruger_via_id(api_client, sagsbehandler_id)

    if bruger["isDisabled"]:
        raise ValueError("Sagens sagsbehandler er deaktiveret i FASIT.")

    team_id = bruger.get("teamId")
    if not team_id:
        raise ValueError("Sagens sagsbehandler har ikke et team i FASIT.")

    return await opret_borgeropgave(
        api_client,
        citizen_id=citizen_id,
        case_id=case_id,
        case_type=case_type,
        responsible_case_worker_id=sagsbehandler_id,
        responsible_team_id=team_id,
        category_id=category_id,
        titel=cfg.FASIT_TASK_TITLE,
        forfaldsdato=datetime.now(ZoneInfo(cfg.FASIT_TASK_TIMEZONE)).date(),
        beskrivelse=cfg.FASIT_TASK_DESCRIPTION,
        task_status=cfg.FASIT_TASK_STATUS,
    )


async def _opret_afsluttende_opgave(item, client, citizen_id, sag):
    from q_fasit.api.borger import hent_borgeropgaver_metadata, opret_borgeropgave
    from q_fasit.api.brugere_og_organisationer import hent_bruger_via_id

    case_id = _uuid(sag.get("caseId"), "caseId")
    case_type = required_text(sag, "caseTypeName")
    worker_id = _uuid(sag.get("responsibleCaseworkerId"), "responsibleCaseworkerId")
    category_id = _uuid(cfg.FASIT_TASK_CATEGORY_ID, "FASIT_TASK_CATEGORY_ID")

    fasit = item.data.get("box", {}).get("fasit", {})
    if fasit.get("task_creation_pending"):
        raise RuntimeError("Et tidligere opgavekald er uafklaret. Kontrollér FASIT før genkørsel.")

    bruger = await hent_bruger_via_id(client, worker_id)
    if bruger.get("isDisabled") is not False:
        raise ValueError("Sagens sagsbehandler er ikke aktiv i FASIT.")
    if not bruger.get("teamId"):
        raise ValueError("Sagens sagsbehandler har ikke et team i FASIT.")
    team_id = _uuid(bruger["teamId"], "teamId")

    metadata = await hent_borgeropgaver_metadata(client, citizen_id)
    eksisterende_ids = {
        str(post["id"]).strip().casefold()
        for post in _json_objekter(metadata)
        if post.get("id")
    }

    update_item_data(
        item.data,
        item=item,
        box_field="fasit",
        box_updates={"task_creation_pending": True, "case_id": case_id},
    )

    try:
        opgave = await opret_borgeropgave(
            api_client=client,
            citizen_id=citizen_id,
            case_id=case_id,
            case_type=case_type,
            responsible_case_worker_id=worker_id,
            responsible_team_id=team_id,
            category_id=category_id,
            titel=cfg.FASIT_TASK_TITLE,
            forfaldsdato=_fasit_nu().date() + timedelta(days=cfg.FASIT_TASK_DUE_DAYS),
            beskrivelse=cfg.FASIT_TASK_DESCRIPTION,
            task_status=cfg.FASIT_TASK_STATUS,
            bekraeft_foer_oprettelse=False,  # Processen bruger sin egen test_stop-menu.
        )

        if _uuid(opgave.get("caseId"), "opgavens caseId") != case_id:
            raise RuntimeError("Opgaven blev ikke bekræftet på den rigtige sag.")

        task_id = _uuid(opgave.get("id"), "opgavens id")
        if task_id in eksisterende_ids:
            raise RuntimeError("Efterkontrollen matchede en eksisterende opgave.")
    except Exception as error:
        raise RuntimeError(
            "Opgavekaldet er uafklaret. Kontrollér FASIT før genkørsel."
        ) from error

    return task_id


async def opret_fasit_opgave(item, sharepoint_data):
    # Et bekræftet ID fra en tidligere kørsel må ikke udløse en ny opgave.
    fasit = item.data.get("box", {}).get("fasit", {})
    if fasit.get("task_creation_pending"):
        raise RuntimeError("Et tidligere opgavekald er uafklaret. Kontrollér FASIT før genkørsel.")
    if fasit.get("task_id"):
        return _uuid(fasit["task_id"], "opgavens id")
    async with _fasit_api() as client:
        citizen_id, sag = await _hent_fasit_sag(client, item, sharepoint_data)
        return await _opret_afsluttende_opgave(item, client, citizen_id, sag)
