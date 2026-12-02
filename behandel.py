"""Orkestrering af procestrin. States og statekontrol bor kun her."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID
from zoneinfo import ZoneInfo
from typing import Any

from automation_server_client import WorkItemStatus
from q_haderslev_vbo.automation_server.ats_update_item_data import update_item_data
from q_sharepoint_api.functionality.sp_list_item_ats_box import (
    get_to_ats_box,
    update_from_ats_box,
)

from q_sharepoint_api.functionality.sp_list_attachments import get_attachments_for_item
from q_sharepoint_api.functionality.sp_list_items import get_list_items

from q_haderslev_vbo.diverse.test_stop import test_stop

import configuration as cfg
import brev_til_borger as borger
import brev_til_virksomhed_myndighed as myndighed

logger = logging.getLogger(__name__)


class States:
    """
    Processtates og checkpoints.

    behandel.py ejer alle states. Handlingsmodulerne genererer,
    uploader, downloader og sender kun dokumenterne.
    """

    BORGERBREV_GENERERET = (
        "0.5 Brev til borger genereret"
    )

    BORGERBREV_SENDT_TIL_SIGNERING = (
        "1.0 Brev sendt til borger og afventer signering"
    )

    DIGITALT_SAMTYKKE_MODTAGET = (
        "1.5 Digitalt samtykke modtaget"
    )

    DIGITALT_SAMTYKKE_GEMT_SHAREPOINT = (
        "1.6 Signeret samtykke gemt i SharePoint"
    )

    MYNDIGHEDSBREV_GENERERET = (
        "1.8 Brev til virksomhed-myndighed genereret"
    )

    MYNDIGHEDSBREV_GEMT_SHAREPOINT = (
        "2.2 Brev til virksomhed-myndighed gemt på SharePoint"
    )

    MYNDIGHEDSBREV_SENDT = (
        "2.0 Sendt brev til virksomhed-myndighed"
    )

    RYKKERBREV_GENERERET = (
        "2.4 Rykkerbrev genereret"
    )

    RYKKERBREV_GEMT_SHAREPOINT = (
        "2.7 Rykkerbrev gemt på SharePoint"
    )

    RYKKERBREV_SENDT = (
        "2.5 Rykkerbrev sendt til virksomhed-myndighed"
    )


    SAGSAKT_VEDHAEFTET = "3.0 Test: Sagsakt vedhæftet i Fasit-formular: "
    SAGSAKT_GEMT = "3.0 Sagsakt gemt i Fasit: "
    FASIT_OPGAVE_OPRETTET = "4.0 Afsluttende opgave oprettet i Fasit"


def mangler_state(data: dict[str, Any], state: str) -> bool:
    states = data.get("state", [])
    return not isinstance(states, list) or not any(
        isinstance(value, str) and state in value for value in states
    )


def set_state(data: dict[str, Any], item, state: str) -> None:
    update_item_data(data, item=item, state=state)


def required_text(data: dict[str, Any], key: str) -> str:
    value = str(data.get(key) or "").strip()
    if not value:
        raise ValueError(f"Oplysningerne mangler feltet {key!r}.")
    return value


def parse_utc_datetime(value: object, field_name: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"Tidspunktet {field_name!r} mangler.")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"Tidspunktet {field_name!r} er ugyldigt: {value!r}.") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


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
    item.update_status(WorkItemStatus.PENDING_USER_ACTION.value, message)


def _skal_behandles_af_robot(sharepoint_data: dict[str, Any]) -> bool:
    return str(sharepoint_data.get(cfg.FIELD_HANDLED_BY) or "").strip().casefold() == str(cfg.VALUE_ROBOT).casefold()


def _signeringsfrist_udloebet(signing_data: dict[str, Any], now: datetime) -> bool:
    created = parse_utc_datetime(signing_data.get("created_at"), "signeringsportal.created_at")
    return now >= created + timedelta(days=cfg.SIGNING_EXPIRY_DAYS)


def _kontroller_signering(item) -> None:
    signing_data = item.data.get("box", {}).get("signeringsportal")
    if not isinstance(signing_data, dict):
        raise ValueError("ATS-itemet mangler box.signeringsportal.")
    flow_id = required_text(signing_data, "flow_id")
    status = borger.hent_signeringsstatus(flow_id)
    now = datetime.now(timezone.utc)
    signing_data.update({"status": status.status, "updated_at": now.isoformat()})
    update_item_data(item.data, item=item)

    if status.er_signeret:
        pdf = borger.hent_signeret_pdf(flow_id)
        if mangler_state(item.data, States.DIGITALT_SAMTYKKE_GEMT_SHAREPOINT):
            borger.gem_pdf_paa_sharepoint(item, pdf, cfg.SIGNED_CONSENT_FILE_NAME)
            set_state(item.data, item, States.DIGITALT_SAMTYKKE_GEMT_SHAREPOINT)
        if mangler_state(item.data, States.DIGITALT_SAMTYKKE_MODTAGET):
            set_state(item.data, item, States.DIGITALT_SAMTYKKE_MODTAGET)
        gem_sharepoint_opdateringer(
            item,
            {cfg.FIELD_CONSENT: cfg.VALUE_YES},
            robot_kommentar="Signeret samtykke er modtaget og vedhæftet.",
        )
        return

    if status.afventer:
        if _signeringsfrist_udloebet(signing_data, now):
            aflever_til_sagsbehandler(
                item,
                f"Samtykket er ikke underskrevet inden for {cfg.SIGNING_EXPIRY_DAYS} dage.",
            )
        else:
            udsaet_til_naeste_dag(item, "Afventer borgerens digitale signering.")
        return

    if status.er_afsluttet_uden_signatur:
        aflever_til_sagsbehandler(item, f"Signeringsforløbet sluttede uden underskrift. Status: {status.status}.")
        return
    raise RuntimeError(f"Ukendt signeringsstatus: {status.status!r}.")


async def _send_borgerbrev(item, sharepoint_data: dict[str, Any], test: bool = False) -> None:
    signing_data = item.data.get("box", {}).get("signeringsportal")
    if isinstance(signing_data, dict) and str(signing_data.get("flow_id") or "").strip():
        if mangler_state(item.data, States.BORGERBREV_SENDT_TIL_SIGNERING):
            regenerated = borger.opret_borgerbrev_pdf(sharepoint_data)
            borger.gem_pdf_paa_sharepoint(item, regenerated, cfg.UNSIGNED_CONSENT_FILE_NAME)
            gem_sharepoint_opdateringer(item, {}, robot_kommentar="Ikke-signeret PDF er regenereret og vedhæftet.")
            set_state(item.data, item, States.BORGERBREV_SENDT_TIL_SIGNERING)
            udsaet_til_naeste_dag(item, "Afventer digital signering.")
        else:
            _kontroller_signering(item)
        return

    pdf = borger.opret_borgerbrev_pdf(sharepoint_data)
    if mangler_state(item.data, States.BORGERBREV_GENERERET):
        set_state(item.data, item, States.BORGERBREV_GENERERET)
    if not await test_stop("SEND_BORGERBREV", item, test=test):
        return
    flow = borger.opret_signeringsflow(required_text(sharepoint_data, cfg.FIELD_CPR), pdf)
    update_item_data(item.data, box_updates={"signeringsportal": flow}, item=item)
    borger.gem_pdf_paa_sharepoint(item, pdf, cfg.UNSIGNED_CONSENT_FILE_NAME)
    gem_sharepoint_opdateringer(item, {}, robot_kommentar="Brev er sendt til signering. Vedhæftet PDF er ikke signeret.")
    set_state(item.data, item, States.BORGERBREV_SENDT_TIL_SIGNERING)
    udsaet_til_naeste_dag(item, "Borgerbrev er sendt til signering.")


def _myndighedsdata(item) -> dict[str, Any]:
    return item.data.setdefault("box", {}).setdefault("myndighedsbrev", {})


async def _send_myndighedsbrev(
    item,
    sharepoint_data: dict[str, Any],
) -> None:
    """
    Behandler myndighedsbrevet i tre genstartbare trin.

    Trin 1:
        Generér dokumentet og sæt genereret-state.

    Trin 2:
        Hvis gemt-state mangler, generér dokumentet igen,
        gem det på SharePoint og sæt gemt-state.

    Trin 3:
        Hvis sendt-state mangler, hent dokumentet fra SharePoint
        til memory og send præcis denne fil med Digital Post.

    Hvis Digital Post fejler, er det gemte dokument og gemt-state
    bevaret. Næste kørsel fortsætter derfor direkte med trin 3.
    """

    # --------------------------------------------------------
    # TRIN 1: GENERÉR DOKUMENT
    # --------------------------------------------------------

    if mangler_state(
        item.data,
        States.MYNDIGHEDSBREV_GENERERET,
    ):
        myndighed.opret_myndighedsbrev_pdf(
            sharepoint_data
        )

        set_state(
            item.data,
            item,
            States.MYNDIGHEDSBREV_GENERERET,
        )

        logger.info(
            "Myndighedsbrevet er genereret."
        )

    # --------------------------------------------------------
    # TRIN 2: GEM DOKUMENT PÅ SHAREPOINT
    # --------------------------------------------------------

    if mangler_state(
        item.data,
        States.MYNDIGHEDSBREV_GEMT_SHAREPOINT,
    ):
        # Dokumentet genereres bevidst igen.
        # Bytes fra trin 1 gemmes ikke i ATS.
        letter_to_archive = (
            myndighed.opret_myndighedsbrev_pdf(
                sharepoint_data
            )
        )

        myndighed.gem_pdf_paa_sharepoint(
            item=item,
            pdf_bytes=letter_to_archive,
            file_name=(
                cfg.ARCHIVED_AUTHORITY_LETTER_FILE_NAME
            ),
        )

        set_state(
            item.data,
            item,
            States.MYNDIGHEDSBREV_GEMT_SHAREPOINT,
        )

        logger.info(
            "Myndighedsbrevet er gemt på SharePoint "
            "som %r.",
            cfg.ARCHIVED_AUTHORITY_LETTER_FILE_NAME,
        )

    # --------------------------------------------------------
    # TRIN 3: SEND DOKUMENTET FRA SHAREPOINT
    # --------------------------------------------------------

    if mangler_state(
        item.data,
        States.MYNDIGHEDSBREV_SENDT,
    ):
        letter_from_sharepoint = (
            myndighed.hent_pdf_fra_sharepoint(
                item=item,
                file_name=(
                    cfg.ARCHIVED_AUTHORITY_LETTER_FILE_NAME
                ),
            )
        )

        consent_name, consent = (
            myndighed.hent_samtykke_som_pdf(
                item
            )
        )

        result = await myndighed.send_digitalpost(
            item=item,
            letter_pdf=letter_from_sharepoint,
            letter_file_name=(
                cfg.MYNDIGHEDSBREV_PDF_FILE_NAME
            ),
            subject="Anmodning om aktindsigt",
            consent_file_name=consent_name,
            consent_pdf=consent,
        )

        sent_at = (
            datetime.now(timezone.utc)
            .isoformat()
        )

        update_item_data(
            item.data,
            box_updates={
                "myndighedsbrev": {
                    "forsendelses_id":
                        result.forsendelses_id,
                    "sent_at":
                        sent_at,
                    "reminder_sent_at":
                        None,
                    "sharepoint_file_name":
                        cfg.ARCHIVED_AUTHORITY_LETTER_FILE_NAME,
                }
            },
            item=item,
        )

        set_state(
            item.data,
            item,
            States.MYNDIGHEDSBREV_SENDT,
        )

        gem_sharepoint_opdateringer(
            item,
            {
                cfg.FIELD_LETTER_STATUS:
                    cfg.VALUE_LETTER_SENT,
            },
            robot_kommentar=(
                "Sendt brev til myndighed"
            ),
        )

        logger.info(
            "Myndighedsbrevet er sendt med den PDF, "
            "som blev hentet fra SharePoint."
        )

    # --------------------------------------------------------
    # TRIN 4: AFVENT SVAR
    # --------------------------------------------------------

    udsaet_til_naeste_dag(
        item,
        (
            "Afventer svar fra virksomhed "
            "eller myndighed."
        ),
    )


async def _send_rykker(
    item,
    sharepoint_data: dict[str, Any],
) -> None:
    """
    Behandler rykkerbrevet i tre genstartbare trin.

    Trin 1:
        Generér rykkerbrevet.

    Trin 2:
        Hvis gemt-state mangler, generér rykkeren igen
        og gem den på SharePoint.

    Trin 3:
        Hent den gemte rykker fra SharePoint og send den
        med Digital Post.

    Den oprindelige myndighedsanmodning hentes også fra
    SharePoint og medsendes som bilag.
    """

    # --------------------------------------------------------
    # TRIN 1: GENERÉR RYKKERBREV
    # --------------------------------------------------------

    if mangler_state(
        item.data,
        States.RYKKERBREV_GENERERET,
    ):
        myndighed.opret_rykkerbrev_pdf(
            sharepoint_data
        )

        set_state(
            item.data,
            item,
            States.RYKKERBREV_GENERERET,
        )

        logger.info(
            "Rykkerbrevet er genereret."
        )

    # --------------------------------------------------------
    # TRIN 2: GEM RYKKERBREV PÅ SHAREPOINT
    # --------------------------------------------------------

    if mangler_state(
        item.data,
        States.RYKKERBREV_GEMT_SHAREPOINT,
    ):
        # Genereres bevidst igen ved uploadtrinnet.
        reminder_to_archive = (
            myndighed.opret_rykkerbrev_pdf(
                sharepoint_data
            )
        )

        myndighed.gem_pdf_paa_sharepoint(
            item=item,
            pdf_bytes=reminder_to_archive,
            file_name=(
                cfg.ARCHIVED_REMINDER_FILE_NAME
            ),
        )

        set_state(
            item.data,
            item,
            States.RYKKERBREV_GEMT_SHAREPOINT,
        )

        logger.info(
            "Rykkerbrevet er gemt på SharePoint "
            "som %r.",
            cfg.ARCHIVED_REMINDER_FILE_NAME,
        )

    # --------------------------------------------------------
    # TRIN 3: SEND RYKKEREN FRA SHAREPOINT
    # --------------------------------------------------------

    if mangler_state(
        item.data,
        States.RYKKERBREV_SENDT,
    ):
        reminder_from_sharepoint = (
            myndighed.hent_pdf_fra_sharepoint(
                item=item,
                file_name=(
                    cfg.ARCHIVED_REMINDER_FILE_NAME
                ),
            )
        )

        original_letter_from_sharepoint = (
            myndighed.hent_pdf_fra_sharepoint(
                item=item,
                file_name=(
                    cfg.ARCHIVED_AUTHORITY_LETTER_FILE_NAME
                ),
            )
        )

        consent_name, consent = (
            myndighed.hent_samtykke_som_pdf(
                item
            )
        )

        result = await myndighed.send_digitalpost(
            item=item,
            letter_pdf=reminder_from_sharepoint,
            letter_file_name=(
                cfg.RYKKERBREV_PDF_FILE_NAME
            ),
            subject=(
                "Rykker vedrørende anmodning "
                "om aktindsigt"
            ),
            attachments=[
                (
                    consent_name,
                    consent,
                ),
                (
                    cfg.ARCHIVED_AUTHORITY_LETTER_FILE_NAME,
                    original_letter_from_sharepoint,
                ),
            ],
        )

        authority_data = _myndighedsdata(
            item
        )

        authority_data.update(
            {
                "reminder_forsendelses_id":
                    result.forsendelses_id,
                "reminder_sent_at":
                    datetime.now(
                        timezone.utc
                    ).isoformat(),
                "reminder_sharepoint_file_name":
                    cfg.ARCHIVED_REMINDER_FILE_NAME,
                "original_letter_attachment":
                    cfg.ARCHIVED_AUTHORITY_LETTER_FILE_NAME,
            }
        )

        update_item_data(
            item.data,
            item=item,
        )

        set_state(
            item.data,
            item,
            States.RYKKERBREV_SENDT,
        )

        gem_sharepoint_opdateringer(
            item,
            {
                cfg.FIELD_LETTER_STATUS:
                    cfg.VALUE_REMINDER_SENT,
            },
            robot_kommentar=(
                "Sendt rykkerbrev til myndighed"
            ),
        )

        logger.info(
            "Rykkerbrevet er sendt med filerne "
            "fra SharePoint."
        )

    # --------------------------------------------------------
    # TRIN 4: AFVENT SVAR
    # --------------------------------------------------------

    udsaet_til_naeste_dag(
        item,
        "Afventer svar efter sendt rykker.",
    )


async def _kontroller_myndighedsfrist(item, sharepoint_data: dict[str, Any]) -> None:
    if str(sharepoint_data.get(cfg.FIELD_CASE_FILE_RECEIVED) or "").strip().casefold() == cfg.VALUE_YES.casefold():
        logger.info("SharePoint viser, at sagsakter er modtaget.")
        return
    data = _myndighedsdata(item)
    now = datetime.now(timezone.utc)
    sent_at = parse_utc_datetime(data.get("sent_at"), "myndighedsbrev.sent_at")

    if mangler_state(item.data, States.RYKKERBREV_SENDT):
        if now >= sent_at + timedelta(days=cfg.AUTHORITY_RESPONSE_DAYS):
            await _send_rykker(item, sharepoint_data)
        else:
            udsaet_til_naeste_dag(item, "Afventer svar fra virksomhed eller myndighed.")
        return

    reminder_at = parse_utc_datetime(data.get("reminder_sent_at"), "myndighedsbrev.reminder_sent_at")
    if now >= reminder_at + timedelta(days=cfg.AUTHORITY_REMINDER_RESPONSE_DAYS):
        aflever_til_sagsbehandler(item, "Der er ikke modtaget sagsakter efter anmodning og rykker.")
    else:
        await _send_rykker(item, sharepoint_data)




def _ja(data, field):
    return str(data.get(field) or "").strip().casefold() == cfg.VALUE_YES.casefold()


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


async def _hent_fasit_sag(client, sharepoint_data):
    from q_fasit.api.borger import hent_borger_id, hent_borgeroverblik_beskaeftigelse

    stier = _fasit_stier(
        "FASIT_CASE_FIELDS", "rows", "case_number", "case_id", "worker_id",
    )
    sagsnr = required_text(sharepoint_data, cfg.FIELD_CASE_NUMBER)
    citizen_id = _uuid(await hent_borger_id(
        client, required_text(sharepoint_data, cfg.FIELD_CPR),
        opret_borger_hvis_ikke_findes=False,
    ), "citizen_id")
    overblik = await hent_borgeroverblik_beskaeftigelse(client, citizen_id)
    rows = _fasit_liste(overblik, stier["rows"])
    cases = [row for row in rows if str(_vaerdi(row, stier["case_number"]) or "").strip() == sagsnr]
    if len(cases) != 1:
        raise ValueError("SharePoints Sagsnr matcher ikke præcis én sag i FASITs borgeroverblik.")
    return citizen_id, cases[0], stier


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


def _har_state(item, state):
    # update_item_data tilføjer et tidsstempel. Match hele state-teksten.
    return any(
        isinstance(value, str) and (value == state or value[:-20] == state)
        for value in item.data.get("state", [])
    )


"""Integrationstest af oprettelse og efterkontrol af borgeropgave.

