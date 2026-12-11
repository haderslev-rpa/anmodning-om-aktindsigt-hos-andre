# Anmodning om aktindsigt hos andre

Dette er en oversigt over processen og sagsbehandlerens opgaver. **Diagrammet viser kun beslutninger og handlinger.** Forklaringerne står i den nummererede oversigt nedenunder, så diagrammet er let at læse på GitHub.

## Procesdiagram

```mermaid
flowchart TD
    A["1 · Opret SharePoint-linje"] --> B["2 · Robot kontrollerer sagen"]
    B --> C{"3 · Samtykke?"}
    C -->|Nej| D["Send til signering og afvent"]
    D --> E{"Underskrevet?"}
    E -->|Ja| F["Gem signeret PDF"]
    E -->|Nej| W["Afvent eller overdrag"]
    C -->|Digitalt| F
    C -->|Mundtligt/skriftligt| G["Billede → PDF; afslut evt. signering"]
    F --> H["4 · Journalisér samtykke"]
    G --> H
    H --> I["5 · Send myndighedsbrev med samtykke"]
    I --> J{"6 · Sagsakter modtaget?"}
    J -->|Nej| K["Afvent / én rykker"]
    K --> J
    J -->|Ja| L["7 · Journalisér nye sagsakter"]
    L --> M["8 · Sagsbehandler kontrollerer"]
    M --> N{"Slet linjen?"}
    N -->|Nej| M
    N -->|Ja| O{"9 · Sidste linje for sagen?"}
    O -->|Ja| P["Opret afsluttende Fasit-opgave"]
    O -->|Nej| Q["Slet godkendt SharePoint-linje"]
    P --> Q
    Q --> R["Afslut ATS-item"]
    classDef human fill:#fff0ce,stroke:#b87900,color:#342000;
    classDef decision fill:#e5f0ff,stroke:#2862a6,color:#102e55;
    class A,M human;
    class C,E,J,N,O decision;
```

> **Læsevejledning:** Gule bokse er sagsbehandlerens opgaver. Blå diamanter er beslutninger. De øvrige bokse er robottrin. Numrene henviser til forklaringerne herunder.

## Hvad skal sagsbehandleren gøre?

| Trin | Hvad sker der? | Sagsbehandlerens opgave |
|---|---|---|
| **1. Opret linje** | SharePoint er kilden til sagens aktuelle oplysninger. | Udfyld CPR, Sagstype og dato, CVR, P-nummer, Institutionsnavn og samtykkefeltet. Sæt **Behandles af = Robot**, når sagen er klar. Sagsnr bruges ikke som særskilt input. |
| **2. Sagstjek** | Robotten henter linjen og kontrollerer, at den relevante Fasit-sag fortsat er aktiv. | Ret eventuelle fejl, som står i **Robot kommentar**. |
| **3. Samtykke** | Ved **Nej** sendes borgerbrev til signering. Ved **Digitalt** bruges den signerede PDF. Ved **Mundtligt/skriftligt** konverteres det vedhæftede billede til PDF, og et eventuelt åbent signeringsflow afsluttes. | Ved mundtligt/skriftligt samtykke: vælg den rigtige samtykkeværdi og **vedhæft ét billede** som dokumentation på SharePoint-linjen. |
| **4. Journalisering af samtykke** | Robotten bruger samtykke-PDF'en fra SharePoint og journaliserer den i Fasit med dubletbeskyttelse. | Ingen særskilt handling, medmindre Robot kommentar beder om det. |
| **5. Myndighedsbrev** | Robotten genererer og gemmer myndighedsbrevet på SharePoint og bestiller Digital Post med samtykket som bilag. | Kontrollér modtageroplysningerne (CVR, P-nummer og Institutionsnavn). |
| **6. Afvent svar** | Robotten afventer myndigheden/virksomheden og kan sende én rykker. | Hvis der ikke kommer svar efter rykker, følger sagsbehandleren op. |
| **7. Modtagne sagsakter** | Robotten finder modtagne `.pdf` og `.msg`, udtrækker PDF-bilag fra mails og journaliserer nye filer på ét Fasit-notat: **Sagsakt modtaget fra [Institutionsnavn]**. States og kvitteringer forhindrer genjournalisering. | Vedhæft filerne direkte på **samme SharePoint-linje** (intet navnekrav). Sæt **Modtaget sagsakter? = Ja**. Der bruges **ingen mailrobot**. |
| **8. Kontrol** | Robotten afventer sagsbehandlerens godkendelse efter journalisering. | Kontrollér sagsakterne i Fasit. Sæt **Slet linjen? = Ja** først, når alt er korrekt. |
| **9. Afslutning** | Robotten kontrollerer, om dette er sidste SharePoint-linje for sagen, opretter i givet fald én afsluttende Fasit-opgave og sletter den godkendte linje. | Ingen handling efter godkendelse, medmindre Robot kommentar viser en fejl. |

