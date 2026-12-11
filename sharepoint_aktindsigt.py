"""SharePoint-operationer og eksisterende ATS-udsættelse."""
from __future__ import annotations

from requests import HTTPError
from automation_server_client import WorkItemStatus
import asyncio
import configuration as cfg
from datetime import datetime, timedelta, timezone
from q_sharepoint_api.functionality.sp_list_item_delete import delete_list_item
from q_sharepoint_api.functionality.sp_list_attachments import get_attachments_for_item
from q_sharepoint_api.functionality.sp_list_items import get_list_items
from q_sharepoint_api.functionality.sp_list_item_ats_box import (
    get_to_ats_box,
    update_from_ats_box,
)
from procesdata import required_text
from q_haderslev_vbo.automation_server.ats_update_item_data import update_item_data


def hent_aktuelle_sharepoint_data(item) -> dict[str, Any]:
    existing = item.data.get("box", {}).get("sharepoint")
    if not isinstance(existing, dict):
        raise ValueError("ATS-itemet mangler box.sharepoint.")
    result = get_to_ats_box(
        site_name=cfg.SHAREPOINT_SITE_NAME,
        list_name=cfg.SHAREPOINT_LIST_NAME,
        list_item_id=required_text(existing, cfg.FIELD_ID),
        item=item,
    )
    update_item_data(item.data, item=item)
    return result


def gem_sharepoint_opdateringer(
    item,
    updates: dict[str, Any],
    *,
    robot_kommentar: str | None = None,
) -> dict[str, Any]:
    sharepoint_data = item.data.get("box", {}).get("sharepoint")
    if not isinstance(sharepoint_data, dict):
        raise ValueError("ATS-itemet mangler box.sharepoint.")
    item_id = required_text(sharepoint_data, cfg.FIELD_ID)
    sharepoint_data.update(updates)
    update_from_ats_box(
        site_name=cfg.SHAREPOINT_SITE_NAME,
        list_name=cfg.SHAREPOINT_LIST_NAME,
        item=item,
        robot_kommentar=robot_kommentar,
    )
    fresh = get_to_ats_box(
        site_name=cfg.SHAREPOINT_SITE_NAME,
        list_name=cfg.SHAREPOINT_LIST_NAME,
        list_item_id=item_id,
        item=item,
    )
    update_item_data(item.data, item=item)
    return fresh


def udsaet_til_naeste_dag(item, message: str) -> None:
    defer = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    update_item_data(item.data, item=item, defer=defer)
    item.update_status(WorkItemStatus.PENDING_USER_ACTION.value, f"{message} Næste kontrol: {defer}")


def aflever_til_sagsbehandler(item, message: str) -> None:
    gem_sharepoint_opdateringer(
        item,
        {cfg.FIELD_HANDLED_BY: cfg.VALUE_CASEWORKER},
        robot_kommentar=message,
    )
    udsaet_til_naeste_dag(item, message)


def _skal_behandles_af_robot(sharepoint_data: dict[str, Any]) -> bool:
    return str(sharepoint_data.get(cfg.FIELD_HANDLED_BY) or "").strip().casefold() == str(cfg.VALUE_ROBOT).casefold()


def _ja(data, field):
    value = data.get(field)
    return value is True or str(value or "").strip().casefold() == cfg.VALUE_YES.casefold()

def hent_klassificerede_vedhaeftninger(sharepoint_data):
    """Læs vedhæftninger på én linje og gruppér dem uden at ændre noget."""
    attachments = get_attachments_for_item(
        site_name=cfg.SHAREPOINT_SITE_NAME,
        list_name=cfg.SHAREPOINT_LIST_NAME,
        item_id=required_text(sharepoint_data, cfg.FIELD_ID),
        include_file_bytes=True,
    )
    if not isinstance(attachments, list):
        raise RuntimeError("SharePoint returnerede ikke en liste med vedhæftninger.")

    robotnavne = {navn.casefold() for navn in cfg.ROBOT_VEDHAEFTNINGSNAVNE}
    robotpraefikser = tuple(
        navn.casefold() for navn in cfg.ROBOT_VEDHAEFTNINGSPRAEFIKSER
    )
    sagsaktendelser = tuple(
        endelse.casefold() for endelse in cfg.MODTAGNE_SAGSAKT_ENDelser
    )
    billedendelser = tuple(
        endelse.casefold() for endelse in cfg.CONSENT_IMAGE_EXTENSIONS
    )

    resultat = {
        "sagsakter": {},
        "samtykkebilleder": {},
        "robotfiler": {},
        "andre_filer": {},
    }
    sete_navne = set()

    for attachment in attachments:
        if not isinstance(attachment, dict):
            raise RuntimeError("SharePoint returnerede en ugyldig vedhæftning.")

        navn = attachment.get("file_name")
        if (
            not isinstance(navn, str)
            or not navn.strip()
            or "/" in navn
            or "\\" in navn
            or any(ord(tegn) < 32 for tegn in navn)
        ):
            raise RuntimeError("SharePoint returnerede et ugyldigt filnavn.")

        navn_noegle = navn.casefold()
        if navn_noegle in sete_navne:
            raise RuntimeError("SharePoint returnerede flere bilag med samme navn.")
        sete_navne.add(navn_noegle)

        indhold = attachment.get("file_bytes")
        if not isinstance(indhold, bytes) or not indhold:
            raise RuntimeError("En SharePoint-vedhæftning mangler filindhold.")

        if navn_noegle in robotnavne or navn_noegle.startswith(robotpraefikser):
            gruppe = "robotfiler"
        elif navn_noegle.endswith(billedendelser):
            gruppe = "samtykkebilleder"
        elif navn_noegle.endswith(sagsaktendelser):
            gruppe = "sagsakter"
        else:
            gruppe = "andre_filer"

        resultat[gruppe][navn] = indhold

    return resultat

