"""Recognize authoritative identity and contact fields."""
from __future__ import annotations

from ..utils import german_profile_name_kind

import re
from .intent_history import (
    refers_to_prior_employment,
)
from .option_matching import (
    _strip_required_decoration,
)
from .semantic_base import (
    normalize_text,
)


def _own_profile_intent(label: str, kind: str = "") -> str:
    """Classify authoritative identity/contact fields from their OWN label/type only.

    Surrounding section text is intentionally ignored.  This is the safety
    boundary that prevents a nearby question such as ``Visa Sponsorship`` from
    turning First Name / Email / Phone into a legal yes/no field.
    """
    k = str(kind or "").casefold()
    # A TICK BOX IS NEVER AN IDENTITY INPUT. "Job-Alerts per E-Mail erhalten"
    # and a source list's "LinkedIn" box were read as PROFILE_EMAIL /
    # PROFILE_LINKEDIN_URL and handed an address to type.
    if k in {"checkbox", "radio", "checkbox_group", "file"}:
        # An upload is never a contact fact: Scolia's file box named "LinkedIn
        # URL" was handed the profile URL as a path (https:\www.linkedin...).
        return ""
    # SOMEONE ELSE'S NAME. "Name, Vorname Mitarbeiterempfehlung" (rexx/ACP)
    # asks for the referring employee and received the applicant's own "Zoe".
    if re.search(r"(?i)empfehl|referr|referenc|recommend|geworben|aanbevel|parrain|segnalat|recomend|polecaj|tavsiye", str(label or "")):
        return ""
    german_name = german_profile_name_kind(label)
    if german_name:
        return "PROFILE_" + german_name.upper()
    own = _strip_required_decoration(normalize_text(label))
    # A PARAGRAPH IS NOT A CONTACT FIELD. Fielmann's consent dropdown is a
    # 600-character notice ending "by post or email", and "email" made it
    # PROFILE_EMAIL: the address was offered to three consent rows.
    if len(own) > 120 and k not in {"email", "tel", "url"}:
        return ""
    # An identity field the applicant can answer, or a detail only a returning
    # employee has? The second is not a profile fact at all.
    if refers_to_prior_employment(own):
        return ""
    # A PHONE EXTENSION IS NOT THE PHONE NUMBER (Sanofi's "Phone Extension"
    # took the whole number).
    if re.search(r"(^|\b)(extension|ext|durchwahl|dahili)(\b|$)", own):
        return ""
    # A CONSENT THAT MENTIONS E-MAIL IS STILL A CONSENT. Leidos (Workday): "Do
    # you consent to being contacted by email about this or other
    # opportunities?" -- a required Yes/No list -- became PROFILE_EMAIL, no
    # row was the address, and the job stopped twice.
    if k != "email" and re.search(
            r"\b(?:consent|agree|opt(?:\s|-)?in|subscribe|unsubscribe|permission|allow us|einwillig|zustimm)\w*\b", own):
        return ""
    # A YES/NO QUESTION IS NOT A CONTACT FIELD. Pattison (Workday): "Do you
    # have experience troubleshooting issues related to operating systems,
    # applications, networks, and email?" became PROFILE_EMAIL, no row was
    # the address, and the job stopped twice (2026-12-20).
    if k not in {"email", "tel", "url"} and re.match(
            r"(?:do|does|did|have|has|are|is|can|could|will|would|were|was|should)\s+(?:you|u)\b", own):
        return ""
    if k == "email" or re.search(r"(^|\b)(e ?mail|email address|emailadresse)(\b|$)", own):
        return "PROFILE_EMAIL"
    if k == "tel" or re.search(
        r"(^|\b)(phone|phone number|telephone|mobile|gsm|cellulare|"
        r"numero di cellulare|numero di telefono|telefon|telefonnummer|handy|handynummer|mobil|telemovel|telemóvel|telefone|celular|móvil|movil|"
        r"mobilnummer|mobiltelefon|mobilfunknummer|rufnummer)(\b|$)", own,
    ):
        return "PROFILE_PHONE"
    if "linkedin" in own and any(x in own for x in ("url", "profile", "link", "linkedin")):
        return "PROFILE_LINKEDIN_URL"
    if k == "url" and "linkedin" in own:
        return "PROFILE_LINKEDIN_URL"
    # A URL BOX TAKES A URL. Oracle's "Link 1" (type=url, "Enter Link 1 in the
    # format http://example.com") inherited a neighbouring opt-in's context,
    # read as FUTURE_OPPORTUNITIES_CONSENT and got "Yes".
    if k == "url":
        return "PROFILE_WEBSITE"
    # THE NAME BOXES ARE NOT ONLY ENGLISH. AFAS InSite (Neele-Vat) asks
    # "Roepnaam" and got UNKNOWN, so the applicant's own given name reached no
    # policy and was left to a rescue pass. The pairs below are the words a
    # form uses when it asks for one half of a name, not for a name in general
    # -- "Nome"/"Nombre" stay with the full-name rule underneath.
    # Turkish writes the pair with a word this list deliberately does not
    # carry on its own: "Ad" is too short to search for safely ("this ad").
    if own in {
        "ad soyad", "ad ve soyad", "adi soyadi", "adiniz soyadiniz",
        "isim soyisim", "isim ve soyisim", "ad soyadi",
    }:
        return "PROFILE_FULL_NAME"
    # A BOX THAT NAMES BOTH HALVES ASKS FOR THE WHOLE NAME. "Twoje imię i
    # nazwisko" and "Ad Soyad" carry a word for each half, so each half's
    # pattern matches and whichever ran first would have taken the field.
    # Only a label that names ONE half is that half.
    wants_first = bool(re.search(
        r"(^|\b)(first name|given name|firstname|givenname|forename|"
        r"voornaam|roepnaam|prenom|pr[eé]nom|primeiro nome|etunimi|"
        r"f[oö]rnamn|fornavn|imi[eę]|jm[eé]no)(\b|$)", own,
    ))
    wants_last = bool(re.search(
        r"(^|\b)(last name|surname|family name|lastname|familyname|"
        r"achternaam|familienaam|nom de famille|cognome|apellidos?|sobrenome|"
        r"sukunimi|efternamn|etternavn|nazwisko|p[rř][ií]jmen[ií]|"
        r"soyad[iı]?|soyad[iı]n[iı]z)(\b|$)", own,
    ))
    if wants_first and not wants_last:
        return "PROFILE_FIRST_NAME"
    if wants_last and not wants_first:
        return "PROFILE_LAST_NAME"
    if wants_first and wants_last:
        return "PROFILE_FULL_NAME"
    if re.search(r"(^|\b)(full name|applicant name|candidate name)(\b|$)", own) or own in {"name", "your name"}:
        return "PROFILE_FULL_NAME"
    # A SIGNATURE BOX IS SIGNED WITH THE NAME. SuccessFactors (Lincoln
    # Electric) "* Electronic Signature" sat under the sponsorship question,
    # borrowed it from context and was signed "Yes".
    if (
        str(kind or "").casefold() in {"", "text", "textarea"}
        and re.search(r"(^|\b)(electronic signature|e signature|digital signature|signature|sign here|"
                      r"type your (full )?name|imza|unterschrift|firma electronica|signature electronique)(\b|$)", own)
        and not re.search(r"\b(date|datum|tarih|fecha)\b", own)
    ):
        return "PROFILE_FULL_NAME"
    # ONE BOX THAT NAMES SEVERAL ADDRESS PARTS IS THE WHOLE ADDRESS.
    # "Candidate Address (street + number, postal code, city, country)"
    # (Teamtailor/Abacus) was read as the postal code and got "34000" alone.
    parts = sum(bool(re.search(rx, own)) for rx in (
        r"\b(street|strasse|address|adresse|direccion|indirizzo|adres)\b",
        r"\b(postal|postcode|zip|plz|postleitzahl|codice postale|codigo postal)\b",
        r"\b(city|stadt|ville|ciudad|citta|town)\b",
        r"\b(country|land|pays|pais|paese)\b",
    ))
    if parts >= 3:
        return "PROFILE_STREET_ADDRESS"
    # "Cap residenza" is the Italian postal code, and it is written exactly
    # that way -- no "postal", no "zip". Without it the box went to the whole
    # AI cascade for a fact the profile already holds.
    if re.search(
        r"(^|\b)(postal code|postcode|post code|zip code|zip|codice postale|"
        r"cap(?: (?:di )?(?:residenza|domicilio))?|plz|postleitzahl)(\b|$)", own,
    ):
        return "PROFILE_POSTAL_CODE"
    # NUMBERED ADDRESS LINES (CoreHR "Address 1..5"): line 1 is the street,
    # line 2 the city, the rest stay empty -- a model wrote "Kadikoy" into
    # four of them.
    # "Additional Address" (Workday GE Vernova, Kyndryl) is the address's
    # second line: a model wrote "I live in the same place as my work
    # address" and a relocation paragraph into it (2026-11-19/20).
    if re.fullmatch(r"(?:additional|supplementary|second|extra) address(?: line| details)?|address (?:supplement|addition)"
                    r"|adresszusatz|address(?: line)? (?:2|two) optional|(?:apartment|suite|apt|flat|unit)(?: (?:or )?(?:apartment|apt|suite|unit|flat|number|no|nr))*(?: optional)?", own.strip()):
        return "ADDRESS_EXTRA_LINE"
    numbered = re.fullmatch(r"address(?: line)? ?([1-9])", own.strip())
    if numbered:
        n = int(numbered.group(1))
        return "PROFILE_STREET_ADDRESS" if n == 1 else ("PROFILE_CITY" if n == 2 else "ADDRESS_EXTRA_LINE")
    # A yes/no question that names a place is not a place box: "Are you
    # legally authorized to work in the country/region of the job...?" was
    # PROFILE_STATE ("region") and its No was refused (Miniclip).
    if "?" in str(label or "") or re.match(r"(are|do|does|have|has|can|could|will|would|is|did|am)\b", own):
        return ""
    # A condition or an instruction is a question too: NETGEAR's "If you hold
    # an Irish Residence Permit, please state the Stamp type ..." was
    # PROFILE_STATE ("state") and got "Istanbul" (2026-10-28).
    if re.match(r"if\b", own) or re.search(r"\bstate (?:the|your|whether|if|any|which|how|why|what|level)\b", own):
        return ""
    # Portuguese forms ask the municipality ("Concelho"); a model answered it
    # with a district three provinces away ("Kadikoy, Saricam, Adana").
    if re.search(r"(^|\b)(city|town|concelho|municipality|municipio|município|localidade|comune|gemeinde)(\b|$)", own) \
            or own in {"ort", "wohnort", "stadt", "ortschaft"}:
        return "PROFILE_CITY"
    # "Country/region" ("Kraj/region", Allegro) names the country: as a state
    # its 100-country list got Australia (2026-11-06).
    if re.search(r"(^|\b)(country|countries|kraj|land|pais|pays|paese|ulke|maa|valsts|salis|orszag|krajina|zeme|tara|drzava)(\b|$)", own):
        if re.fullmatch(r"(country|kraj|land|pais|pays|paese|ulke|maa|valsts|salis|orszag|krajina|zeme|tara|drzava)\s*(?:/|or|and)?\s*(?:region|state|territory)?", own.strip()):
            return "RESIDENCE_COUNTRY"
        return ""
    # "State, Local & Non-U.S. Government Employment ..." is about a job held,
    # not a home state (Booz Allen, four stopped applications, 2026-12-24).
    if re.search(r"\b(?:government|employment|employee|law|laws)\b", own):
        return ""
    if re.search(r"(^|\b)(state|province|region)(\b|$)", own) or own in {"bundesland", "kanton"}:
        return "PROFILE_STATE"
    # "Home Street" (Doxis) took the city: a street box is the street.
    if own in {"address", "street", "strasse", "straße", "rua", "calle", "ulica", "home address"} or re.search(
        r"(^|\b)(street address|address line 1|street and number|home street|street name|street and house number|"
        r"indirizzo di domicilio|indirizzo di residenza|indirizzo completo)(\b|$)",
        own,
    ):
        return "PROFILE_STREET_ADDRESS"
    return ""
