"""Multilingual field-label lexicon for European application forms.

Measured before this module existed: ``classify_intent`` recognised 100% of a
179-question corpus in English and 21% overall. Czech, Danish, Norwegian and
Finnish scored zero. 140 of the 141 misses were plain UNKNOWN - coverage gaps,
not mistakes - which is why this table is consulted only *after* the existing
rules have returned UNKNOWN. Every carefully ordered English rule, and every
precedence between them, is left exactly as it was.

Terms are written in ``normalize_text`` form: lower case, accents folded, so
"Příjmení" is spelled ``prijmeni`` and "Ország" is ``orszag``. Greek and
Cyrillic keep their own script.

Matching is on word boundaries, never bare substrings. That distinction is
load-bearing: Italian *cognome* (surname) contains *nome* (first name), and a
substring match would file every Italian surname box as a first-name field.

Order matters. The table is a tuple, not a dict, and the first intent whose
terms match wins - so the specific ("nachname") is always listed before the
generic ("name").
"""

from __future__ import annotations

import re

from ..utils import normalize_text
from .semantic_base import normalize_text as _semantic_normalize

#: (intent, terms). First match wins, so more specific intents come first.
INTENT_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # -- surname before forename: most languages build one from the other ---
    ("PROFILE_FULL_NAME", (
        "vollstandiger name", "nom complet", "nombre completo",
        "nome completo", "volledige naam", "imie i nazwisko", "cele jmeno",
        "teljes nev", "nume complet", "fullstandigt namn", "fullt navn",
        "koko nimi", "ad soyad", "tam ad", "πληρες ονομα", "полное имя"
    )),
    ("PROFILE_LAST_NAME", (
        "nachname", "familienname", "nom de famille", "apellido",
        "apellidos", "cognome", "sobrenome", "apelido", "achternaam",
        "nazwisko", "prijmeni", "priezvisko", "vezeteknev", "csaladi nev",
        "nume de familie", "efternamn", "efternavn", "etternavn", "sukunimi",
        "perekonnanimi", "uzvards", "pavarde", "soyad", "soyadi", "prezime",
        "priimek", "prezimenu", "επωνυμο", "фамилия", "презиме", "прiзвище"
    )),
    ("PROFILE_FIRST_NAME", (
        "nombre", "nome", "ad", "adi", "imie", "keresztnev", "vorname",
        "prenom", "nombre de pila", "nome proprio", "nome próprio",
        "voornaam", "krestni jmeno", "jmeno", "meno", "utonev", "prenume",
        "fornamn", "fornavn", "etunimi", "eesnimi", "vards", "vardas", "ime",
        "ονομα", "имя", "име", "iм'я"
    )),
    # -- contact ------------------------------------------------------------
    ("PROFILE_EMAIL", (
        "e-mail", "email", "epost", "e-post", "posta elettronica",
        "correo electronico", "correo", "endereco de e-mail", "adres e-mail",
        "e-mailova adresa", "e-mail cim", "sahkoposti", "sahkopostiosoite",
        "e-posti", "e-pasts", "el pastas", "e-posta", "eposta",
        "διευθυνση email", "имейл", "електронна поща"
    )),
    ("PROFILE_PHONE", (
        "telefonnummer", "numero de telephone", "telephone", "telefono",
        "numero di telefono", "numero de telefone", "telefoonnummer",
        "numer telefonu", "telefonni cislo", "telefonszam",
        "numar de telefon", "puhelinnumero", "telefoninumber", "talrunis",
        "telefono numeris", "telefon numarasi", "telefon", "mobiltelefon",
        "mobilnummer", "τηλεφωνο", "телефон"
    )),
    ("PROFILE_POSTAL_CODE", (
        "postleitzahl", "code postal", "codigo postal", "codice postale",
        "postcode", "kod pocztowy", "psc", "iranyitoszam", "cod postal",
        "postnummer", "postinumero", "sihtnumber", "pasta indekss",
        "posta kodu", "ταχυδρομικος κωδικας", "пощенски код"
    )),
    ("PROFILE_CITY", (
        "stadt", "wohnort", "ville", "ciudad", "localidad", "citta",
        "cidade", "woonplaats", "plaats", "miasto", "mesto", "varos", "oras",
        "localitate", "stad", "kaupunki", "linn", "pilseta", "miestas",
        "sehir", "ilce", "πολη", "град"
    )),
    # The field of study in every form language; Italian "Indirizzo di studi"
    # read as a street address ("indirizzo") and blocked Impresoft.
    ("EDUCATION_DISCIPLINE", (
        "indirizzo di studi", "indirizzo di studio", "corso di laurea", "facolta",
        "area de estudio", "campo de estudio", "carrera universitaria", "especialidad",
        "area de formacao", "area de estudo", "curso superior", "domaine d etudes",
        "domaine d etude", "filiere", "studierichting", "kierunek studiow", "obor studia",
        "szak", "bolum", "universite bolumu"
    )),
    ("PROFILE_STREET_ADDRESS", (
        "strasse", "anschrift", "adresse", "direccion", "indirizzo",
        "morada", "endereco", "adres", "ulica", "cim", "adresa",
        "gatuadress", "katuosoite", "aadress", "iela", "gatve", "διευθυνση",
        "адрес"
    )),
    ("RESIDENCE_COUNTRY", (
        "land", "pays", "pais", "paese", "kraj", "zeme", "krajina", "orszag",
        "tara", "maa", "riik", "valsts", "salis", "ulke", "χωρα", "страна",
        "държава"
    )),
    ("PROFILE_LINKEDIN_URL", (
        "linkedin", "profil linkedin", "perfil de linkedin"
    )),
    # -- legal / eligibility -------------------------------------------------
    ("VISA_SPONSORSHIP", (
        "sponsorizzazione del visto", "sponsorizzazione", "visum",
        "visa sponsoring", "visum-sponsoring", "parrainage de visa",
        "patrocinio de visado", "patrocinio del visto",
        "patrocinio de visto", "visumsponsoring", "sponsorowanie wizy",
        "vizum", "sponsorizare viza", "viseringssponsring", "viisumi",
        "vize sponsorlugu", "vize destegi"
    )),
    ("WORK_AUTHORIZATION", (
        "arbeitserlaubnis", "arbeitsgenehmigung", "autorise a travailler",
        "permis de travail", "permiso de trabajo",
        "autorizacion para trabajar", "autorizzato a lavorare",
        "permesso di lavoro", "autorizacao de trabalho", "werkvergunning",
        "pozwolenie na prace", "pracovni povoleni",
        "munkavallalasi engedely", "permis de munca", "arbetstillstand",
        "arbejdstilladelse", "tyolupa", "toluba", "calisma izni",
        "αδεια εργασιας", "разрешение на работу"
    )),
    ("PASSPORT", (
        "reisepass", "passeport", "pasaporte", "passaporto", "passaporte",
        "paspoort", "paszport", "cestovni pas", "utlevel", "pasaport",
        "pass", "passi", "διαβατηριο", "паспорт"
    )),
    ("DRIVER_LICENSE", (
        "jogositvany", "vezetoi engedely", "fuhrerschein",
        "permis de conduire", "carnet de conducir", "permiso de conducir",
        "patente di guida", "carta de conducao", "carteira de motorista",
        "rijbewijs", "prawo jazdy", "ridicsky prukaz", "vodicsky preukaz",
        "permis de conducere", "korkort", "korekort", "forerkort",
        "ajokortti", "juhiluba", "vaditaja aplieciba",
        "vairuotojo pazymejimas", "ehliyet", "surucu belgesi",
        "διπλωμα οδηγησης", "водительские права"
    )),
    # -- money & timing -------------------------------------------------------
    ("SALARY_EXPECTATION", (
        "gross income", "expected income", "income expectation",
        # Altia (Spain, English form): "What are your economic expectations in EUR?"
        "economic expectation", "economic expectations", "financial expectations",
        "expectativas economicas", "pretensiones economicas", "aspettative economiche",
        "desired income", "gross salary",
        "palkkatoive", "fizetesi igeny", "asteptari salariale",
        "asteptarile salariale", "μισθολογικες", "brutto jahresgehalt",
        "gehaltsvorstellung", "gehaltswunsch", "pretentions salariales",
        "salaire souhaite", "expectativa salarial", "expectativas salariales", "pretension salarial",
        "aspettativa retributiva", "retribuzione desiderata",
        "salarisindicatie", "salariswens", "oczekiwania finansowe",
        "wynagrodzenie", "platove ocekavani", "mzdove ocakavanie",
        "loneansprak", "lonekrav", "lonforventninger", "lonnsforventninger",
        "palgasoov", "algas velmes", "maas beklentisi", "maas beklentiniz", "ucret beklentisi", "ucret beklentiniz", "ucret talebi", "ucret talebiniz", "maas talebi", "maas talebiniz", "maas beklentin", "ucret beklentin", "beklenen ucret", "beklenen maas",
        "μισθολογικες προσδοκιες", "заплата"
    )),
    ("NOTICE_PERIOD", (
        "felmondasi", "ihbar sure", "kundigungsfrist", "preavis",
        "periodo de preaviso", "preaviso", "periodo di preavviso",
        "aviso previo", "opzegtermijn", "okres wypowiedzenia",
        "vypovedni lhuta", "perioada de preaviz", "uppsagningstid",
        "opsigelsesvarsel", "oppsigelsestid", "irtisanomisaika",
        "etteteatamistahtaeg", "ihbar suresi", "χρονος προειδοποιησης"
    )),
    ("START_AVAILABILITY", (
        "fruhestens", "wann konnen sie", "wann konntest du", "wann kannst du", "wann konnten sie", "verfugbar ab", "eintrittsdatum", "starttermin", "ab wann",
        # CANCOM (rexx) "Frühester Eintritt (TT.MM.JJJJ)": over 24 characters
        # with the date mask, only the lexicon reads it; a model wrote 01.08.2026.
        "fruhester eintritt", "fruhestmoglicher eintritt", "eintrittstermin", "eintritt ab", "ne zaman baslayabilir", "ise baslama tarihi", "baslama tarihi", "ise baslayabilecegin", "ne zaman ise",
        "fruhestens anfangen", "date de disponibilite", "disponibilite",
        "fecha de incorporacion", "disponibilidad", "data di inizio",
        "disponibilita", "data de inicio", "beschikbaar vanaf", "startdatum",
        "dostepnosc", "termin rozpoczecia", "datum nastupu",
        "kezdes idopontja", "data disponibilitate", "tilltradesdag",
        "startdato", "aloituspaiva", "ise baslama tarihi"
    )),
    ("EXPERIENCE_YEARS", (
        "wie viele jahre", "jahre erfahrung", "combien d annees",
        "annees d experience", "cuantos anos", "anos de experiencia",
        "quanti anni", "anni di esperienza", "quantos anos", "hoeveel jaar",
        "jaar ervaring", "ile lat", "lat doswiadczenia", "kolik let",
        "zkusenosti", "hany ev", "ev tapasztalat", "cati ani",
        "ani de experienta", "hur manga ar", "ars erfarenhet",
        "hvor mange ar", "ars erfaring", "kuinka monta vuotta",
        "vuotta kokemusta", "kac yil", "yil deneyim", "yillik deneyim",
        "χρονια εμπειριας"
    )),
    # -- mobility -------------------------------------------------------------
    ("WILLING_TO_RELOCATE", (
        "umzugsbereit", "umzug", "demenager", "mudarte", "mudanza",
        "trasferirti", "trasferimento", "mudar-se", "verhuizen",
        "przeprowadzka", "prestehovat", "koltozes", "relocare", "flytta",
        "flytte", "muuttaa", "kolimeye", "tasinmaya"
    )),
    ("WILLING_TO_TRAVEL", (
        "reisebereitschaft", "reisebereit", "disponible a voyager",
        "deplacements", "disponibilidad para viajar", "viajar",
        "disponibile a viaggiare", "viaggiare", "viajar frequentemente",
        "bereid te reizen", "reizen", "gotowosc do podrozy", "cestovani",
        "utazasi hajlandosag", "disponibilitate de calatorie",
        "resa i tjansten", "reise", "matkustaa", "seyahat"
    )),
    # "Preferowana forma zatrudnienia" (Cartrack/traffit): the contract type
    # the applicant wants. Unclassified, a model answered it once and refused
    # it the next time, and the required box stopped the application.
    ("CONTRACT_TYPE_PREFERENCE", (
        "forma zatrudnienia", "rodzaj umowy", "forma wspolpracy", "type of contract",
        "contract type", "employment type", "type of employment", "preferred contract",
        "vertragsart", "art der anstellung", "beschaftigungsart", "anstellungsart",
        "type de contrat", "tipo de contrato", "tipo di contratto", "soort contract",
        "typ smlouvy", "druh pracovniho pomeru", "szerzodes tipusa", "tipul contractului",
        "sozlesme turu", "calisma sekli"
    )),
    ("WEEKEND_WORK", (
        "wochenendarbeit", "am wochenende", "travail le week-end",
        "fin de semana", "nel fine settimana", "fim de semana",
        "in het weekend", "weekendwerk", "w weekendy", "o vikendech",
        "hetvegen", "in weekend", "helgarbete", "weekendarbejde",
        "viikonloppuisin", "hafta sonu"
    )),
    # -- long-form ------------------------------------------------------------
    ("LANGUAGE_FLUENCY", (
        "sprachkenntnisse", "niveau de langue", "nivel de idioma",
        "conoscenza della lingua", "nivel de idiomas", "taalvaardigheid",
        "znajomosc jezyka", "jazykove znalosti", "nyelvtudas",
        "cunostinte lingvistice", "sprakkunskaper", "sprogkundskaber",
        "kielitaito", "dil seviyesi", "dil bilgisi"
    )),
    ("HIGHEST_EDUCATION", (
        "hochster abschluss", "hochste ausbildung", "niveau d etudes",
        "diplome le plus eleve", "nivel de estudios", "titulo mas alto",
        "titolo di studio", "habilitacoes", "hoogste opleiding",
        "wyksztalcenie", "nejvyssi vzdelani", "legmagasabb vegzettseg",
        "nivel de studii", "hogsta utbildning", "hojeste uddannelse",
        "korkein koulutus", "en yuksek egitim", "egitim durumu"
    )),
)