def _hent_msg_filer(sharepoint_data):
    attachments = get_attachments_for_item(
        site_name=cfg.SHAREPOINT_SITE_NAME,
        list_name=cfg.SHAREPOINT_LIST_NAME,
        item_id=required_text(sharepoint_data, cfg.FIELD_ID),
        include_file_bytes=True,
    )
    if not isinstance(attachments, list) or not all(isinstance(a, dict) for a in attachments):
        raise RuntimeError("SharePoint returnerede ikke en gyldig liste med vedhæftninger.")
    filer = {}
    endelser = tuple(s.casefold() for s in cfg.FASIT_CASE_FILE_EXTENSIONS)
    for attachment in attachments:
        navn = str(attachment.get("file_name") or "").strip()
        if not navn.casefold().endswith(endelser):
            continue
        if "/" in navn or "\\" in navn or any(ord(c) < 32 for c in navn):
            raise RuntimeError("SharePoint returnerede et ugyldigt filnavn.")
        if navn.casefold() in {key.casefold() for key in filer}:
            raise RuntimeError("SharePoint returnerede flere bilag med samme filnavn.")
        indhold = attachment.get("file_bytes")
        if not isinstance(indhold, bytes) or not indhold:
            raise RuntimeError("En sagsakt fra SharePoint er tom eller mangler filbytes.")
        filer[navn] = indhold
    return filer


def _er_sidste_sharepoint_linje(sharepoint_data):
    """Kontrollér, om kun den aktuelle linje er tilbage for borgerens sag."""
    from brev_til_borger import normalize_cpr
    from fasit_sag import _sagstype_og_dato

    item_id = required_text(sharepoint_data, cfg.FIELD_ID)
    cpr = normalize_cpr(required_text(sharepoint_data, cfg.FIELD_CPR))
    sagstype_og_dato = _sagstype_og_dato(sharepoint_data)
    resultat = get_list_items(cfg.SHAREPOINT_SITE_NAME, cfg.SHAREPOINT_LIST_NAME)
    rows = resultat["items"]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("SharePoint returnerede ikke en gyldig liste.")

    ids = set()
    for row in rows:
        row_cpr = str(row.get(cfg.FIELD_CPR) or "").strip()
        if not row_cpr:
            try:
                row_sag = _sagstype_og_dato(row)
            except ValueError:
                continue
            if row_sag == sagstype_og_dato:
                raise ValueError("En linje med samme sagstype og dato mangler CPR.")
            continue
        if normalize_cpr(row_cpr) == cpr and _sagstype_og_dato(row) == sagstype_og_dato:
            ids.add(required_text(row, cfg.FIELD_ID))

    if item_id not in ids:
        raise RuntimeError("Den aktuelle linje mangler i sidste-linje-kontrollen.")
    return ids == {item_id}


async def er_sidste_linje(sharepoint_data):
    return await asyncio.to_thread(_er_sidste_sharepoint_linje, sharepoint_data)


async def klar_til_sletning(item, oprindeligt_item_id, filer):
    aktuelt_id = required_text(
        item.data["box"]["sharepoint"],
        cfg.FIELD_ID,
    )

    if aktuelt_id != oprindeligt_item_id:
        raise RuntimeError(
            "SharePoint-id blev ændret under behandling. Ingen linje er slettet."
        )

    sharepoint_data = hent_aktuelle_sharepoint_data(item)

    if required_text(sharepoint_data, cfg.FIELD_ID) != oprindeligt_item_id:
        return False

    if not _ja(sharepoint_data, cfg.FIELD_DELETE_ROW):
        return False

    uden_indhentning = (
        str(
            sharepoint_data.get(
                cfg.FIELD_CASE_FILE_RECEIVED
            ) or ""
        ).strip().casefold()
        == cfg.VALUE_CASE_FILES_NOT_REQUIRED.casefold()
    )

    if (
        not uden_indhentning
        and not _ja(
            sharepoint_data,
            cfg.FIELD_CASE_FILE_RECEIVED,
        )
    ):
        return False

    grupper = await asyncio.to_thread(
        hent_klassificerede_vedhaeftninger,
        sharepoint_data,
    )

    if uden_indhentning:
        return grupper["sagsakter"] == filer

    return bool(filer) and grupper["sagsakter"] == filer


def sharepoint_linje_findes(item):
    item_id = required_text(item.data["box"]["sharepoint"], cfg.FIELD_ID)
    resultat = get_list_items(cfg.SHAREPOINT_SITE_NAME, cfg.SHAREPOINT_LIST_NAME, item_id=item_id)
    return resultat["count"] != 0


async def slet_sharepoint_linje(item):
    item_id = required_text(item.data["box"]["sharepoint"], cfg.FIELD_ID)
    try:
        await asyncio.to_thread(delete_list_item, cfg.SHAREPOINT_SITE_NAME, cfg.SHAREPOINT_LIST_NAME, item_id)
    except HTTPError as error:
        if error.response is None or error.response.status_code != 404:
            raise
    return True
