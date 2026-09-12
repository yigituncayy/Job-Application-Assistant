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
        "palkkatoive", "fizetesi igeny", "asteptari salariale",
        "asteptarile salariale", "μισθολογικες", "brutto jahresgehalt",
        "gehaltsvorstellung", "gehaltswunsch", "pretentions salariales",
        "salaire souhaite", "expectativa salarial", "pretension salarial",
        "aspettativa retributiva", "retribuzione desiderata",
        "salarisindicatie", "salariswens", "oczekiwania finansowe",
        "wynagrodzenie", "platove ocekavani", "mzdove ocakavanie",
        "loneansprak", "lonekrav", "lonforventninger", "lonnsforventninger",
        "palgasoov", "algas velmes", "maas beklentisi", "maas beklentiniz",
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
        "fruhestens", "wann konnen sie", "verfugbar ab",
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