_COMPILED: tuple[tuple[str, re.Pattern[str]], ...] | None = None


def _compiled() -> tuple[tuple[str, re.Pattern[str]], ...]:
    global _COMPILED
    if _COMPILED is None:
        built = []
        for intent, terms in INTENT_TERMS:
            # Word boundaries only. A bare substring would read Italian
            # "cognome" as "nome" and mis-file every surname box.
            # Germanic languages glue nouns together ("E-mailadres") and
            # Finnish, Hungarian and Turkish add case endings
            # ("palkkatoiveesi", "jogositvanya", "sureniz"). Both are additions
            # to the END of the word, so a term may match as a prefix.
            #
            # Only from six characters up, though. A short prefix is a trap:
            # "pass" would swallow "password", and "land" would turn a landline
            # box into a country question. Short terms stay exact.
            parts = []
            for raw_term in terms:
                # Normalise the TERM too, not just the label. Greek folds a
                # final sigma to a plain one, so a term typed with the final
                # form could never match a normalised label - that alone hid
                # every Greek salary question.
                term = normalize_text(raw_term)
                if not term:
                    continue
                head = r"(?<!\w)" + re.escape(term)
                parts.append(head + (r"\w*" if len(term) >= 6 else r"(?!\w)"))
            pattern = "|".join(parts)
            built.append((intent, re.compile(pattern)))
        _COMPILED = tuple(built)
    return _COMPILED