## Vigtige regler

- **Ingen mailrobot:** Sagsbehandleren vedhæfter modtagne dokumenter direkte på SharePoint-listens linje.
- **Ingen dobbelthandlinger:** ATS-states og Fasit-kvitteringer bruges til at genoptage uden at journalisere eller sende igen.
- **Afventning er ikke afslutning:** Et ventende ATS-item udsættes; det skal ikke behandles som færdigt.
- **Sletning kræver godkendelse:** `Slet linjen? = Ja` styres af sagsbehandleren.
- **Detaljer i koden:** `behandel.py` styrer rækkefølge og states. Handlingsmodulerne udfører de enkelte trin. `configuration.py` indeholder filnavne og frister.

## Teknisk dokumentation

- [Procesdiagram i tekstformat](doc/simpelt_textdiagram.txt)
- [Procesbeskrivelse](doc/procesbeskrivelse.txt)
- [Procestrin og states](behandel.py)
- [Konfiguration](configuration.py)

---

## Særlig afslutning: Sagsakter skal ikke indhentes

> **Planlagt funktionalitet – endnu ikke implementeret i robotkoden.** Dette afsnit beskriver den aftalte arbejdsgang, som implementeres efterfølgende. Den normale proces er uændret indtil da.

### Sagsbehandleren vælger

- **Modtaget sagsakter? = Skal ikke indhentes**
- **Slet linjen? = Ja**

### Robotten skal derefter gøre følgende

| Trin | Handling |
|---|---|
| **1. Signeringsportal** | Hvis flowet afventer underskrift, annulleres det. Hvis det allerede er underskrevet, bevares det. |
| **2. Digitalt samtykke** | Hvis borgeren har underskrevet, hentes PDF'en og gemmes på SharePoint, hvis det ikke allerede er gjort. |
| **3. Samtykke i Fasit** | Hvis der findes et gyldigt samtykkedokument, journaliseres det, medmindre det allerede er journaliseret. |
| **4. Myndighedsbrev** | Springes over. Der dannes eller sendes ikke et nyt myndighedsbrev. |
| **5. Rykkerbrev** | Springes over. Der dannes eller sendes ikke en ny rykker. |
| **6. Sagsakter** | Hvis der allerede findes modtagne sagsakter, journaliseres de med den eksisterende dubletbeskyttelse. |
| **7. Fasit-opgave** | Springes over. Der oprettes ingen afsluttende Fasit-opgave. |
| **8. SharePoint** | Linjen slettes først, når eventuel annullering og alle relevante journaliseringer er gennemført. |
| **9. ATS** | Itemet afsluttes som `Completed`, når sletningen er bekræftet. |

**Vigtigt:** Hvis en nødvendig handling fejler, må robotten ikke slette SharePoint-linjen eller afslutte ATS-itemet. Eksisterende states og journaliseringskvitteringer skal fortsat forhindre dubletter ved genkørsel. En allerede underskrevet signeringsopgave er ikke i sig selv en fejl, selv om sagsakter ikke længere skal indhentes.
