"""Deterministic demographics answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from app import applicant as person

import re

from .option_matching import (
    _explicit_sensitive_answer,
    _fact,
    _leading_boolean_option,
    _match_any,
    _stated_spellings,
    ethnic_origin_option,
    neutral_demographic_option,
    no_option,
    yes_option,
)
from .semantic_base import (
    normalize_text,
)
from .policy_support import UNHANDLED


_SAYS_SERVED = re.compile(r"(?i)(?<!not )\b(?:i|have|and|has) (?:have )?served\b")


def _stated_answer_plan(intent, question, facts, applicant, options, *, reason):
    """The applicant's recorded answer placed on this control, or None."""
    explicit = _explicit_sensitive_answer(question, facts, applicant, options)
    if not explicit:
        return None
    stated, key = explicit
    # NOT PROTECTED IS NOT NEVER SERVED. Sanford lists "I am not a veteran. (I did not
    # serve in the military.)" beside "I am NOT a protected veteran. (I served in the
    # military but ...)"; the second was sent for one who never served (2026-12-28).
    if options and key == "veteran_status" and _stated_polarity(stated) is False:
        options = [o for o in options if not _SAYS_SERVED.search(str(o))] or options
    if not options:
        return {
            "status": "planned", "intent": intent,
            "action": "fill_text", "value": stated,
            "confidence": 0.98, "grounding_keys": [key],
            "short_reason": reason,
        }
    choice = _match_any(options, _stated_spellings(stated))
    if choice:
        choice = _narrowest_group_row(stated, options, facts, applicant) or choice
    if not choice:
        # Some forms reduce the whole section to Yes / No / decline. The
        # recorded answer opens with the word that answers it -- or, as
        # "I am not a protected veteran" does, denies it in a sentence.
        wanted = _stated_polarity(stated)
        if wanted is not None:
            choice = _leading_boolean_option(options, wanted=wanted)
        if not choice and wanted is not None:
            choice = _polar_sentence_option(options, wanted=wanted)
    if not choice:
        choice = ethnic_origin_option(stated, options)
    # A MEMBERSHIP QUESTION ANSWERED WITH ORIENTATION ROWS. BNP Canada asks
    # "Do you identify as a member of the LGBTQ2SIA+ community?" and lists
    # Not Specified / Straight / Heterosexual / Gay or Lesbian / ...; no Yes/No
    # row exists, and the job stopped as "sensitive" (2026-12-21). The
    # recorded orientation is the truthful row; only when the applicant is not a member.
    if key == "lgbtq" and not (choice and re.match(r"(?i)\s*(?:yes|no)\b", str(choice))) \
            and _stated_polarity(stated) is False:
        orientation = str(_fact(facts, applicant, "sexual_orientation") or "")
        row = _match_any(options, _stated_spellings(orientation)) if orientation else None
        if row:
            choice = row
            key = "sexual_orientation"
    if not choice:
        return None
    # A YES/NO TOPIC TAKES A YES/NO ROW. BCI's 2SLGBTQIA+ question read the
    # ethnicity checklist's rows ("07 - Latin American ... not checked") and
    # the recorded "No" landed on the row with "not" in it (2026-11-20).
    if key in {"lgbtq", "visible_minority", "indigenous", "transgender", "cisgender", "identifies_as_woman",
               "related_to_employee", "politically_exposed", "government_official", "criminal_record"} and not re.match(
            r"(?i)\s*(?:yes|no|non|oui|ja|nein|evet|hayir|prefer|decline|i\b|i'm|not\b|none|n/a)", str(choice)):
        return None
    # A DENIAL NEVER LANDS ON THE THING DENIED. "Not Hispanic or Latino" was
    # placed on "07 - Latin American / Hispanic" (BCI, 2026-11-20).
    said, row = normalize_text(stated), normalize_text(choice)
    if key != "sexual_orientation" and re.match(r"(?:not|no|non|none|i am not|i do not)\b", said) and not re.search(
            r"\b(?:not|no|non|none|never|decline|prefer|do not|don t)\b", row):
        return None
    return {
        "status": "planned", "intent": intent,
        "action": "select_option", "value": choice,
        "confidence": 0.99, "grounding_keys": [key],
        "short_reason": reason,
    }