#: A legal-status sentence names a country ("in this country", "dans ce
#: pays") almost by definition, and the country entries above are reached
#: first. Reading one as a country question is how "Etes-vous legalement
#: autorise a travailler dans ce pays ?" became RESIDENCE_COUNTRY on a live
#: French form and was answered Oui.
_LEGAL_INTENTS: frozenset[str] = frozenset({
    "VISA_SPONSORSHIP", "WORK_AUTHORIZATION",
})


def lookup(label: str, context: str = "") -> str:
    """Intent for a non-English label, or "" when nothing matches.

    The label alone decides. Context is accepted for symmetry with the English
    classifier but deliberately unused: an adjacent heading in another language
    is far more likely to capture the wrong field than to rescue it.
    """
    own = normalize_text(label)
    if not own:
        return ""
    matched = ""
    for intent, pattern in _compiled():
        if not pattern.search(own):
            continue
        if intent in _LEGAL_INTENTS:
            return intent
        if not matched:
            matched = intent
    return matched


#: GERMAN READS LIKE A NATIVE LANGUAGE, NOT A WORD LIST.
#:
#: Measured against the English phrasing of the same 85 questions (Personio,
#: softgarden, d.vinci, Umantis, SuccessFactors DE labels): 38 German labels
#: did not reach the intent their English twin reaches -- "PLZ", "Ort",
#: "Bundesland", "Staatsangehörigkeit", "Deutschkenntnisse", "Bewerberpool",
#: "Wurden Sie durch einen Mitarbeiter ... geworben?". German glues its nouns
#: ("Jahresbruttogehalt", "Deutschkenntnisse"), so the word-start rule of the
#: table above cannot see the head of the compound. These rules are regexes
#: over the normalised LABEL (umlauts folded, ß -> ss), ordered specific ->
#: generic: a sentence is read by what it asks ("umzuziehen") before any
#: profile noun inside it ("Land").
GERMAN_RULES: tuple[tuple[str, str], ...] = (
    ("EMPLOYEE_REFERRAL_DETAIL",
     r"\bnamen?\b.{0,60}\b(?:mitarbeiter\w*|empfehlungsgeber\w*|empfehlenden|werber\w*)"
     r"|\bempfehlungsgeber\w*|\bempfohlen von\b\W*$"),
    ("EMPLOYEE_REFERRAL",
     r"\b(?:durch|von|uber) (?:einen|einem|einer|eine|unsere\w*) (?:\w+ ){0,2}"
     r"(?:mitarbeite\w*|beschaftigt\w*|kolleg\w*)\b.{0,50}\b(?:geworben|empfohlen|vermittelt)"
     r"|mitarbeiterempfehlung|\bmitarbeiter werben|empfehlungsprogramm"),
    ("CURRENT_TARGET_EMPLOYEE",
     r"\b(?:ich bin|sind sie) (?:bereits|derzeit|aktuell|zurzeit|momentan) (?:bei|fur|in)\b"
     r".{0,60}\b(?:tatig|beschaftigt|angestellt)\b"
     r"|\binterne[rn]? (?:bewerber\w*|kandidat\w*)"),
    ("FORMER_EMPLOYEE",
     r"\b(?:waren|haben|sind) sie (?:\w+ ){0,3}(?:schon einmal|schon mal|bereits|fruher|zuvor|jemals)"
     r" (?:\w+ ){0,5}(?:tatig|beschaftigt|gearbeitet|angestellt)\b"
     r"|\b(?:ehemalige|fruhere)[rn]? (?:mitarbeiter\w*|beschaftigt\w*)"),
    ("NON_COMPETE", r"wettbewerbsverbot|konkurrenzklausel|konkurrenzverbot"),
    ("FUTURE_OPPORTUNITIES_CONSENT",
     r"bewerberpool|talentpool|kandidatenpool|bewerberdatenbank"
     r"|\bzukunftige\w* (?:stellen\w*|vakanzen|positionen|jobangebote|ausschreibungen|jobs)"
     r"|\b(?:weitere|andere) (?:passende )?(?:stellen\w*|positionen|vakanzen)\b.{0,60}"
     r"\b(?:speicher\w*|berucksichtig\w*|kontaktier\w*)"),
    ("CANDIDATE_VISIBILITY",
     r"datenfreigabe|datenweitergabe|\bweitergabe (?:meiner|ihrer|der) (?:\w+ )?daten"
     r"|konzerngesellschaft|konzernunternehmen"),
    ("MARKETING_CONSENT",
     r"\bjob ?abo\w*|\bstellen ?alerts?\b|jobletter|\bwerbe ?mails?\b"
     r"|\b(?:uber|zu) (?:neue|passende|weitere)n? (?:stellen|jobs|stellenangebote)\w*.{0,25}"
     r"(?:informiert|benachrichtigt)|\bbenachrichtigung\w* uber (?:neue|passende)"),
    ("APPLICATION_PRIVACY_CONSENT",
     r"datenschutz|\bdsgvo\b|datenverarbeitung|\beinwilligung\w*\b.{0,40}\bdaten\b"
     r"|\bspeicherung (?:meiner|ihrer|der) (?:\w+ )?(?:bewerbung\w*|daten)"),
    ("PHONE_COUNTRY_CODE", r"^(?:telefon)?(?:lander)?vorwahl$|landervorwahl"),
    ("REFERRAL_SOURCE",
     # Du-form too: softgarden asked "Wie hast du diesen Job gefunden?*", it
     # stayed UNKNOWN and the required select blocked the final Submit.
     # Flexjet (ClearCompany): "Please select where you heard about this opportunity below:"
     r"\b(?:where|how) (?:did )?you (?:first )?(?:hear|heard|learn|learned|learnt|came across) (?:about |of |out about )?(?:this|the|our|us)\b|"
     r"\b(?:where|how) (?:did )?you (?:found|find) (?:this|the|our) (?:job|position|opportunity|vacancy|posting|advert|offer)\b|"
     r"\bwie (?:sind|haben|wurden|hast|bist|habt|seid) (?:sie|du|ihr) (?:\w+ ){0,5}"
     r"(?:aufmerksam|erfahren|gefunden|gestossen)"
     r"|\bwo (?:sind|haben|hast|bist|habt|seid) (?:sie|du|ihr) (?:\w+ ){0,5}"
     r"(?:aufmerksam|erfahren|gefunden|gesehen|entdeckt)"
     r"|bewerbungsquelle|\bquelle (?:der|ihrer) bewerbung|stellenquelle|aufmerksam geworden"
     r"|\bauf welche\w* (?:\w+ ){0,3}(?:aufmerksam|gestossen)"
     # Dutch: "Waar heb je deze vacature gevonden?" (Smals) was 34 chars of
     # UNKNOWN and went to a model twice; "Hoe heb je over ons gehoord?".
     r"|\b(?:waar|hoe|via welke?) (?:\w+ ){0,4}(?:gevonden|gehoord|gezien|terechtgekomen|ontdekt)\b"),
    ("SENSITIVE_MANUAL",
     r"schwerbehinder|\bbehinderung|\bgleichgestellt|\bgrad der behinderung|\bgdb\b"),
    ("VOLUNTARY_DEMOGRAPHICS", r"^(?:ihr )?geschlecht$"),
    ("NOTIFICATION_LANGUAGE",
     r"(?:kommunikations|korrespondenz|kontakt)sprache|\bbevorzugte sprache"
     r"|\bsprache (?:fur|der) (?:die )?(?:kommunikation|korrespondenz)"
     r"|\bin welcher sprache\b"),
    ("LANGUAGE_FLUENCY",
     r"\b(?:sprichst du|sprechen sie|beherrschst du|beherrschen sie)\b(?: \w+){0,3}"
     r" (?:deutsch|englisch|franzosisch|spanisch|italienisch|turkisch|polnisch|niederlandisch)\b"),
    ("LANGUAGE_PROFICIENCY",
     r"(?:deutsch|englisch|franzosisch|spanisch|italienisch|turkisch|polnisch|niederlandisch"
     r"|fremdsprachen|sprach)kenntnis|(?:deutsch|englisch|sprach)niveau"
     r"|\bwie gut (?:sind|ist|sprechen) (?:ihre?|sie|dein) ?(?:\w*kenntnis\w*|deutsch|englisch)"
     r"|\b(?:kenntnisse|niveau) (?:in|der) (?:deutsch|englisch|\w+ sprache)"),
    ("PASSPORT", r"reisepass"),
    ("ACADEMIC_DEGREE_TITLE",
     r"^(?:akademischer )?(?:titel|grad)(?: (?:z b|dr|prof|med|ing|dipl|mag))*$"
     r"|\bakademische[rn]? (?:titel|grad)"),
    ("HIGHEST_EDUCATION",
     r"\bhochste[rsn]? (?:\w*abschluss|\w*ausbildung|\w*qualifikation|bildung)"
     r"|bildungsabschluss|schulabschluss|bildungsgrad|bildungsniveau|ausbildungsgrad"),
    ("EDUCATION_DISCIPLINE",
     r"studienrichtung|studiengang|studienfach|fachrichtung|studienschwerpunkt|\bhauptfach"),
    ("EDUCATION_SCHOOL", r"\b(?:fach)?hochschule\b|\buniversitat\b|\bbildungseinrichtung\b"),
    ("EXPERIENCE_YEARS",
     r"\bberufserfahrung\b.{0,20}\bjahre|\bjahre\w* (?:\w+ ){0,2}(?:berufs|arbeits)?erfahrung"
     r"|\bwie viele jahre|\bwie lange (?:\w+ ){0,4}erfahrung|\berfahrung in jahren"
     r"|\bwie viel\w* (?:\w+ ){0,3}erfahrung"),
    ("CURRENT_COMPANY",
     r"\b(?:aktuelle|derzeitige|jetzige|letzte)[rsn]? (?:arbeitgeber\w*|firma|unternehmen)\b"),
    ("CURRENT_JOB_TITLE",
     r"\b(?:aktuelle|derzeitige|jetzige|letzte)[rsn]? (?:position|stelle|tatigkeit|funktion|jobtitel)\b"
     r"|berufsbezeichnung"),
    ("SALARY_CURRENCY", r"^wahrung$|\bwahrung (?:des|der|ihres|ihrer) (?:\w+ )?gehalt"),
    ("SALARY_EXPECTATION",
     r"gehalt|vergutung|jahresbrutto|bruttojahres|lohnvorstellung|einkommensvorstellung"),
    ("NOTICE_PERIOD", r"kundigung|\bwechselfrist"),
    ("WEEKLY_AVAILABILITY_HOURS",
     r"\bstunden\w* (?:pro|je|in der|die) woche|wochenstunden|wochenarbeitszeit"
     r"|\bwochentliche\w* (?:arbeits)?(?:zeit|stunden)"),
    ("START_AVAILABILITY",
     r"ei?ntrittstermin|ei?ntrittsdatum|einsatztermin|einsatzbeginn|arbeitsbeginn|starttermin|\bab wann\b|\bverfugbar ab"
     r"|fruhestmoglich|^verfugbarkeit$|\bwann (?:konnen|konnten|wurden) sie (?:\w+ ){0,4}"
     r"(?:beginnen|anfangen|starten|eintreten)"),
    ("WEEKEND_WORK",
     r"wochenend|\bsamstag|\bsonntag|schichtdienst|schichtarbeit|schichtbereit|nachtschicht"
     r"|wechselschicht|rufbereitschaft"),
    ("WILLING_TO_RELOCATE", r"\bumzug|umzuziehen|\bumziehen|umsiedl|wohnortwechsel"),
    ("WILLING_TO_TRAVEL", r"\breise|dienstreise|geschaftsreise"),
    ("WORK_MODE",
     r"\bhome ?office|\bmobile\w* arbeit|arbeitsmodell|\bprasenz"),
    ("PREFERRED_LOCATION",
     r"\b(?:bevorzugte|gewunschte)[rn]? (?:standort|arbeitsort|einsatzort|region)"
     r"|wunscharbeitsort|wunschstandort|standortwunsch|standortprafer"),
    ("RESIDENCE_COUNTRY", r"wohnsitzland|\bland des wohnsitzes|\bwohnland|aufenthaltsland"),
    ("NATIONALITY",
     r"^(?:ihre )?(?:staatsangehorigkeit|staatsburgerschaft|nationalitat)(?:en)?$"),
    ("DATE_OF_BIRTH", r"geburtsdatum|geburtstag"),
    # "Nachricht an uns" / "Anschreiben" is where the cover letter goes: the
    # model writes that one, never the fixed closing statement.
    ("ADDITIONAL_INFORMATION",
     r"^(?!.*(?:anschreiben|motivation|nachricht|mitteilung))(?:.*\b(?:erganzende|weitere|sonstige)n?"
     r" (?:informationen|angaben|anmerkungen|hinweise)|.*\banmerkung|.*\bbemerkung|.*\bkommentar)"),
)

