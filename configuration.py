"""
Konfiguration for processen Anmod om aktindsigt hos andre.

Filen indeholder kun værdier, som kan ændres uden at ændre
proceslogikken.

Secrets og interne serviceadresser ligger i Automation Server.
"""


# ------------------------------------------------------------
# SHAREPOINT
# ------------------------------------------------------------

SHAREPOINT_SITE_NAME = "Automatisering"

SHAREPOINT_LIST_NAME = (
    "Anmodning om aktindsigt hos andre"
)

SHAREPOINT_TEMPLATE_FOLDER = (
    "RPA - Processer/"
    "anmodning-om-aktindsigt-hos-andre/"
    "Skabeloner"
)

BORGERBREV_TEMPLATE_FILE_NAME = (
    "Samtykke_til_borger.docx"
)

MYNDIGHEDSBREV_TEMPLATE_FILE_NAME = (
    "Anmodning_til_myndighed.docx"
)

RYKKERBREV_TEMPLATE_FILE_NAME = (
    "Rykker_til_myndighed.docx"
)


# ------------------------------------------------------------
# GENEREREDE DOKUMENTER
# ------------------------------------------------------------

BORGERBREV_DOCX_FILE_NAME = (
    "Samtykke til borger.docx"
)

BORGERBREV_PDF_FILE_NAME = (
    "Samtykke til borger.pdf"
)

MYNDIGHEDSBREV_DOCX_FILE_NAME = (
    "Anmodning om aktindsigt.docx"
)

MYNDIGHEDSBREV_PDF_FILE_NAME = (
    "Anmodning om aktindsigt.pdf"
)

RYKKERBREV_DOCX_FILE_NAME = (
    "Rykker om aktindsigt.docx"
)

RYKKERBREV_PDF_FILE_NAME = (
    "Rykker om aktindsigt.pdf"
)


# ------------------------------------------------------------
# SHAREPOINT-VEDHÆFTNINGER
# ------------------------------------------------------------

UNSIGNED_CONSENT_FILE_NAME = (
    "Sendt til signering hos borger - ikke signeret.pdf"
)

REGENERATED_UNSIGNED_CONSENT_FILE_NAME = "Borgerbrev regenereret - ikke sendt igen - {timestamp}.pdf"

SIGNED_CONSENT_FILE_NAME = (
    "Samtykke fra borger - signeret.pdf"
)

ORAL_WRITTEN_CONSENT_PDF_FILE_NAME = (
    "Samtykke fra borger - mundtligt-skriftligt.pdf"
)

AUTHORITY_CONSENT_ATTACHMENT_FILE_NAME = (
    "Samtykke fra borger.pdf"
)

ARCHIVED_AUTHORITY_LETTER_FILE_NAME = (
    "Afsendt anmodning om aktindsigt.pdf"
)

REGENERATED_AUTHORITY_LETTER_FILE_NAME = (
    "Regenereret anmodning om aktindsigt.pdf"
)

ARCHIVED_REMINDER_FILE_NAME = (
    "Afsendt rykker om aktindsigt.pdf"
)

REGENERATED_REMINDER_FILE_NAME = (
    "Regenereret rykker om aktindsigt.pdf"
)

CONSENT_IMAGE_EXTENSIONS = (
    ".bmp",
    ".gif",
    ".jpeg",
    ".jpg",
    ".png",
    ".tif",
    ".tiff",
    ".webp",
)


# Sagsakter, som sagsbehandleren vedhæfter direkte på SharePoint-linjen.
MODTAGNE_SAGSAKT_ENDelser = (".msg", ".pdf")

# Navne, som er reserveret til robottens egne SharePoint-vedhæftninger.
ROBOT_VEDHAEFTNINGSNAVNE = (
    UNSIGNED_CONSENT_FILE_NAME,
    SIGNED_CONSENT_FILE_NAME,
    ORAL_WRITTEN_CONSENT_PDF_FILE_NAME,
    AUTHORITY_CONSENT_ATTACHMENT_FILE_NAME,
    ARCHIVED_AUTHORITY_LETTER_FILE_NAME,
    REGENERATED_AUTHORITY_LETTER_FILE_NAME,
    ARCHIVED_REMINDER_FILE_NAME,
    REGENERATED_REMINDER_FILE_NAME,
)

# Bruges, hvis din lokale kode gemmer regenererede borgerbreve med tidsstempel.
ROBOT_VEDHAEFTNINGSPRAEFIKSER = (
    "Borgerbrev regenereret - ikke sendt igen - ",
)


CASE_FILE_EXTENSIONS = (
    ".eml",
)


# ------------------------------------------------------------
# WORD-PLADSHOLDERE
# ------------------------------------------------------------

BORGERBREV_PLACEHOLDERS = (
    "NAVN",
    "ADRESSE",
    "POSTNUMMER_BY",
    "CPR",
    "DATO",
    "SAGSTYPE_OG_DATO",
    "INSTITUTIONSNAVN",
)

MYNDIGHEDSBREV_PLACEHOLDERS = (
    "DATO",
    "NAVN",
    "CPR",
    "SAGSTYPE",
    "INSTITUTIONSNAVN",
    "FLEKSJOB",
)

