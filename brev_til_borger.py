"""Borgerbrev, Datafordeler, q-word, Gotenberg og Signeringsportalen."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

import configuration as cfg
from q_datafordeleren_api.functionality.datafordeler_use import get_aktuel_navn_og_adresse
from q_gotenberg.fil_til_pdf import konverter_fil_til_pdf
from q_sharepoint_api.functionality.sp_list_attachments import add_attachment_to_item
from q_sharepoint_api.sp_api import get_client
from q_signeringsportalen_api import SigneringsportalClient
from q_word.udfyld_skabelon import udfyld_word_skabelon

from sharepoint_aktindsigt import gem_sharepoint_opdateringer
from procesdata import parse_utc_datetime
from procesdata import required_text
from datetime import datetime, timedelta, timezone
from q_haderslev_vbo.automation_server.ats_update_item_data import update_item_data


def _required(data: dict[str, Any], key: str) -> str:
    value = str(data.get(key) or "").strip()
    if not value:
        raise ValueError(f"Oplysningerne mangler feltet {key!r}.")
    return value


def normalize_cpr(cpr: str) -> str:
    value = "".join(character for character in str(cpr) if character.isdigit())
    if len(value) != 10:
        raise ValueError("CPR skal indeholde præcis 10 cifre.")
    return value


def dansk_dato(value: date) -> str:
    months = (
        "januar", "februar", "marts", "april", "maj", "juni",
        "juli", "august", "september", "oktober", "november", "december",
    )
    return f"{value.day}. {months[value.month - 1]} {value.year}"


def hent_skabelon_bytes(file_name: str) -> bytes:
    folder = str(cfg.SHAREPOINT_TEMPLATE_FOLDER).strip().strip("/")
    name = str(file_name).strip().lstrip("/")
    if not folder or not name:
        raise ValueError("Skabelonmappe og filnavn skal være udfyldt.")
    client = get_client()
    site_id = client.get_site_id(cfg.SHAREPOINT_SITE_NAME)
    result = client.download_file_to_memory_by_path(
        site_id=site_id,
        file_path=f"{folder}/{name}",
    )
    content = result.get("file_bytes") if isinstance(result, dict) else None
    if not isinstance(content, bytes) or not content.startswith(b"PK"):
        raise ValueError(f"Skabelonen {name!r} er ikke en gyldig DOCX.")
    return content


def hent_borgeroplysninger(cpr: str) -> dict[str, str]:
    result = get_aktuel_navn_og_adresse(normalize_cpr(cpr))
    if not isinstance(result, dict):
        raise TypeError("Datafordeleren returnerede ikke en dictionary.")
    checks = (
        ("cpr_format_ok", "Datafordeleren afviste CPR-formatet."),
        ("findes", "CPR-nummeret blev ikke fundet i Datafordeleren."),
        ("har_aktuel_navn", "Der blev ikke fundet et aktuelt navn."),
        ("har_aktuel_adresse", "Der blev ikke fundet en aktuel adresse."),
        ("kan_sendes_brev", str(result.get("kan_sendes_brev_aarsag") or "Der kan ikke sendes brev.")),
    )
    for key, message in checks:
        if not result.get(key, False):
            raise ValueError(message)
    values = {
        "navn": str(result.get("navn") or "").strip(),
        "adresse": str(result.get("adresse_linje") or "").strip(),
        "postnummer_by": str(result.get("by_postnr") or "").strip(),
    }
    if not all(values.values()):
        raise ValueError("Datafordeleren returnerede ikke komplette adresseoplysninger.")
    return values


def opret_borgerbrev_pdf(sharepoint_data: dict[str, Any]) -> bytes:
    cpr = normalize_cpr(_required(sharepoint_data, cfg.FIELD_CPR))
    citizen = hent_borgeroplysninger(cpr)
    values = {
        "NAVN": citizen["navn"],
        "ADRESSE": citizen["adresse"],
        "POSTNUMMER_BY": citizen["postnummer_by"],
        "CPR": cpr,
        "DATO": dansk_dato(date.today()),
        "SAGSTYPE_OG_DATO": _required(sharepoint_data, cfg.FIELD_CASE_TYPE_AND_DATE),
        "INSTITUTIONSNAVN": _required(sharepoint_data, cfg.FIELD_INSTITUTION),
    }
    missing = [name for name in cfg.BORGERBREV_PLACEHOLDERS if name not in values]
    if missing:
        raise ValueError("Manglende Word-værdier: " + ", ".join(missing))
    docx = udfyld_word_skabelon(
        skabelon_bytes=hent_skabelon_bytes(cfg.BORGERBREV_TEMPLATE_FILE_NAME),
        vaerdier=values,
    )
    pdf = konverter_fil_til_pdf(
        filnavn=cfg.BORGERBREV_DOCX_FILE_NAME,
        filindhold=docx,
    )
    if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-"):
        raise ValueError("Borgerbrevet blev ikke konverteret til en gyldig PDF.")
    return pdf


def gem_pdf_paa_sharepoint(item, pdf_bytes: bytes, file_name: str) -> None:
    if not isinstance(pdf_bytes, bytes) or not pdf_bytes.startswith(b"%PDF-"):
        raise ValueError("Dokumentet er ikke en gyldig PDF.")
    sharepoint_data = item.data.get("box", {}).get("sharepoint")
    if not isinstance(sharepoint_data, dict):
        raise ValueError("ATS-itemet mangler box.sharepoint.")
    add_attachment_to_item(
        site_name=cfg.SHAREPOINT_SITE_NAME,
        list_name=cfg.SHAREPOINT_LIST_NAME,
        item_id=_required(sharepoint_data, cfg.FIELD_ID),
        file_name=file_name,
        file_bytes=pdf_bytes,
    )


def opret_signeringsflow(cpr: str, pdf_bytes: bytes) -> dict[str, Any]:
    created_at = datetime.now(timezone.utc)
    normalized_cpr = normalize_cpr(cpr)
    with SigneringsportalClient.from_automation_server() as client:
        if not client.kan_modtage_digital_post_cpr(normalized_cpr):
            raise ValueError("Borgeren kan ikke modtage Digital Post.")
        result = client.opret_signeringsopgave(
            navn=cfg.SIGNING_WORKFLOW_NAME,
            pdf_filer=[{"titel": cfg.BORGERBREV_PDF_FILE_NAME, "indhold": pdf_bytes}],
            underskrivere=[{
                "identifikator": normalized_cpr,
                "type": cfg.SIGNING_RECIPIENT_TYPE,
                "besked": cfg.SIGNING_MESSAGE,
            }],
            should_creator_sign=False,
            is_structured=False,
        )
    flow_id = str(result.flow_id or "").strip()
    if not flow_id:
        raise RuntimeError("Signeringsportalen returnerede ikke flow_id.")
    return {
        "flow_id": flow_id,
        "status": "Pending",
        "created_at": created_at.isoformat(),
        "updated_at": created_at.isoformat(),
    }


def hent_signeringsstatus(flow_id: str):
    with SigneringsportalClient.from_automation_server() as client:
        return client.hent_signeringsstatus(flow_id)

def afslut_signeringsflow_ved_manuelt_samtykke(item) -> bool:
    """
    Afslutter et eksisterende signeringsflow, når borgeren
    har givet mundtligt/skriftligt samtykke.

    - Kontrollerer samtykkeformen på SharePoint.
    - Kontrollerer at samtykkedokumentationen findes.
    - Henter den aktuelle status fra Signeringsportalen.
    - Sletter kun et workflow med status Pending.
    - Bevarer flow_id i ATS.
    - Gemmer den nye status og tidspunktet i ATS.

    Returnerer:
        True: Signeringsflowet er afsluttet eller allerede lukket.
        False: Der findes ikke et signeringsflow.

    Funktionen sætter ikke processtate.
    """

    from brev_til_virksomhed_myndighed import hent_samtykke_som_pdf

    # ==========================================================
    # KONTROLLÉR SAMTYKKEFORM
    # ==========================================================

    sharepoint_data = (
        item.data.get("box", {}).get("sharepoint")
    )

    if not isinstance(sharepoint_data, dict):
        raise ValueError(
            "ATS-itemet mangler box.sharepoint."
        )

    samtykke = str(
        sharepoint_data.get(cfg.FIELD_CONSENT) or ""
    ).strip().casefold()

    if samtykke != cfg.VALUE_CONSENT_ORAL_WRITTEN.casefold():
        return False

    # ==========================================================
    # FIND EKSISTERENDE SIGNERINGSFLOW
    # ==========================================================

    signing_data = (
        item.data.get("box", {}).get("signeringsportal")
    )

    if not isinstance(signing_data, dict):
        return False

    flow_id = str(
        signing_data.get("flow_id") or ""
    ).strip()

    if not flow_id:
        return False

    # ==========================================================
    # KONTROLLÉR SAMTYKKEDOKUMENTATION
    # ==========================================================

    # Genbruger den eksisterende funktion, der finder
    # eller opretter samtykke-PDF'en på SharePoint.

    pdf_navn, pdf = hent_samtykke_som_pdf(item)

    if (
        not pdf_navn
        or not isinstance(pdf, bytes)
        or not pdf.startswith(b"%PDF-")
    ):
        raise ValueError(
            "Mundtligt/skriftligt samtykke mangler "
            "gyldig PDF-dokumentation på SharePoint."
        )

    # ==========================================================
    # KONTROLLÉR SIGNERINGSSTATUS
    # ==========================================================

    with SigneringsportalClient.from_automation_server() as client:

        status = client.hent_signeringsstatus(flow_id)

        # ======================================================
        # SLET KUN HVIS WORKFLOWET AFVENTER SIGNERING
        # ======================================================

        if status.afventer:

            client.slet_signeringsopgave(flow_id)

            ny_status = "Deleted"

        elif status.er_afsluttet_uden_signatur:

            # Allerede lukket, udløbet eller slettet.
            ny_status = status.status

        elif status.er_signeret:

            # Et signeret workflow må ikke slettes.
            raise ValueError(
                "Signeringsflowet er allerede underskrevet. "
                "Kontrollér samtykkeformen på SharePoint."
            )

        else:

            raise RuntimeError(
                f"Ukendt signeringsstatus: {status.status!r}."
            )

    # ==========================================================
    # GEM RESULTAT I ATS
    # ==========================================================

    now = datetime.now(timezone.utc).isoformat()

    signing_data.update({
        "status": ny_status,
        "updated_at": now,
        "closed_at": now,
        "closed_reason": "Mundtligt/skriftligt samtykke modtaget",
    })

    update_item_data(
        item.data,
        item=item,
    )

    return True

def afslut_signeringsflow_uden_indhentning(item) -> bool:
    """
    Afklarer et eksisterende signeringsflow, når sagsakter
    ikke længere skal indhentes.

    Pending:
        Annullerer signeringsflowet.

    Signed:
        Bevarer signeringsflowet og den underskrevne PDF.

    Inactive, Expired eller Deleted:
        Fortsætter uden ny annullering.

    Returnerer True, når signeringsflowet er afklaret.
    Funktionen sætter ikke processtate.
    """

    signing_data = item.data.get(
        "box", {}
    ).get("signeringsportal")

    if not isinstance(signing_data, dict):
        return True

    flow_id = str(
        signing_data.get("flow_id") or ""
    ).strip()

    if not flow_id:
        return True

    with SigneringsportalClient.from_automation_server() as client:

        status = client.hent_signeringsstatus(flow_id)

        if status.afventer:

            client.slet_signeringsopgave(flow_id)
            ny_status = "Deleted"

        elif status.er_signeret:

            ny_status = status.status

        elif status.er_afsluttet_uden_signatur:

            ny_status = status.status

        else:

            raise RuntimeError(
                f"Ukendt signeringsstatus: {status.status!r}"
            )

    signing_data.update({
        "status": ny_status,
        "updated_at": datetime.now(
            timezone.utc
        ).isoformat(),
    })

    update_item_data(
        item.data,
        item=item,
    )

    return True

def hent_signeret_pdf(flow_id: str) -> bytes:
    with SigneringsportalClient.from_automation_server() as client:
        pdf = client.hent_signeret_pdf(flow_id)
    if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-"):
        raise ValueError("Signeringsportalen returnerede ikke en gyldig PDF.")
    return pdf


def _signeringsfrist_udloebet(signing_data: dict[str, Any], now: datetime) -> bool:
    created = parse_utc_datetime(signing_data.get("created_at"), "signeringsportal.created_at")
    return now >= created + timedelta(days=cfg.SIGNING_EXPIRY_DAYS)


def hent_signeringsudfald(item):
    signing_data = item.data.get("box", {}).get("signeringsportal")
    if not isinstance(signing_data, dict):
        raise ValueError("ATS-itemet mangler box.signeringsportal.")
    flow_id = required_text(signing_data, "flow_id")
    status = hent_signeringsstatus(flow_id)
    now = datetime.now(timezone.utc)
    signing_data.update({"status": status.status, "updated_at": now.isoformat()})
    update_item_data(item.data, item=item)

    if status.er_signeret:
        return flow_id, None, None
    if status.afventer:
        if _signeringsfrist_udloebet(signing_data, now):
            return None, f"Samtykket er ikke underskrevet inden for {cfg.SIGNING_EXPIRY_DAYS} dage.", None
        return None, None, "Afventer borgerens digitale signering."
    if status.er_afsluttet_uden_signatur:
        return None, f"Signeringsforløbet sluttede uden underskrift. Status: {status.status}.", None
    raise RuntimeError(f"Ukendt signeringsstatus: {status.status!r}.")


def gem_signeret_samtykke(item, flow_id):
    pdf = hent_signeret_pdf(flow_id)
    gem_pdf_paa_sharepoint(item, pdf, cfg.SIGNED_CONSENT_FILE_NAME)
    return True


def registrer_samtykke(item):
    return gem_sharepoint_opdateringer(
        item,
        {cfg.FIELD_CONSENT: cfg.VALUE_CONSENT_DIGITAL},
        robot_kommentar="Signeret samtykke er modtaget og vedhæftet.",
    )


def har_signeringsflow(item):
    signing_data = item.data.get("box", {}).get("signeringsportal")
    return isinstance(signing_data, dict) and bool(str(signing_data.get("flow_id") or "").strip())


def send_borgerbrev(item, sharepoint_data, pdf=None) -> bool:
    eksisterende = har_signeringsflow(item)
    if eksisterende or pdf is None:
        pdf = opret_borgerbrev_pdf(sharepoint_data)

    if eksisterende:
        filnavn = cfg.REGENERATED_UNSIGNED_CONSENT_FILE_NAME.format(
            timestamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        )
        gem_pdf_paa_sharepoint(item, pdf, filnavn)
        gem_sharepoint_opdateringer(
            item, {},
            robot_kommentar=f"Borgerbrev regenereret: {filnavn}. Ikke sendt igen.",
        )
        return True

    flow = opret_signeringsflow(required_text(sharepoint_data, cfg.FIELD_CPR), pdf)
    update_item_data(item.data, box_updates={"signeringsportal": flow}, item=item)
    gem_pdf_paa_sharepoint(item, pdf, cfg.UNSIGNED_CONSENT_FILE_NAME)
    gem_sharepoint_opdateringer(
        item, {},
        robot_kommentar="Brev er sendt til signering. Vedhæftet PDF er ikke signeret.",
    )
    return True