_GERMAN_COMPILED = tuple((intent, re.compile(pattern)) for intent, pattern in GERMAN_RULES)

#: Intents that answer a typed-in fact or sentence: never a tick box.
_TEXT_ONLY_INTENTS = frozenset({
    "ADDITIONAL_INFORMATION", "EMPLOYEE_REFERRAL_DETAIL", "DATE_OF_BIRTH",
    "SALARY_EXPECTATION", "WEEKLY_AVAILABILITY_HOURS", "EXPERIENCE_YEARS",
    "CURRENT_COMPANY", "CURRENT_JOB_TITLE",
})


def german_lookup(label: str, kind: str = "") -> str:
    """Intent for a German label, or "" when no German rule reads it."""
    own = _semantic_normalize(label)
    if not own:
        return ""
    tick = str(kind or "").casefold() in {"checkbox", "radio", "checkbox_group"}
    for intent, pattern in _GERMAN_COMPILED:
        if not pattern.search(own):
            continue
        # "Hast du mindestens 3 Jahre Berufserfahrung ...?" names its own
        # threshold: a tick list answers it ("Ja, genau 3 Jahre.").
        if tick and intent in _TEXT_ONLY_INTENTS and not (
            intent == "EXPERIENCE_YEARS" and re.search(r"\d", own)
        ):
            continue
        return intent
    return ""