RYKKERBREV_PLACEHOLDERS = (
    "DATO",
    "SAGSTYPE",
    "INSTITUTIONSNAVN",
)

# ------------------------------------------------------------
# FLEKSJOBSAG
# ------------------------------------------------------------

# Værdien sammenlignes med sagstypen efter fjernelse af:
#
#     " - DD-MM-ÅÅÅÅ"
#
# Sammenligningen sker uden forskel på store og små bogstaver.
FLEXJOB_CASE_TYPE_VALUE = "Flexjobsag"

# Linjeskift bevares af q-word som Word-linjeskift.
FLEXJOB_AUTHORITY_TEXT = (
    "Borgeren er visiteret til fleksjob\n"
    "Hvis borgeren er visiteret til fleksjob, beder vi desuden "
    "om at modtage:\n"
    "• datoen for visitation til fleksjob\n"
    "• afgørelser vedrørende fleksjob og øvrige relevante afgørelser\n"
    "• lægelige oplysninger\n"
    "• relevante journalnotater\n"
    "• øvrige oplysninger og dokumenter, der har dannet grundlag "
    "for visitationen.\n"
    "\n"
    "Vi beder jer desuden om at frigive borgerens sag i VITAS, "
    "så Haderslev Kommune kan overtage den."
)


# ------------------------------------------------------------
# SIGNERINGSPORTALEN
# ------------------------------------------------------------

SIGNING_WORKFLOW_NAME = (
    "Samtykke til indhentning af sagsakter"
)

SIGNING_RECIPIENT_TYPE = "DigitalPost"

SIGNING_MESSAGE = (
    "Dokumentet skal underskrives."
)

SIGNING_EXPIRY_DAYS = 14


# ------------------------------------------------------------
# FRISTER
# ------------------------------------------------------------

AUTHORITY_RESPONSE_DAYS = 0.0001 # sæt fx til 0.0001 til test. Fra myndighedsbrevet sendes, til rykkeren må sendes
AUTHORITY_REMINDER_RESPONSE_DAYS = 0.00001 # Fra rykkeren sendes, til sagen overdrages til sagsbehandler.


# ------------------------------------------------------------
# FASIT
# ------------------------------------------------------------

FASIT_CREDENTIAL_NAME = "DIRXOPS"

# Journalisering af modtagne sagsakter. Mailrobottens filfilter er uændret.
FASIT_CASE_FILE_EXTENSIONS = (".msg", ".eml")
FASIT_CONSENT_JOURNAL_TITLE_PREFIX = "Samtykke modtaget"
FASIT_JOURNAL_TITLE_PREFIX = "Sagsakt modtaget fra"
FASIT_JOURNAL_NOTE_TYPE = "Dokument"
FASIT_JOURNAL_SOURCE = "Ikke angivet"
FASIT_JOURNAL_TEXT = "Se vedhæftede sagsakter."



FASIT_TASK_CATEGORY_ID = "0946fe7a-d210-e411-ab9a-00155d000f16"
FASIT_TASK_CASE_TYPE = "opgave"
FASIT_TASK_STATUS = "Planlagt" #Bruges til validering om sagen er oprettet"
FASIT_TASK_TITLE = "Sagsakter modtaget"

FASIT_TASK_DESCRIPTION = (
    "Robotten har indhentet og journaliseret sagsakter. "
    "Sagen er klar til sagsbehandlerens videre behandling."
)

FASIT_TASK_DUE_DAYS = 0


# ------------------------------------------------------------
# SHAREPOINT-FELTNAVNE
# ------------------------------------------------------------

FIELD_ID = "id"
FIELD_CPR = "CPR"
FIELD_P_NUMBER = "P-nummer"
FIELD_INSTITUTION = "Institutionsnavn"
FIELD_CONSENT = "Er der givet samtykke?"

FIELD_LETTER_STATUS = (
    "Brevstatus til virksomhed-myndighed"
)

FIELD_CASE_FILE_RECEIVED = (
    "Modtaget sagsakter?"
)

FIELD_ROBOT_COMMENT = "Robot kommentar"
FIELD_HANDLED_BY = "Behandles af"
FIELD_DELETE_ROW = "Slet linjen?"
FIELD_CASE_NUMBER = "Sagsnr"
FIELD_CASE_TYPE_AND_DATE = "Sagstype og dato"


# ------------------------------------------------------------
# SHAREPOINT-VÆRDIER
# ------------------------------------------------------------

VALUE_YES = "Ja"
VALUE_CASE_FILES_NOT_REQUIRED = "Skal ikke indhentes"
VALUE_NO = "Nej"
VALUE_ROBOT = "Robot"
VALUE_CASEWORKER = "Sagsbehandler"

VALUE_CONSENT_ORAL_WRITTEN = (
    "Mundtligt/skriftligt"
)

VALUE_CONSENT_DIGITAL = "Digitalt"
VALUE_LETTER_NOT_SENT = "Ikke sendt"
VALUE_LETTER_SENT = "Sendt brev"
VALUE_REMINDER_SENT = "Sendt rykkerbrev"





