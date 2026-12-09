"""Fælles Fasit-opslag til journalisering og afslutning."""
from __future__ import annotations

from uuid import UUID
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager
import configuration as cfg
from datetime import datetime, timedelta, timezone
import os
from procesdata import parse_utc_datetime
from procesdata import required_text
from q_haderslev_vbo.automation_server.ats_update_item_data import update_item_data


def _fasit_nu():
    return datetime.now(ZoneInfo("Europe/Copenhagen"))


def _uuid(value, field):
    try:
        return str(UUID(str(value).strip()))
    except (ValueError, TypeError) as error:
        raise RuntimeError(f"FASIT-feltet {field} mangler et gyldigt UUID.") from error


def _vaerdi(data, sti):
    """Læs en konfigureret, punktsepareret JSON-sti. Tom sti betyder roden."""
    for key in sti.split(".") if sti else ():
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _json_objekter(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _json_objekter(child)
    elif isinstance(value, list):
        for child in value:
            yield from _json_objekter(child)


def _fasit_liste(data, sti):
    rows = _vaerdi(data, sti)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("Den konfigurerede FASIT-JSON-sti gav ikke en liste af objekter.")
    return rows


def _fasit_stier(indstilling, *felter):
    stier = getattr(cfg, indstilling, {})
    if any(field not in stier or not isinstance(stier[field], str) for field in felter):
        raise RuntimeError(f"Udfyld de verificerede JSON-stier i {indstilling}.")
    if any(not stier[field].strip() for field in felter if field != "rows"):
        raise RuntimeError(f"Udfyld de verificerede JSON-stier i {indstilling}.")
    return stier


@asynccontextmanager
async def _fasit_api():
    from q_fasit.api.client import FasitApiClient
    from q_fasit.api.token_manager import FasitTokenManager

    tokens = FasitTokenManager(
        credential_name=cfg.FASIT_CREDENTIAL_NAME,
        headless=os.getenv("HEADLESS", "true").strip().lower() == "true",
    )
    client = FasitApiClient(token_manager=tokens)
    try:
        yield client
    finally:
        try:
            await client.close()
        finally:
            await tokens.close()


async def _hent_eller_gem_citizen_id(client, item) -> str:
    """Genbruger borger-ID, når det hører til det aktuelle CPR."""
    from q_fasit.api.borger import hent_borger_id
    from q_fasit.utils import normalize_cpr

    box = item.data["box"]
    sharepoint_data = box["sharepoint"]
    cpr = normalize_cpr(required_text(sharepoint_data, cfg.FIELD_CPR))

    citizen_id = box.get("citizen_id")
    if citizen_id and box.get("citizen_id_cpr") == cpr:
        return _uuid(citizen_id, "citizen_id")

    citizen_id = _uuid(
        await hent_borger_id(
            api_client=client,
            cpr=cpr,
            opret_borger_hvis_ikke_findes=False,
        ),
        "citizen_id",
    )

    update_item_data(
        item.data,
        item=item,
        box_updates={
            "citizen_id": citizen_id,
            "citizen_id_cpr": cpr,
        },
    )
    return citizen_id


def _sagstype_og_dato(sharepoint_data):
    """Returnerer normaliseret sagstype og startdato fra SharePoint."""
    tekst = " ".join(
        required_text(sharepoint_data, cfg.FIELD_CASE_TYPE_AND_DATE).split()
    )
    sagstype, separator, dato_tekst = tekst.rpartition(" - ")
    if sagstype.casefold().startswith("sagstype "):
        sagstype = sagstype[len("sagstype "):].strip()

    if not separator or not sagstype:
        raise ValueError(
            "Feltet 'Sagstype og dato' skal indeholde en sagstype og en dato "
            "i formatet 'Sagstype - DD-MM-ÅÅÅÅ'."
        )

    try:
        startdato = datetime.strptime(dato_tekst, "%d-%m-%Y").date()
    except ValueError as error:
        raise ValueError(
            "Datoen i 'Sagstype og dato' skal være i formatet DD-MM-ÅÅÅÅ."
        ) from error

    return sagstype.casefold(), startdato


async def _hent_fasit_sag(client, item, sharepoint_data):
    """Returnerer borgerens ID og den ene FASIT-sag, der matcher."""
    from q_fasit.api.borger import SAGER

    forventet_type, forventet_dato = _sagstype_og_dato(sharepoint_data)
    citizen_id = await _hent_eller_gem_citizen_id(client, item)
    svar = await SAGER(client, citizen_id)
    sager = svar.get("cases") if isinstance(svar, dict) else None

    if not isinstance(sager, list) or not all(isinstance(sag, dict) for sag in sager):
        raise RuntimeError("SAGER() returnerede ikke en gyldig 'cases'-liste.")

    matches = []
    for sag in sager:
        sagstype = " ".join(str(sag.get("caseTypeName") or "").split()).casefold()
        if sagstype != forventet_type:
            continue

        startdato = parse_utc_datetime(
            sag.get("startDate"), "FASIT startDate"
        ).astimezone(ZoneInfo("Europe/Copenhagen")).date()

        if startdato == forventet_dato:
            matches.append(sag)

    if len(matches) != 1:
        raise ValueError(
            "SharePoints 'Sagstype og dato' skal matche præcis én FASIT-sag. "
            f"Fandt {len(matches)} match."
        )

    return citizen_id, matches[0]

async def hent_begrundelse_for_ikke_aktiv_sag(item, sharepoint_data) -> str | None:
    """Returnerer None for en aktiv sag, ellers begrundelsen til SharePoint."""
    async with _fasit_api() as client:
        _, sag = await _hent_fasit_sag(client, item, sharepoint_data)

    status = sag.get("caseStatus")
    if not isinstance(status, str) or not status.strip():
        raise RuntimeError("Fasit returnerede ingen gyldig status for sagen.")

    status = status.strip()
    if status.casefold() == "active":
        return None

    return f"Sagen er ikke længere aktiv i Fasit (status: {status})."