_GERMAN_FUNCTION_WORDS = frozenset({
    "sie", "ihre", "ihr", "ihren", "ihrem", "ihrer", "und", "der", "die", "das",
    "bitte", "falls", "sind", "haben", "wie", "welche", "welcher", "nicht",
    "mit", "fur", "uber", "bei", "zu", "ein", "eine", "einen", "ich", "wir",
    "uns", "oder", "wann", "wurden", "konnen", "mochten", "angeben",
})


def looks_german(text: str) -> bool:
    """Is this question written in German? Words decide, not the job's country."""
    raw = str(text or "")
    own = _semantic_normalize(raw)
    if not own:
        return False
    if german_lookup(raw):
        return True
    hits = sum(1 for word in own.split() if word in _GERMAN_FUNCTION_WORDS)
    return hits >= 2 or (hits >= 1 and any(ch in raw for ch in "äöüÄÖÜß"))


#: The engine's own fixed phrases, as a German form expects to read them.
#: Only canned policy text: a model answer is already written in the
#: question's language (form_contract), and a record value (a name, a school)
#: is never translated.
_GERMAN_CANNED: dict[str, str] = {
    "yes": "Ja",
    "no": "Nein",
    "immediately": "Ab sofort",
    "immediately available": "Ab sofort verfügbar",
    "n a": "Entfällt",
    "english": "Englisch",
    "german": "Deutsch",
}


def germanize_canned(value: str) -> str:
    """The German wording of one of the engine's fixed phrases, else the value."""
    return _GERMAN_CANNED.get(_semantic_normalize(value), value)