def _narrowest_group_row(stated, options, facts, applicant):
    """A broad recorded group over a list of its national sub-groups.

    The record says "White"; the UK list offers "White - English, Welsh,
    Scottish, Northern Irish or British", "White - Irish", ... and "White -
    Any other White background". The first row was taken, a British identity
    for an applicant of another nationality. A row naming their own nationality wins, then the
    group's "any other" row.
    """
    said = normalize_text(stated)
    if not said:
        return None
    rows = [o for o in options if re.match(rf"{re.escape(said)}\b", normalize_text(o))]
    if len(rows) < 2:
        return None
    held = [person.country(str(_fact(facts, applicant, "nationality", "citizenship") or "")), *person.citizenships()]
    for row in rows:
        if any(item and item.mentioned_in(row) for item in held):
            return row
    return next((row for row in rows if re.search(r"\b(any other|other)\b", normalize_text(row))), None)


def _polar_sentence_option(options, *, wanted: bool):
    """"I am not a protected veteran" answers "I am not a veteran".

    The recorded sentence and the row are the same claim in different words;
    once the decline row is set aside, exactly one row denies and the rest
    affirm. More than one candidate on the wanted side is ambiguous: None.
    """
    neutral = neutral_demographic_option(options)
    rows = [
        o for o in options
        if o != neutral and normalize_text(o)
        and not re.match(r"(?:select|choose|please select|seciniz|bitte)\b", normalize_text(o))
    ]
    # "I am a Veteran, but do not fall into any of the categories" affirms:
    # what stands before "but" is the claim (Booz Allen, 2026-12-25).
    denying = [o for o in rows if _stated_polarity(re.split(r"(?i),?\s+(?:but|just not)\b", str(o))[0]) is False]
    affirming = [o for o in rows if o not in denying]
    picked = affirming if wanted else denying
    return picked[0] if len(picked) == 1 and (denying and affirming) else None


def _stated_polarity(stated: str) -> bool | None:
    """Yes/No a recorded sentence gives, or None when it names a value."""
    said = normalize_text(stated)
    lead = said.split(" ")[0] if said else ""
    if lead in {"yes", "evet"}:
        return True
    if lead in {"no", "hayir"}:
        return False
    # "Heterosexual" or "White" is a value, not a Yes/No. A sentence that
    # declines to answer is not a No either.
    if any(x in said for x in ("prefer", "wish", "decline", "rather not")):
        return None
    if re.search(r"\b(not|don t|do not|does not|never)\b", said):
        return False
    return None


_CONSENT_WORDS = re.compile(
    r"\b(consent|agree|authori[sz]e|allow|permit|einwillig\w*|zustimm\w*|toestemming|"
    r"acconsento|consiento|autorizo|consentement|onay\w*)\b"
)
_PROCESSING_WORDS = re.compile(
    r"\b(collect\w*|process\w*|use|using|store|storing|record|hold|provid\w*|shar\w*|verarbeit\w*|erheb\w*|"
    r"verwerk\w*|trattamento|tratamiento|traitement|isle\w*)\b"
)


def _sensitive_data_consent_plan(intent, question, facts, applicant, options):
    """Consent to PROCESS a sensitive attribute is not the attribute.

    Capgemini's SuccessFactors asks "I give my explicit consent for Capgemini
    Group to collect and process information about my disability ..." (Yes/No)
    above "I have a disability which I will need ... adjustments for", whose
    list stays EMPTY until consent is Yes; the gender consent likewise unlocks
    "How do you identify?". The recorded "No, I do not have a disability" was
    read as the consent's answer, both consents became No, and both questions
    below them stayed "No Selection". Where the applicant has recorded the
    attribute, the applicant has already chosen to give it: consent Yes, so the question
    can take their answer. Where the applicant has not, No.
    """
    q = normalize_text(question)
    if not (_CONSENT_WORDS.search(q) and _PROCESSING_WORDS.search(q)):
        return None
    stated = _explicit_sensitive_answer(question, facts, applicant, None)
    # "...my responses to the demographic data surveys above" names no single
    # attribute: it covers the survey, and the applicant recorded their answers.
    if not stated and re.search(
        r"demographic|diversity|survey|self[\s-]*identif|equal\s+opportunit|\beeo", q
    ):
        for key in ("gender", "race", "ethnicity", "sexual_orientation", "gender_identity"):
            if str(_fact(facts, applicant, key) or "").strip():
                stated = ("Yes", key)
                break
    # A lone tick box is the same consent (PlayStation: "By checking this
    # box, I consent to ... collecting ... my diversity data").
    if not options:
        return {
            "status": "planned", "intent": intent,
            "action": "check" if stated else "uncheck",
            "value": "Yes" if stated else "No", "confidence": 0.99,
            "grounding_keys": [stated[1]] if stated else [],
            "short_reason": "consent to process an attribute the applicant has recorded"
            if stated else "no recorded attribute; processing consent withheld",
        }
    if not (yes_option(options) and no_option(options)) or yes_option(options) == no_option(options):
        return None
    choice = yes_option(options) if stated else no_option(options)
    return {
        "status": "planned", "intent": intent, "action": "select_option",
        "value": choice, "confidence": 0.99,
        "grounding_keys": [stated[1]] if stated else [],
        "short_reason": (
            "consent to process an attribute the applicant has recorded"
            if stated else "no recorded attribute; processing consent withheld"
        ),
    }