Testen:

1. Indlæser testdata fra .env.
2. Finder borgerens citizenId via CPR.
3. Opretter en reel opgave på borgeren.
4. Lader opret_borgeropgave vente og kontrollere opgaven.
5. Modtager den bekræftede opgave fra funktionen.
6. Udskriver testresultatet.

Vigtigt:
Testen udfører en reel skrivehandling i FASIT.
Hver kørsel kan oprette en ny opgave.
"""

import asyncio
import json
import os
from datetime import date, datetime
from typing import Any

from dotenv import load_dotenv

from q_fasit.api.borger import (
    hent_borger_id,
    opret_borgeropgave,
)
from q_fasit.api.client import FasitApiClient
from q_fasit.api.token_manager import FasitTokenManager


DEFAULT_TASK_TITLE = (
    "TEST - Vurdering ift. afklaringsretten"
)
DEFAULT_TASK_DESCRIPTION = ""
DEFAULT_TASK_STATUS = "Planlagt"
DEFAULT_CASE_TYPE = "Kontanthjælp"
DEFAULT_VERIFICATION_DELAY_SECONDS = 1.0


def _get_headless_setting() -> bool:
    """Læser FASIT_HEADLESS fra miljøvariabler."""
    return os.getenv(
        "FASIT_HEADLESS",
        "false",
    ).strip().casefold() in {
        "1",
        "true",
        "yes",
        "ja",
    }


def _get_required_environment_value(
    name: str,
) -> str:
    """Henter og validerer en påkrævet miljøvariabel."""
    value = os.getenv(
        name,
        "",
    ).strip()

    if not value:
        raise RuntimeError(
            f"Miljøvariablen {name} mangler eller er tom."
        )

    return value


def _get_optional_environment_value(
    name: str,
    default: str,
) -> str:
    """Henter en valgfri miljøvariabel."""
    value = os.getenv(
        name,
        default,
    ).strip()

    if not value:
        return default

    return value


def _get_optional_float_environment_value(
    name: str,
    default: float,
) -> float:
    """Henter en valgfri miljøvariabel som decimaltal."""
    value = os.getenv(
        name,
        "",
    ).strip()

    if not value:
        return default

    try:
        parsed_value = float(
            value.replace(
                ",",
                ".",
            )
        )

    except ValueError as error:
        raise RuntimeError(
            f"Miljøvariablen {name} skal være et tal."
        ) from error

    if parsed_value < 0:
        raise RuntimeError(
            f"Miljøvariablen {name} må ikke være negativ."
        )

    return parsed_value


def _create_unique_test_title(
    base_title: str,
) -> str:
    """Opretter en unik titel til testopgaven."""
    timestamp = datetime.now().strftime(
        "%Y%m%d-%H%M%S"
    )

    return (
        f"{base_title} - "
        f"{timestamp}"
    )


def _get_test_due_date() -> str:
    """Returnerer testens forfaldsdato.

    Datoen kan angives via TEST_TASK_DUE_DATE i .env.

    Hvis værdien ikke er angivet, anvendes dags dato.
    """
    configured_due_date = os.getenv(
        "TEST_TASK_DUE_DATE",
        "",
    ).strip()

    if configured_due_date:
        return configured_due_date

    return date.today().isoformat()


def _validate_verified_task(
    value: Any,
) -> dict[str, Any]:
    """Validerer den opgave, oprettelsesfunktionen returnerer."""
    if not isinstance(value, dict):
        raise RuntimeError(
            "opret_borgeropgave returnerede ikke "
            "en dictionary."
        )

    required_fields = (
        "id",
        "title",
        "dueDate",
        "taskStatus",
        "caseType",
    )

    missing_fields = [
        field_name
        for field_name in required_fields
        if value.get(field_name) in (None, "")
    ]

    if missing_fields:
        raise RuntimeError(
            "Den bekræftede opgave mangler følgende felter: "
            + ", ".join(missing_fields)
        )

    return value


def _print_json_result(
    heading: str,
    result: dict[str, Any],
) -> None:
    """Udskriver et resultat som formateret JSON."""
    print()
    print("=" * 80)
    print(heading)
    print("=" * 80)

    print(
        json.dumps(
            result,
            indent=2,
            ensure_ascii=False,
            default=str,
        )
    )

    print("=" * 80)


async def main() -> None:
    """Opretter og efterkontrollerer en borgeropgave."""
    load_dotenv()

    test_cpr = _get_required_environment_value(
        "test_cpr"
    )

    category_id = _get_required_environment_value(
        "TEST_TASK_CATEGORY_ID"
    )

    case_id = _get_required_environment_value(
        "TEST_TASK_CASE_ID"
    )

    responsible_case_worker_id = (
        _get_required_environment_value(
            "TEST_TASK_RESPONSIBLE_CASE_WORKER_ID"
        )
    )

    responsible_team_id = (
        _get_required_environment_value(
            "TEST_TASK_RESPONSIBLE_TEAM_ID"
        )
    )

    base_title = _get_optional_environment_value(
        "TEST_TASK_TITLE",
        DEFAULT_TASK_TITLE,
    )

    description = _get_optional_environment_value(
        "TEST_TASK_DESCRIPTION",
        DEFAULT_TASK_DESCRIPTION,
    )

    expected_task_status = (
        _get_optional_environment_value(
            "TEST_TASK_EXPECTED_STATUS",
            DEFAULT_TASK_STATUS,
        )
    )

    expected_case_type = (
        _get_optional_environment_value(
            "TEST_TASK_EXPECTED_CASE_TYPE",
            DEFAULT_CASE_TYPE,
        )
    )

    verification_delay_seconds = (
        _get_optional_float_environment_value(
            "TEST_TASK_VERIFICATION_DELAY_SECONDS",
            DEFAULT_VERIFICATION_DELAY_SECONDS,
        )
    )

    credential_name = (
        _get_optional_environment_value(
            "FASIT_CREDENTIAL_NAME",
            "DIRXOPS",
        )
    )

    headless = _get_headless_setting()

    test_title = _create_unique_test_title(
        base_title
    )

    test_due_date = _get_test_due_date()

    print()
    print("=" * 80)
    print("TEST AF OPRETTELSE OG EFTERKONTROL AF BORGEROPGAVE")
    print("=" * 80)
    print(f"Titel: {test_title}")
    print(f"Forfaldsdato: {test_due_date}")
    print(f"Forventet status: {expected_task_status}")
    print(f"Forventet sagstype: {expected_case_type}")
    print(
        "Ventetid før kontrol: "
        f"{verification_delay_seconds} sekund(er)"
    )
    print("=" * 80)

    token_manager = FasitTokenManager(
        credential_name=credential_name,
        headless=headless,
        fallback_lifetime_seconds=15 * 60,
        expiry_margin_seconds=60,
    )

    api_client = FasitApiClient(
        token_manager=token_manager,
    )

    try:
        print()
        print(
            "1. Søger efter testborgeren i FASIT."
        )

        citizen_id = await hent_borger_id(
            api_client=api_client,
            cpr=test_cpr,
            opret_borger_hvis_ikke_findes=False,
        )

        print(
            "2. Borgeren blev fundet."
        )

        print(
            "3. Opretter og efterkontrollerer borgeropgaven."
        )

        verified_task = await opret_borgeropgave(
            api_client=api_client,
            citizen_id=citizen_id,
            forfaldsdato=test_due_date,
            titel=test_title,
            beskrivelse=description,
            category_id=category_id,
            case_id=case_id,
            responsible_case_worker_id=(
                responsible_case_worker_id
            ),
            responsible_team_id=(
                responsible_team_id
            ),
            case_type=expected_case_type,
            task_status=expected_task_status,
            ventetid_sekunder=(
                verification_delay_seconds
            ),
        )

        validated_task = _validate_verified_task(
            verified_task
        )

        print(
            "4. Opgaven blev oprettet og bekræftet."
        )

        _print_json_result(
            heading="BEKRÆFTET BORGEROPGAVE",
            result=validated_task,
        )

        task_id = validated_task.get(
            "id"
        )

        actual_title = validated_task.get(
            "title"
        )

        actual_due_date = validated_task.get(
            "dueDate"
        )

        actual_task_status = validated_task.get(
            "taskStatus"
        )

        actual_case_type = validated_task.get(
            "caseType"
        )

        actual_case_id = validated_task.get(
            "caseId"
        )

        actual_task_category = validated_task.get(
            "taskCategory"
        )

        print()
        print("=" * 80)
        print("TESTRESULTAT")
        print("=" * 80)
        print("Resultat: GODKENDT")
        print(f"Opgave-id: {task_id}")
        print(f"Titel: {actual_title}")
        print(f"Forfaldsdato: {actual_due_date}")
        print(f"Status: {actual_task_status}")
        print(f"Sagstype: {actual_case_type}")
        print(f"Sags-id: {actual_case_id}")
        print(f"Opgavekategori: {actual_task_category}")
        print()
        print(
            "Opgaven blev oprettet og bekræftet via "
            "hent_borgeropgaver_metadata."
        )
        print("=" * 80)

    except Exception as error:
        print()
        print("=" * 80)
        print("TESTRESULTAT")
        print("=" * 80)
        print("Resultat: FEJL")
        print(
            f"Fejltype: {type(error).__name__}"
        )
        print(
            f"Fejltekst: {error}"
        )
        print()
        print(
            "Bemærk: Opgaven kan være blevet oprettet, "
            "selv om efterkontrollen fejlede."
        )
        print(
            "Kontrollér borgerens opgaveliste, før testen "
            "køres igen."
        )
        print("=" * 80)

        if not headless:
            print()
            print(
                "Tryk Enter, når browseren og testen må lukkes."
            )

            await asyncio.to_thread(
                input
            )

        raise

    finally:
        await api_client.close()
        await token_manager.close()

        print()
        print(
            "API-klient og token manager er lukket."
        )


if __name__ == "__main__":
    asyncio.run(
        main()
    )


def _journal_titel(sharepoint_data, navn):
    item_id = required_text(sharepoint_data, cfg.FIELD_ID)
    return " ".join(f"{cfg.FASIT_JOURNAL_TITLE_PREFIX} {item_id}: {navn}".split())


async def _bekraeft_sagsakter(item, client, citizen_id, case_id, sharepoint_data, filer):
    from q_fasit.api.borger import JOURNAL_OG_DOKUMENTER

    stier = _fasit_stier("FASIT_JOURNAL_FIELDS", "rows", "case_id", "title", "attachments", "file_name")
    journal = await JOURNAL_OG_DOKUMENTER(client, citizen_id)
    rows = _fasit_liste(journal, stier["rows"])
    for navn in filer:
        matches = [row for row in rows
                   if str(_vaerdi(row, stier["case_id"]) or "").casefold() == case_id
                   and _vaerdi(row, stier["title"]) == _journal_titel(sharepoint_data, navn)]
        if len(matches) != 1:
            raise RuntimeError("Sagsakten har ikke præcis ét gemt FASIT-notat på den rigtige sag.")
        bilag = _fasit_liste(matches[0], stier["attachments"])
        if sum(_vaerdi(a, stier["file_name"]) == navn for a in bilag) != 1:
            raise RuntimeError("Det originale .msg-bilag kunne ikke bekræftes på det gemte notat.")
        if not _har_state(item, States.SAGSAKT_GEMT + navn):
            set_state(item.data, item, States.SAGSAKT_GEMT + navn)


def _er_sidste_sharepoint_linje(sharepoint_data):
    resultat = get_list_items(site_name=cfg.SHAREPOINT_SITE_NAME, list_name=cfg.SHAREPOINT_LIST_NAME)
    rows = resultat.get("items") if isinstance(resultat, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("Kunne ikke læse SharePoint-listen til sidste-linje-kontrol.")
    item_id = required_text(sharepoint_data, cfg.FIELD_ID)
    cpr = borger.normalize_cpr(required_text(sharepoint_data, cfg.FIELD_CPR))
    sagsnr = required_text(sharepoint_data, cfg.FIELD_CASE_NUMBER)
    ids = set()
    for row in rows:
        if str(row.get(cfg.FIELD_CASE_NUMBER) or "").strip() != sagsnr:
            continue
        if borger.normalize_cpr(required_text(row, cfg.FIELD_CPR)) == cpr:
            ids.add(required_text(row, cfg.FIELD_ID))
    if item_id not in ids:
        raise RuntimeError("Den aktuelle linje fandtes ikke i SharePoint-opslaget.")
    return ids == {item_id}


async def _opret_afsluttende_opgave(item, client, citizen_id, case_id, sagsbehandler_id, test: bool = False):
    from q_fasit.api.borger import hent_borgeropgaver_metadata, opret_borgeropgave
    from q_fasit.api.brugere_og_organisationer import hent_bruger_via_id

    fasit = item.data.get("box", {}).get("fasit", {})
    if fasit.get("task_id") or _har_state(item, States.FASIT_OPGAVE_OPRETTET):
        return
    if fasit.get("task_creation_pending"):
        raise RuntimeError("Et tidligere opgavekald er uafklaret. Kontrollér FASIT før genkørsel.")
    category_id = _uuid(cfg.FASIT_TASK_CATEGORY_ID, "FASIT_TASK_CATEGORY_ID")
    case_type = cfg.FASIT_TASK_CASE_TYPE.strip()
    if not case_type or case_type == "INDSAET_SAGSTYPE":
        raise RuntimeError("Udfyld FASIT_TASK_CASE_TYPE før oprettelse.")
    stier = _fasit_stier("FASIT_TASK_RESULT_FIELDS", "case_id", "task_id")
    bruger = await hent_bruger_via_id(client, sagsbehandler_id)
    if bruger.get("isDisabled") is not False:
        raise ValueError("Sagens sagsbehandler er ikke aktiv i FASIT.")
    if not bruger.get("teamId"):
        raise ValueError("Sagens sagsbehandler har ikke et team i FASIT.")
    team_id = _uuid(bruger["teamId"], "teamId")
    forfald = _fasit_nu().date() + timedelta(days=cfg.FASIT_TASK_DUE_DAYS)

    metadata_foer = await hent_borgeropgaver_metadata(client, citizen_id)
    eksisterende_ids = {
        str(_vaerdi(row, stier["task_id"]) or "").strip().casefold()
        for row in _json_objekter(metadata_foer)
    }

    if not await test_stop("FASIT_OPRET_OPGAVE", item, test=test):
        return

    # Hvis POST lykkes, men efterkontrol fejler, må næste kørsel ikke oprette igen.
    update_item_data(item.data, item=item, box_field="fasit",
                     box_updates={"task_creation_pending": True, "case_id": case_id})
    try:
        opgave = await opret_borgeropgave(
            client, citizen_id=citizen_id, case_id=case_id, case_type=case_type,
            responsible_case_worker_id=sagsbehandler_id, responsible_team_id=team_id,
            category_id=category_id, titel=cfg.FASIT_TASK_TITLE,
            forfaldsdato=forfald, beskrivelse=cfg.FASIT_TASK_DESCRIPTION,
            task_status=cfg.FASIT_TASK_STATUS,
        )
    except Exception as error:
        raise RuntimeError("Opgavekaldet er uafklaret. Kontrollér FASIT før genkørsel.") from error
    if _uuid(_vaerdi(opgave, stier["case_id"]), "opgavens sags-id") != case_id:
        raise RuntimeError("Opgaven blev ikke bekræftet på den rigtige FASIT-sag.")
    task_id = _uuid(_vaerdi(opgave, stier["task_id"]), "opgave-id")
    if task_id in eksisterende_ids:
        raise RuntimeError("FASITs efterkontrol matchede en eksisterende opgave, ikke den nye.")
    update_item_data(item.data, item=item, box_field="fasit", state=States.FASIT_OPGAVE_OPRETTET,
                     box_updates={"task_id": task_id, "task_creation_pending": False})


async def _behandl_fasit(item, session, page, sharepoint_data, test: bool = False):
    if not cfg.FASIT_ENABLED:
        udsaet_til_naeste_dag(item, "FASIT er slået fra. Ingen sagsakt, opgave eller sletning er udført.")
        return
    filer = await asyncio.to_thread(_hent_msg_filer, sharepoint_data)
    skal_afslutte = _ja(sharepoint_data, cfg.FIELD_DELETE_ROW)
    if _ja(sharepoint_data, cfg.FIELD_CASE_FILE_RECEIVED) and not filer:
        raise ValueError("Der er markeret modtagne sagsakter, men .msg mangler på SharePoint.")
    if cfg.FASIT_JOURNAL_ATTACHMENT_TEST:
        if skal_afslutte:
            udsaet_til_naeste_dag(item, "Vedhæftningstest er aktiv. Ingen opgave oprettes.")
            return
        if required_text(sharepoint_data, cfg.FIELD_ID) != cfg.FASIT_JOURNAL_TEST_ITEM_ID.strip():
            raise RuntimeError("Vedhæftningstesten må kun køre på det valgte SharePoint-testitem.")
        await _test_vedhaeft_sagsakt(item, session, page, sharepoint_data, filer, test=test)
        return
    if not filer:
        raise ValueError("Der mangler sagsakter, som kan bekræftes i FASIT.")
    async with _fasit_api() as client:
        citizen_id, sag, stier = await _hent_fasit_sag(client, sharepoint_data)
        case_id = _uuid(_vaerdi(sag, stier["case_id"]), "sags-id")
        await _bekraeft_sagsakter(item, client, citizen_id, case_id, sharepoint_data, filer)
        if skal_afslutte and await asyncio.to_thread(_er_sidste_sharepoint_linje, sharepoint_data):
            sagsbehandler_id = _uuid(_vaerdi(sag, stier["worker_id"]), "sagsbehandler-id")
            await _opret_afsluttende_opgave(item, client, citizen_id, case_id, sagsbehandler_id, test=test)
    if skal_afslutte:
        aflever_til_sagsbehandler(item, "FASIT-trinnet er kontrolleret. SharePoint-linjen er bevaret i denne version.")
    else:
        aflever_til_sagsbehandler(item, "Sagsakterne er bekræftet gemt på sagen i FASIT.")


async def behandel_page(item, session, page, test: bool = False) -> None:
    if not isinstance(item.data, dict):
        raise TypeError("item.data skal være en dictionary.")
    try:
        sharepoint_data = hent_aktuelle_sharepoint_data(item)
        if not _skal_behandles_af_robot(sharepoint_data):
            udsaet_til_naeste_dag(item, "SharePoint-itemet er ikke markeret til robotbehandling.")
            return

        if (_ja(sharepoint_data, cfg.FIELD_DELETE_ROW)
                or _ja(sharepoint_data, cfg.FIELD_CASE_FILE_RECEIVED)):
            await _behandl_fasit(item, session, page, sharepoint_data, test=test)
            return
        consent = required_text(sharepoint_data, cfg.FIELD_CONSENT)
        if consent.casefold() == cfg.VALUE_YES.casefold():
            await _send_myndighedsbrev(item, sharepoint_data)
            return

        if not mangler_state(item.data, States.BORGERBREV_SENDT_TIL_SIGNERING):
            _kontroller_signering(item)
            return

        if consent.casefold() == cfg.VALUE_NO.casefold():
            await _send_borgerbrev(item, sharepoint_data, test=test)
            return

        logger.info("Samtykkestatus %r udløser ingen automatisk handling.", consent)
    except ValueError as error:
        logger.warning("Sagen kan ikke behandles automatisk: %s", error)
        aflever_til_sagsbehandler(item, str(error))
