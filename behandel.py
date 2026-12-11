"""Stateblokke i sagens rækkefølge. Handlinger ligger i separate moduler."""
import logging
from copy import deepcopy

from q_haderslev_vbo.automation_server.ats_update_item_data import update_item_data
from q_haderslev_vbo.diverse.test_stop import test_stop

import procesdata as pd
import sharepoint_aktindsigt as sp
import fasit_afslutning as fasit
import journalisering_trin as journal
import brev_til_borger as borger
import brev_til_virksomhed_myndighed as myndighed
import configuration as cfg
import fasit_sag as fasit_sag


class States:
    # SAGSAKT_GEMT bruges pr. fil i journalisering_trin.py.
    # Samtykke har også et filspecifikt checkpoint dér.

    BORGERBREV_GENERERET = '0.5 Brev til borger genereret'
    BORGERBREV_SENDT_TIL_SIGNERING = '1.0 Brev sendt til borger og afventer signering'

    SIGNERINGSFLOW_AFSLUTTET = '1.1 Signeringsflow afsluttet ved mundtligt/skriftligt samtykke'
    SIGNERINGSFLOW_STOPPET_UDEN_INDHENTNING = '1.2 Signeringsflow afklaret uden indhentning'

    DIGITALT_SAMTYKKE_MODTAGET = '1.5 Digitalt samtykke modtaget'
    DIGITALT_SAMTYKKE_GEMT_SHAREPOINT = '1.6 Signeret samtykke gemt i SharePoint'

    SAMTYKKE_GEMT_FASIT = '1.7 Samtykke gemt i Fasit'

    MYNDIGHEDSBREV_GENERERET = '1.8 Brev til virksomhed-myndighed genereret'
    MYNDIGHEDSBREV_GEMT_SHAREPOINT = '2.2 Brev til virksomhed-myndighed gemt på SharePoint'
    MYNDIGHEDSBREV_SENDT = '2.0 Sendt brev til virksomhed-myndighed'

    RYKKERBREV_GENERERET = '2.4 Rykkerbrev genereret'
    RYKKERBREV_GEMT_SHAREPOINT = '2.7 Rykkerbrev gemt på SharePoint'
    RYKKERBREV_SENDT = '2.5 Rykkerbrev sendt til virksomhed-myndighed'

    SAGSAKT_GEMT = '3.0 Sagsakt gemt i Fasit: '

    SHAREPOINT_SLETNING_PAABEGYNDT = '4.1 SharePoint-sletning paabegyndt'
    SHAREPOINT_LINJE_SLETTET = '4.2 SharePoint-linje slettet'

    FASIT_OPGAVE_OPRETTET = '4.0 Afsluttende opgave oprettet i Fasit'