def _options_name_genders(options) -> bool:
    rows = {normalize_text(str(x)) for x in (options or [])}
    return bool(rows & {"male", "man", "erkek", "mann", "homme"}) and bool(
        rows & {"female", "woman", "kadin", "frau", "femme"}
    )


#: Purposes beyond this application (normalized text, several languages).
_OPT_IN_PURPOSE = re.compile(
    r"newsletter|marketing|job alerts?|talent ?(?:pool|community)|communit(?:y|ies)"
    r"|future (?:career|job|positions|roles|opportunit)|zukunftige karriere|zukunftige stellen"
    r"|sms|text messages?|text-?/?sms|whatsapp|futures? opportunites|opportunites futures"
    r"|futuras oportunidades|future opportunita|toekomstige vacatures"
)

_DECLINED_CONSENT = re.compile(
    r"\b(?:do not|dont|don t|not)\s+(?:agree|consent|accept)\b|\bdisagree\b"
    r"|\bich stimme nicht\b|\bniet akkoord\b|\bno acepto\b|\bnon accetto\b"
)


def _never_in_government_row(question, options, facts, applicant):
    """The "I have never been employed by a Government Entity" row.

    Booz Allen lists six sentences about government service; the model found
    no such fact and four applications stopped there (2026-12-24). The
    recorded "government official: No" picks the only row that says never.
    """
    if not re.search(r"\bgovernment\b", normalize_text(question)):
        return None
    if _stated_polarity(str(_fact(facts, applicant, "government_official") or "")) is not False:
        return None
    rows = [o for o in options or [] if re.match(
        r"i (?:have|was) never (?:been |worked |served )", normalize_text(o))
        and "government" in normalize_text(o)]
    return rows[0] if len(rows) == 1 else None


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    never_row = _never_in_government_row(question, options, facts, applicant)
    if never_row:
        return {
            "status": "planned", "intent": intent, "action": "select_option",
            "value": never_row, "confidence": 0.98, "grounding_keys": ["government_official"],
            "short_reason": "never employed by a government (recorded)",
        }
    # A BOX THAT DECLINES WHAT IS ANSWERED BELOW IT STAYS EMPTY. ADP draws "I
    # decline to identify my race and ethnicity" over both lists; the record
    # answers them, and the ticked box fought the lists until the page looped
    # (Arnold, 2026-12-25).
    if (str(kind or "").casefold() == "checkbox" and not required and re.match(
            r"i (?:decline|do not wish|prefer not|choose not)\b.{0,40}\b(?:identify|disclose|answer|provide|say)\b",
            normalize_text(question)) and _explicit_sensitive_answer(question, facts, applicant, [])):
        return {
            "status": "planned", "intent": intent, "action": "skip_optional", "value": "",
            "confidence": 0.98, "grounding_keys": [],
            "short_reason": "the recorded answer is given instead of declining",
        }
    if intent in {"SENSITIVE_MANUAL", "VOLUNTARY_DEMOGRAPHICS"}:
        # A LONE BOX UNDER AN EQUAL-OPPORTUNITY STATEMENT IS ITS ACKNOWLEDGEMENT,
        # not a gender question. IQVIA's Workday Voluntary Disclosures box
        # ("IQVIA does not discriminate ... race, sex ...") was given "Male",
        # the write failed and the page stayed unfinished (2026-10-19).
        if str(kind or "").casefold() == "checkbox" and not options and re.search(
            r"does not discriminate|do not discriminate|equal (?:employment )?opportunity employer|"
            r"no questions? (?:is|are) intended|i (?:have read|acknowledge|understand|confirm)",
            normalize_text(question),
        ):
            return {
                "status": "planned", "intent": intent, "action": "check",
                "value": "Yes", "confidence": 0.99, "grounding_keys": [],
                "short_reason": "acknowledgement of an equal-opportunity statement",
            }
        consent_plan = _sensitive_data_consent_plan(intent, question, facts, applicant, options)
        if consent_plan:
            return consent_plan

    if intent == "SENSITIVE_MANUAL" and options:
        # AN AGREEMENT TO BE CHECKED IS NOT THE FACT CHECKED. CI Financial
        # (Workday): "...background check ... criminal record ... Please
        # indicate your agreement with this requirement" -- the recorded
        # criminal-record "No" was matched to "Do Not Agree" (2026-11-19).
        # Asked to agree/consent/authorize, the willing applicant agrees.
        q = normalize_text(question)
        if re.search(
            r"\b(?:indicate your (?:agreement|consent)|do you (?:agree|consent|authori[sz]e|accept)"
            r"|i (?:agree|consent|authori[sz]e|accept)|(?:agree|consent) to|authori[sz]e (?:us|the company|\w+ to)"
            r"|willing to (?:undergo|complete|submit to|consent))\b"
            # D-ploy: "I understand that part of the evaluation process is a
            # background check ... criminal record." YES/NO got NO (2026-12-11).
            r"|^\s*(?:i (?:understand|acknowledge|am aware|confirm that i (?:understand|am aware)))\b",
            q,
        ) and not ("?" in str(question or "") and re.match(r"\s*i (?:understand|acknowledge|am aware|confirm)\b", q)):
            agree = next(
                (o for o in options if re.match(r"(?i)\s*(?:i\s+)?(?:agree|consent|accept|authori[sz]e|yes)\b", str(o))
                 and not re.search(r"(?i)\b(?:not|don't|do not|disagree|decline)\b", str(o))),
                None,
            )
            if agree:
                return {
                    "status": "planned", "intent": intent, "action": "select_option",
                    "value": agree, "confidence": 0.99, "grounding_keys": [],
                    "short_reason": "agreement to a background check / screening",
                }

    if intent == "SENSITIVE_MANUAL":
        # The applicant's own recorded answer comes first. Still never inferred
        # -- but where the applicant has stated it themselves, writing "Decline" over it is
        # not privacy, it is a wrong answer the applicant has to fix by hand.
        stated_plan = _stated_answer_plan(
            intent, question, facts, applicant, options,
            reason="sensitive attribute stated by the applicant",
        )
        if stated_plan:
            return stated_plan
        # If the form itself offers an explicit non-disclosure choice, use that
        # instead of forcing the user to reveal or manually classify a sensitive
        # attribute. Never infer the underlying fact.
        neutral = neutral_demographic_option(options) if options else None
        if neutral:
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": neutral, "confidence": 0.995, "grounding_keys": [],
                "short_reason": "sensitive fact withheld using explicit non-disclosure option",
            }
        return {
            "status": "manual_required" if required else "planned",
            "intent": intent,
            "action": "manual_required" if required else "skip_optional",
            "value": "", "confidence": 1.0, "grounding_keys": [],
            "short_reason": "sensitive personal fact is never inferred",
        }

    if intent == "VOLUNTARY_DEMOGRAPHICS":
        # V108: the same rule as SENSITIVE_MANUAL above -- race, veteran status
        # and the rest are answered when the applicant recorded them, and left
        # alone when the applicant did not.
        stated_plan = _stated_answer_plan(
            intent, question, facts, applicant, options,
            reason="demographic attribute stated by the applicant",
        )
        if stated_plan:
            return stated_plan
        # V71: the applicant explicitly supplied gender.  Use that fact only for
        # an actual Gender/Sex question; other demographic categories remain
        # non-inferred and preserve the old privacy-safe behavior.
        q = normalize_text(question)
        explicit_gender = str(_fact(facts, applicant, "gender", "sex") or "").strip()
        # "How do you identify?" names no topic; its rows are Man / Woman.
        # Three Ireland asks "What is your gender?" over The applicant/Him, She/Her rows.
        said = str(_fact(facts, applicant, "pronouns") or "").strip()
        if said and "gender" in q and sum(
                bool(re.match(r"(?i)\s*(?:he|she|they)\s*/\s*(?:him|her|them)\b", str(o))) for o in options or []) >= 2:
            row = next((str(o) for o in options if normalize_text(str(o)).startswith(normalize_text(said))), None)
            if row:
                return {
                    "status":"planned","intent":intent,"action":"select_option","value":row,
                    "confidence":0.99,"grounding_keys":["pronouns"],
                    "short_reason":"pronouns stated by the applicant",
                }
        if explicit_gender and ("gender" in q or q in {"sex", "gender sex"} or _options_name_genders(options)):
            aliases = (explicit_gender, "Male", "Man", "M", "Erkek", "Mr", "Mr.", "Herr", "Mann", "Monsieur") if normalize_text(explicit_gender) in {"male","man","m","erkek"} else (explicit_gender,)
            if options:
                choice = _match_any(options, aliases)
                if choice:
                    return {
                        "status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.999,"grounding_keys":["gender"],
                        "short_reason":"explicit applicant gender fact",
                    }
            elif explicit_gender:
                return {
                    "status":"planned","intent":intent,"action":"fill_text","value":explicit_gender,
                    "confidence":0.995,"grounding_keys":["gender"],
                    "short_reason":"explicit applicant gender fact",
                }
        if not required:
            return {
                "status": "planned", "intent": intent, "action": "skip_optional",
                "value": "", "confidence": 0.995, "grounding_keys": [],
                "short_reason": "optional demographic self-identification left unanswered",
            }
        neutral = neutral_demographic_option(options) if options else None
        if neutral:
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": neutral, "confidence": 0.995, "grounding_keys": [],
                "short_reason": "required demographic uses explicit non-disclosure option",
            }
        return {
            "status": "manual_required", "intent": intent, "action": "manual_required",
            "value": "", "confidence": 1.0, "grounding_keys": [],
            "short_reason": "required demographic has no neutral option; do not infer identity",
        }

    if intent == "APPLICATION_PRIVACY_CONSENT":
        # ROWS THAT STATE A HEALTH OR IDENTITY STATUS ARE NOT A CONSENT. Airbus
        # (Workday) labels its disability question "By selecting 'yes,' you
        # consent to the processing of this personal data..." and the rows are
        # "Yes, I have an officially recognized disability of 33% or more" /
        # "No ..." -- the consent policy picked the Yes row and two applications
        # claimed a disability (2026-11-16). The applicant's record has none:
        # the row that negates the status, else the decline row, else nothing.
        status_rx = re.compile(
            r"\b(disab\w*|handicap\w*|behinder\w*|schwerbehinder\w*|impairment|veteran|ethnic\w*|race|"
            r"pregnan\w*|sexual orientation|transgender|minority|indigenous)", re.I)
        if options and sum(bool(status_rx.search(str(o))) for o in options) >= 1:
            negating = [o for o in options if status_rx.search(str(o)) and re.search(
                r"(?i)^\s*(?:no|nein|non|nee|hay[ıi]r)\b|\b(?:do not|don'?t|not|no)\b\s+(?:have|identify|am|a)\b|\bkeine?\b", str(o))]
            declining = [o for o in options if re.search(
                r"(?i)prefer not|do not wish|don'?t wish|decline|not to (?:say|answer|disclose)|keine angabe", str(o))]
            choice = (negating or declining or [None])[0]
            if not choice:
                return None
            return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                    "confidence": 0.97, "grounding_keys": ["disability"],
                    "short_reason": "status rows answered from the record, never as a consent"}
        # THE ROWS SAY WHAT IS AGREED TO. Ashby (Alt, 2026-12-28): "View our privacy
        # policy here" over "Yes/No - I consent to receiving text messages" went Yes.
        if len(options or []) == 2 and all(re.search(r"(?i)\b(?:text messages?|sms|whatsapp)\b", str(o)) for o in options):
            refusal = next((o for o in options if re.match(r"(?i)\s*no\b|.*\bdo not consent\b", str(o))), None)
            if refusal and not _fact(facts, applicant, "marketing_opt_in", "marketing_consent"):
                return {"status": "planned", "intent": "MARKETING_CONSENT", "action": "select_option", "value": refusal,
                        "confidence": 0.99, "grounding_keys": ["marketing_opt_in"], "short_reason": "text-message offer declined"}
        consent = _fact(facts, applicant, "application_privacy_consent")
        if consent is None:
            consent = True
        # A lone box that WITHHOLDS consent ("I have read the Privacy Notice
        # and I do not agree ...", Thales) is the refusal's tick: consenting
        # means leaving it empty.
        if not options and _DECLINED_CONSENT.search(normalize_text(question or "")):
            consent = not bool(consent)
        # AN OPTIONAL BOX THAT ALSO SIGNS UP IS AN OPT-IN, NOT THE CONSENT.
        # Red Bull: "...gelesen haben und verstehen, und stimmen zu, dass Sie zu
        # den Communities für zukünftige Karrieremöglichkeiten gehören" and the
        # same for SMS messages -- both ticked as if they were the privacy
        # notice. Marketing, community and messaging opt-ins stay off.
        if not options and not required and _OPT_IN_PURPOSE.search(normalize_text(question or "")):
            return {"status": "planned", "intent": intent, "action": "uncheck", "value": "No",
                    "confidence": 0.98, "grounding_keys": ["marketing_opt_in"],
                    "short_reason": "optional marketing/community/SMS opt-in stays off"}
        # A LIST OF AGREEMENTS IS NOT A YES/NO. Recruitee's "Legal Agreements"
        # offered "I agree with the privacy policy" and a required notice
        # ("Due to the high amount of applications..."); picking the one "yes"
        # left the notice unticked and Send was refused. Every statement that
        # is not a refusal, an opt-in to mail or a talent-pool retention.
        # A short "Kabul ediyorum." / "I agree" is a statement too (Aygaz: KVKK
        # text + "Kabul ediyorum.", both required; the short one was skipped).
        statements = [
            o for o in options
            if len(normalize_text(o)) > 25 or re.search(
                r"\b(agree|accept|consent|kabul|onay|einverstanden|akzeptier|akkoord|acepto|accetto|zgadzam)",
                normalize_text(o),
            )
        ]
        if bool(consent) and len(options) > 1 and len(statements) == len(options):
            keep = [o for o in options if not _DECLINED_CONSENT.search(normalize_text(o))
                    and not re.search(r"newsletter|marketing|job alerts?|talent ?pool|future (?:positions|job|roles|opportunit)|retain my"
                                      r"|stellenangebot|zuk(?:ü|ue)nftig|weitere (?:stellen|positionen)|bis zum widerruf|evidenzhaltung"
                                      r"|offres? d.emploi|futures? (?:offres|opportunit)|vacatures|toekomstige", o, re.I)]
            # ONE STATEMENT ON A SINGLE-CHOICE CONTROL. Westland asked
            # "Datenschutzerklärung" as radios -- delete after rejection, or
            # keep for future offers -- and both were sent as one answer; the
            # radio never held it and the form stopped. The retention row is
            # excluded above; the first remaining statement is the answer.
            if keep and str(kind or "").casefold() in {"radio", "select", "combobox"}:
                keep = keep[:1]
            if keep:
                return {"status":"planned","intent":intent,"action":"select_option","value":"||".join(keep),
                        "confidence":0.99,"grounding_keys":["application_privacy_consent"],
                        "short_reason":"every required agreement in the list is accepted"}
        if options:
            choice = yes_option(options) if bool(consent) else no_option(options)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.995,"grounding_keys":["application_privacy_consent"],
                        "short_reason":"application privacy/data-processing consent policy"}
        return {"status":"planned","intent":intent,"action":"check" if bool(consent) else "uncheck",
                "value":"Yes" if bool(consent) else "No","confidence":0.98,
                "grounding_keys":["application_privacy_consent"],
                "short_reason":"application privacy/data-processing consent policy"}

    if intent == "NO_CONCERNS":
        if options:
            choice = _match_any(options, ("No", "Hayır", "Nein", "Non", "Nee"))
            if not choice:
                choice = _leading_boolean_option(options, wanted=False)
            if not choice:
                return None
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": choice, "confidence": 0.97, "grounding_keys": [],
                "short_reason": "an applicant has no objection to the role's own terms",
            }
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": "No", "confidence": 0.95, "grounding_keys": [],
            "short_reason": "an applicant has no objection to the role's own terms",
        }
    return UNHANDLED