async def behandel_page(item, session, page, test: bool = False) -> None:
    logger = logging.getLogger(__name__)
    data = item.data
    if not isinstance(data, dict):
        raise TypeError("item.data skal være en dictionary.")

    def mangler_state(state, step):
        if pd._har_state(item, state):
            log_step(step, f'Skip "{state}"')
            return False
        return True

    def set_state(state):
        update_item_data(data, item=item, state=state)

    def log_step(step, text):
        logger.info(f"[{step}] {text}")

    try:
        if pd._har_state(item, States.SHAREPOINT_LINJE_SLETTET):
            return

        data["defer"] = None
        update_item_data(data, item=item)

        # Genstart efter sletning, hvis ATS ikke nåede at gemme slutstaten.
        sletning_genoptages = pd._har_state(item, States.SHAREPOINT_SLETNING_PAABEGYNDT)
        allerede_slettet = sletning_genoptages and not sp.sharepoint_linje_findes(item)
        if not allerede_slettet:
            sharepoint = sp.hent_aktuelle_sharepoint_data(item)
            modtaget = sp._ja(sharepoint, cfg.FIELD_CASE_FILE_RECEIVED)
            slet = sp._ja(sharepoint, cfg.FIELD_DELETE_ROW)
            uden_indhentning = (
                str(
                    sharepoint.get(
                        cfg.FIELD_CASE_FILE_RECEIVED
                    ) or ""
                ).strip().casefold()
                == cfg.VALUE_CASE_FILES_NOT_REQUIRED.casefold()
            )
            # Afvent sagsbehandlerens godkendelse af særlig afslutning.
            if uden_indhentning and not slet:
                besked = (
                    "Sagsakter skal ikke indhentes. "
                    "Afventer sagsbehandlerens godkendelse. "
                    "Sæt 'Slet linjen?' til Ja, når sagen må afsluttes."
                )

                sp.gem_sharepoint_opdateringer(
                    item,
                    {},
                    robot_kommentar=besked,
                )

                sp.udsaet_til_naeste_dag(
                    item,
                    besked,
                )
                return
            if (
                not sp._skal_behandles_af_robot(sharepoint)
                and not modtaget
                and not (uden_indhentning and slet)
            ):
                sp.udsaet_til_naeste_dag(item, "Afventer sagsbehandler i SharePoint.")
                return
            if await test_stop("KONTROLLER_FASIT_SAG", item, test=test):
                sharepoint = data["box"]["sharepoint"]
                begrundelse = await fasit_sag.hent_begrundelse_for_ikke_aktiv_sag(
                    item, sharepoint
                )
                if begrundelse is not None:
                    sp.aflever_til_sagsbehandler(item, begrundelse)
                    return
        else:
            sharepoint, modtaget, slet = data["box"]["sharepoint"], False, False
            uden_indhentning = False

        brev_sendt = pd._har_state(item, States.MYNDIGHEDSBREV_SENDT)
        borgerbrev_sendt = pd._har_state(item, States.BORGERBREV_SENDT_TIL_SIGNERING)
        samtykke = ""
        if not (
            allerede_slettet
            or modtaget
            or brev_sendt
            or uden_indhentning
        ):
            samtykke = pd.required_text(sharepoint, cfg.FIELD_CONSENT).casefold()


        # ==========================================================
        step = "BORGERBREV_SENDT_TIL_SIGNERING"
        # ==========================================================
        state = getattr(States, step)
        # Hvis sendt-staten mangler, og samtykke er Nej (fra sharepoint), bruges box.sharepoint
        # til at danne PDF'en. Et gemt flow_id forhindrer ny afsendelse.
        # Uden flow_id afgør teststoppet, om handlingen køres.
        # Valg 3 springer kun dette trin over, uden at sætte state eller defer.
        # Ved succes gemmes staten, og itemet udsættes til næste dag.

        if mangler_state(state, step): 
            if (
                not uden_indhentning
                and samtykke == cfg.VALUE_NO.casefold()
            ):
                if borger.har_signeringsflow(item) or await test_stop(
                    "SEND_BORGERBREV", item, test=test
                ):
                    sharepoint = item.data["box"]["sharepoint"]
                    if borger.send_borgerbrev(item, sharepoint):
                        set_state(state)
                        sp.udsaet_til_naeste_dag(item, "Afventer digital signering.")


        # ==========================================================
        step = "SIGNERINGSFLOW_AFSLUTTET"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if (
                not allerede_slettet
                and samtykke == cfg.VALUE_CONSENT_ORAL_WRITTEN.casefold()
                and borger.har_signeringsflow(item)
            ):
                if await test_stop(
                    "SIGNERINGSFLOW_AFSLUTTET",
                    item,
                    test=test,
                ):
                    if borger.afslut_signeringsflow_ved_manuelt_samtykke(item):
                        set_state(state)

        flow_id = None #Når det er udfyldt, så vil den aldrig sende igen.
        if (
            not uden_indhentning
            and samtykke == cfg.VALUE_NO.casefold()
            and borgerbrev_sendt
        ):
            flow_id, manuel, vent = borger.hent_signeringsudfald(item)
            if manuel:
                sp.aflever_til_sagsbehandler(item, manuel)
            elif vent:
                sp.udsaet_til_naeste_dag(item, vent)

        # ==========================================================
        step = "SIGNERINGSFLOW_STOPPET_UDEN_INDHENTNING"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if uden_indhentning and slet:
                if await test_stop(
                    "SIGNERINGSFLOW_STOPPET_UDEN_INDHENTNING",
                    item,
                    test=test,
                ):
                    if borger.afslut_signeringsflow_uden_indhentning(item):
                        set_state(state)
        # Ved særlig afslutning bruges den aktuelle signeringsstatus.
        # Et allerede underskrevet samtykke skal stadig gemmes og journaliseres.
        if uden_indhentning and slet:
            signing_data = data.get("box", {}).get("signeringsportal", {})

            if signing_data.get("status") == "Signed":
                flow_id = signing_data.get("flow_id")

        # ==========================================================
        step = "DIGITALT_SAMTYKKE_GEMT_SHAREPOINT"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if flow_id and borger.gem_signeret_samtykke(item, flow_id):
                set_state(state)

        # ==========================================================
        step = "DIGITALT_SAMTYKKE_MODTAGET"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if flow_id and pd._har_state(item, States.DIGITALT_SAMTYKKE_GEMT_SHAREPOINT):

                if uden_indhentning and slet:
                    sharepoint = sp.gem_sharepoint_opdateringer(
                        item,
                        {cfg.FIELD_CONSENT: cfg.VALUE_CONSENT_DIGITAL},
                        robot_kommentar="Signeret samtykke er modtaget og vedhæftet.",
                    )
                else:
                    sharepoint = borger.registrer_samtykke(item)

                set_state(state)

        # Hent den aktuelle samtykkeform efter eventuel digital signering.
        samtykke = str(
            sharepoint.get(cfg.FIELD_CONSENT) or ""
        ).strip().casefold()

        gyldigt_samtykke = samtykke in {
            cfg.VALUE_CONSENT_DIGITAL.casefold(),
            cfg.VALUE_CONSENT_ORAL_WRITTEN.casefold(),
        }

        # ==========================================================
        step = "SAMTYKKE_GEMT_FASIT"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if gyldigt_samtykke and samtykke in {
                cfg.VALUE_CONSENT_DIGITAL.casefold(),
                cfg.VALUE_CONSENT_ORAL_WRITTEN.casefold(),
            }:
                if await test_stop(
                    "SAMTYKKE_GEMT_FASIT",
                    item,
                    test=test,
                ):
                    if await journal.journaliser_samtykke(
                        item,
                        session,
                        page,
                        item.data["box"]["sharepoint"],
                        state + ": ",
                    ):
                        set_state(state)

        # ==========================================================
        step = "MYNDIGHEDSBREV_GEMT_SHAREPOINT"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if gyldigt_samtykke and not uden_indhentning:
                if myndighed.gem_myndighedsbrev(item, sharepoint):
                    set_state(state)

        # ==========================================================
        step = "MYNDIGHEDSBREV_SENDT"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if (
                gyldigt_samtykke
                and not uden_indhentning
                and pd._har_state(item, States.MYNDIGHEDSBREV_GEMT_SHAREPOINT)
            ):
                if await myndighed.send_myndighedsbrev(item):
                    myndighed.opdater_myndighedsbrev(item)
                    set_state(state)
                    sp.udsaet_til_naeste_dag(item, "Afventer svar fra virksomhed eller myndighed.")

        rykker_sendt = pd._har_state(item, States.RYKKERBREV_SENDT)
        rykkerfrist = (
            not uden_indhentning
            and brev_sendt
            and not modtaget
            and not allerede_slettet
            and not rykker_sendt
            and myndighed.frist_naaet(item)
        )

        # ==========================================================
        step = "RYKKERBREV_GENERERET"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if rykkerfrist and myndighed.opret_rykkerbrev_pdf(sharepoint):
                set_state(state)

        # ==========================================================
        step = "RYKKERBREV_GEMT_SHAREPOINT"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if rykkerfrist and pd._har_state(item, States.RYKKERBREV_GENERERET):
                if myndighed.gem_rykker(item, sharepoint):
                    set_state(state)

        # ==========================================================
        step = "RYKKERBREV_SENDT"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if rykkerfrist and pd._har_state(item, States.RYKKERBREV_GEMT_SHAREPOINT):
                if await myndighed.send_rykker(item):
                    myndighed.opdater_rykker(item)
                    set_state(state)
                    sp.udsaet_til_naeste_dag(item, "Afventer svar fra virksomhed eller myndighed.")

        if (
            brev_sendt
            and not uden_indhentning
            and not modtaget
            and not allerede_slettet
        ):
            if rykker_sendt and myndighed.frist_naaet(item, efter_rykker=True):
                sp.aflever_til_sagsbehandler(item, "Der er ikke modtaget sagsakter efter anmodning og rykker.")
            elif not rykkerfrist:
                sp.udsaet_til_naeste_dag(item, "Afventer svar fra virksomhed eller myndighed.")

        # Journalisering genvurderer nye bilag ved hver kørsel. States gemmes pr. fil.
        filer = None
        sidste_linje = False
        sletning_klar = False
        if modtaget or (uden_indhentning and slet):
            oprindeligt_id = pd.required_text(sharepoint, cfg.FIELD_ID)
            if uden_indhentning:
                import asyncio

                grupper = await asyncio.to_thread(
                    sp.hent_klassificerede_vedhaeftninger,
                    sharepoint,
                )

                filer = grupper["sagsakter"]

                if filer:
                    filer = await journal.journaliser_sagsakter(
                        item,
                        session,
                        page,
                        sharepoint,
                        States.SAGSAKT_GEMT,
                    )
            else:
                filer = await journal.journaliser_sagsakter(
                    item,
                    session,
                    page,
                    sharepoint,
                    States.SAGSAKT_GEMT,
                )
            for navn in filer:
                filstate = States.SAGSAKT_GEMT + navn
                if mangler_state(filstate, "SAGSAKT_GEMT"):
                    set_state(filstate)

            if not slet:
                sp.aflever_til_sagsbehandler(item, "Sagsakter journaliseret. Afventer kontrol og Slet linjen? = Ja.")
            else:
                sharepoint = sp.hent_aktuelle_sharepoint_data(item)
                slet = sp._ja(sharepoint, cfg.FIELD_DELETE_ROW)
                if slet:
                    sidste_linje = (
                        False
                        if uden_indhentning
                        else await sp.er_sidste_linje(sharepoint)
                    )
                else:
                    sp.udsaet_til_naeste_dag(item, "Afventer godkendelse af sletning.")

        # ==========================================================
        step = "FASIT_OPGAVE_OPRETTET"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if sidste_linje:
                if await test_stop("FASIT_OPRET_OPGAVE", item, test=test):
                    if pd.required_text(data["box"]["sharepoint"], cfg.FIELD_ID) != oprindeligt_id:
                        raise RuntimeError("SharePoint-id blev ændret under teststop.")
                    task_id = await fasit.opret_fasit_opgave(item, data["box"]["sharepoint"])
                    if task_id:
                        data["box"].setdefault("fasit", {}).update(task_id=task_id, task_creation_pending=False)
                        set_state(state)

        if (
            (modtaget or uden_indhentning)
            and slet
            and (
                not sidste_linje
                or pd._har_state(
                    item,
                    States.FASIT_OPGAVE_OPRETTET,
                )
            )
        ):
            sletning_klar = await sp.klar_til_sletning(item, oprindeligt_id, filer)
            if not sletning_klar:
                sp.udsaet_til_naeste_dag(item, "Slettegodkendelse eller bilag er ændret siden journalisering.")

        # ==========================================================
        step = "SHAREPOINT_SLETNING_PAABEGYNDT"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if sletning_klar:
                set_state(state)

        # ==========================================================
        step = "SHAREPOINT_LINJE_SLETTET"
        # ==========================================================
        state = getattr(States, step)

        if mangler_state(state, step):
            if allerede_slettet or (sletning_klar and await sp.slet_sharepoint_linje(item)):
                set_state(state)

        if samtykke and samtykke != cfg.VALUE_NO.casefold() and not gyldigt_samtykke:
            raise ValueError("SharePoint har en samtykkestatus, som robotten ikke kan behandle (måske mangler billede fil)")
    except ValueError as error:
        logger.warning("Sagen kan ikke behandles automatisk: %s", error)
        sp.aflever_til_sagsbehandler(item, str(error))

