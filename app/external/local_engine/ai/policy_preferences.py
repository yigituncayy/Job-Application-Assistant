"""Deterministic preferences answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from app import applicant as person

import re
from .option_matching import (
    _fact,
    _match_any,
    no_option,
    yes_option,
)
from .semantic_base import (
    _contains_any,
    _text,
    normalize_text,
)
from .policy_support import UNHANDLED


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "WORK_STANCE":
        # THE APPLICANT ALREADY ANSWERED THIS, ONCE, IN HIS PROFILE.
        #
        # A stance question has no fact to look up and no reason to stop a run:
        # ``work_stance_default_yes`` is the applicant's standing instruction -
        # say yes to what the role needs, and say it with confidence.
        #
        # Only unambiguous controls are decided here. A Yes/No chooser is a
        # zero-token yes; an either/or list is answered with the option that
        # keeps both channels open when the site offers one. Anything with real
        # nuance (free text, an odd option set) deliberately returns None so the
        # model can write a specific sentence instead of a canned one.
        stance = _fact(facts, applicant, "work_stance_default_yes")
        if stance is not None and not bool(stance):
            return None
        if not options:
            return None
        choice = yes_option(options)
        if not choice:
            choice = _match_any(options, (
                "Both", "Either", "Any", "Either is fine", "Both are fine",
                "No preference", "Comfortable with both", "Happy with both",
                "Open to both", "Beides", "Allebei", "Her ikisi de", "Fark etmez",
            ))
        if not choice:
            return None
        return {
            "status":"planned", "intent":intent, "action":"select_option",
            "value":choice, "confidence":0.93,
            "grounding_keys":["work_stance_default_yes"],
            "short_reason":"declared willingness stance",
        }

    if intent == "NOTIFICATION_METHOD":
        if options:
            choice = _match_any(options, (
                "Email", "E-mail", "E-mail only", "Email only",
                "Electronic mail", "Per E-Mail",
            ))
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.995,
                "grounding_keys":["email"],
                "short_reason":"profile contact method",
            }
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":"Email", "confidence":0.99,
            "grounding_keys":["email"],
            "short_reason":"profile contact method",
        }

    if intent == "NOTIFICATION_LANGUAGE":
        candidates = (
            "English", "English (United Kingdom)", "English (United States)",
            "English UK", "English US",
        )
        if options:
            choice = _match_any(options, candidates)
            if not choice:
                choice = next(
                    (str(option) for option in options if "english" in normalize_text(option)),
                    None,
                )
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.999,
                "grounding_keys":["english_level"],
                "short_reason":"documented professional English preference",
            }
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":"English", "confidence":0.995,
            "grounding_keys":["english_level"],
            "short_reason":"documented professional English preference",
        }

    if intent == "CANDIDATE_VISIBILITY":
        broad = _fact(facts, applicant, "future_opportunities_consent", "talent_pool_consent")
        broad = True if broad is None else bool(broad)
        if options:
            # German group-sharing consent (Umantis "Datenfreigabe"): the broad
            # row names the Konzerngesellschaften, the narrow one keeps the data
            # "ausschließlich für das aktuelle Bewerbungsverfahren".
            broad_rx = re.compile(
                r"(all relevant|group companies|worldwide|open positions|future positions"
                r"|konzerngesellschaft|konzernunternehmen|unternehmensgruppe"
                r"|ich bin damit einverstanden)", re.I
            )
            narrow_rx = re.compile(
                r"(only for (?:the|this) job|only.*job i apply|relevant job position"
                r"|ausschlie(?:ß|ss)lich f(?:ü|ue|u)r|nur f(?:ü|ue|u)r (?:das|die|diese))", re.I
            )
            matcher = broad_rx if broad else narrow_rx
            choice = next(
                (str(option) for option in options if matcher.search(str(option))),
                None,
            )
            if not choice:
                # A plain Ja/Nein share-my-data question ("Datenfreigabe
                # Drittstaaten") follows the same standing preference.
                choice = yes_option(options) if broad else no_option(options)
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.997,
                "grounding_keys":["future_opportunities_consent"],
                "short_reason":"candidate visibility follows future-opportunities preference",
            }
        return None

    if intent == "FOREIGN_ID_HELD":
        # Another country's personal number (NIE, PESEL, BSN, SSN...): the
        # record holds only a Turkish one, so the honest answer is No.
        if options:
            choice = no_option(options)
            if not choice:
                return None
            return {"status": "planned", "intent": intent, "action": "select_option",
                    "value": choice, "confidence": 0.97,
                    "grounding_keys": ["country_citizenship"],
                    "short_reason": "no foreign personal ID on record"}
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "No", "confidence": 0.95,
                "grounding_keys": ["country_citizenship"],
                "short_reason": "no foreign personal ID on record"}

    if intent == "PASSPORT":
        # "Do you have a passport?" is a yes/no the profile can answer. "What
        # is your passport number?" is a document number nobody should type on
        # the applicant's behalf, and answering "Yes" into it would be worse
        # than stopping - so that wording is handed back for manual entry.
        if _contains_any(_text(question), (
            "number", "no.", "numara", "nummer", "numero", "número",
            "expiry", "expiration", "issued", "valid until",
        )):
            return None
        value = _fact(facts, applicant, "has_valid_passport")
        if value is None:
            value = _fact(facts, applicant, "passport_valid_6_months")
        if value is not None:
            held = bool(value) if not isinstance(value, str) else normalize_text(value) in {
                "yes", "true", "1", "evet", "var"}
            if options:
                choice = yes_option(options) if held else no_option(options)
                if choice:
                    return {"status": "planned", "intent": intent, "action": "select_option",
                            "value": choice, "confidence": 0.98,
                            "grounding_keys": ["has_valid_passport"],
                            "short_reason": "passport profile fact"}
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": "Yes" if held else "No", "confidence": 0.95,
                    "grounding_keys": ["has_valid_passport"],
                    "short_reason": "passport profile fact"}

    if intent == "DRIVER_LICENSE":
        # "Which categories do you hold?" wants the classes, not a yes/no. Only
        # a free-text box can take them; a yes/no select still gets yes/no.
        classes = _fact(facts, applicant, "driving_license_classes")
        wants_classes = _contains_any(_text(question), (
            "categor", "class", "klasse", "kategori", "type of licence",
            "which licence", "which license",
        ))
        if classes and wants_classes and not options:
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": str(classes), "confidence": 0.95,
                    "grounding_keys": ["driving_license_classes"],
                    "short_reason": "driver-license classes profile fact"}
        # THE ROWS SAY WHAT IS ASKED. Skeeled opens a second "Driving License"
        # list after Yes whose rows are A, A1, A2, AM, B, BE...: the label never
        # says "category", and "Yes" was typed into it three times. A list of
        # licence classes takes the recorded classes; with none recorded it is
        # a record the policy cannot fill.
        class_rows = [
            o for o in (options or [])
            if re.fullmatch(r"(?:A|A1|A2|AM|B|B1|BE|C|C1|C1E|CE|D|D1|D1E|DE|T|F|G|M)", str(o).strip(), re.I)
        ]
        if len(class_rows) >= 3:
            held = [c.strip().upper() for c in re.split(r"[,;/|\s]+", str(classes or "")) if c.strip()]
            picked = [o for o in class_rows if str(o).strip().upper() in held]
            if not picked:
                return UNHANDLED
            return {"status": "planned", "intent": intent, "action": "select_option",
                    "value": "||".join(picked), "confidence": 0.97,
                    "grounding_keys": ["driving_license_classes"],
                    "short_reason": "driver-license classes profile fact"}
        value = _fact(facts, applicant, "driving_license")
        # A licence of the applicant's own country is the one on record.
        own_licence = person.home().mentioned_in(question or "") or person.home().iso2 in {"US", "CA", "GB"}
        # A LICENCE OF ANOTHER COUNTRY IS NOT HIS. FortisBC asked "Do you have
        # a valid class Canadian driver's license?" and the Turkish licence
        # answered Yes. A question naming a North American / UK licence (or a
        # provincial class) is answered No; a bare "driver's license" stays Yes.
        foreign_licence = re.search(
            r"(?i)\b(canad\w*|ontario|british columbia|alberta|quebec|qu[eé]bec|manitoba|saskatchewan|nova scotia|"
            r"new brunswick|provincial|u\.?s\.?|american|state[- ]issued|uk|british|dvla)\b.{0,40}\b(driv|licen[cs]e|permit)"
            r"|\bclass\s*(5|g|g2|d)\b|\bg2?\s+licen[cs]e\b"
            # "a drivers license for the country in which you are applying"
            r"|licen[cs]e\b.{0,40}\b(country|province|state)\b.{0,25}\b(apply|applying|position|job|role|located)",
            str(question or ""),
        )
        if value is not None and foreign_licence and not own_licence:
            if options:
                choice = no_option(options)
                if choice:
                    return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                            "confidence": 0.97, "grounding_keys": ["driving_license"],
                            "short_reason": "licence held is another country's, not the one named"}
            return {"status": "planned", "intent": intent, "action": "fill_text", "value": "No",
                    "confidence": 0.95, "grounding_keys": ["driving_license"],
                    "short_reason": "licence held is another country's, not the one named"}
        if value is not None:
            enabled = bool(value) if not isinstance(value, str) else normalize_text(value) in {"yes","true","1","evet","var"}
            if options:
                choice = yes_option(options) if enabled else no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.98,"grounding_keys":["driving_license"],"short_reason":"driver-license profile fact"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if enabled else "No",
                    "confidence":0.95,"grounding_keys":["driving_license"],"short_reason":"driver-license profile fact"}

    if intent == "WORK_MODE":
        q = _text(question)
        # THE ROWS NAME THE MODES. "What is your preferred working model?" --
        # "I am comfortable with a hybrid model" / "I am only looking for full
        # remote roles": yes_option() picked the remote row (Schwarz STACKIT,
        # 2026-12-21). The applicant relocates and works hybrid or on site; a row that
        # restricts them to remote only is never their answer.
        named = [str(o) for o in (options or [])]
        if len(named) >= 2 and sum(bool(re.search(r"(?i)hybrid|remote|on.?site|office|in.?person|home", o)) for o in named) >= 2:
            def _mode_rank(o: str) -> int:
                n = normalize_text(o)
                if re.search(r"\b(?:only|exclusively|strictly|nur|uniquement|solo)\b", n) and re.search(r"remote|home|telework", n):
                    return 9
                if "hybrid" in n or "flexib" in n or re.search(r"\b(?:any|all|either|open to all|no preference)\b", n):
                    return 0
                if re.search(r"on.?site|office|in.?person|presencial|vor ort", n):
                    return 1
                if re.search(r"remote|home|telework", n):
                    return 3
                return 5
            best = min(named, key=_mode_rank)
            if _mode_rank(best) < 5:
                return {"status":"planned","intent":intent,"action":"select_option","value":best,
                        "confidence":0.96,"grounding_keys":["hybrid_work"],"short_reason":"work-mode row: hybrid/on-site, never remote-only"}
        if "remote" in q:
            value = _fact(facts, applicant, "remote_work")
            key = "remote_work"
        elif "hybrid" in q:
            value = _fact(facts, applicant, "hybrid_work")
            key = "hybrid_work"
        else:
            value = _fact(facts, applicant, "onsite_work")
            key = "onsite_work"
        if value is not None:
            enabled = bool(value) if not isinstance(value, str) else normalize_text(value) in {"yes","true","1","evet"}
            # "WILL THIS IMPACT YOUR APPLICATION?" ASKS FOR THE OBJECTION.
            # 3S Money: "Our hybrid working policy is 2 days remote weekly,
            # will this impact your application with us?" got Yes -- a
            # willing applicant's answer there is No (2026-11-10).
            if re.search(r"\b(?:impact|affect|be an? (?:problem|issue|concern)|cause (?:you )?(?:any )?(?:problem|issue)"
                         r"|concerns? (?:about|with)|deal[- ]?breaker|prevent you)\b", q):
                enabled = not enabled
            # "ARE YOU BASED IN BELGIUM AND OPEN TO HYBRID ..." is a residence
            # claim joined by AND: the applicant lives in Istanbul, so the whole answer is
            # No (Qargo got Yes, 2026-11-11). "based in X OR willing to
            # relocate" stays a willingness question.
            based = re.search(r"\b(?:based|located|living|residing|resident|reside|live)\s+(?:in|near|close to|around)\s+(?:the\s+)?([a-z]+)", q)
            # ...but "TD REQUIRES THAT YOU CONTINUE TO RESIDE IN CANADA for the
            # duration of the role -- please confirm" is a condition of the job
            # the applicant will meet by relocating, not a claim about today; it went out
            # "No, I will not be able to meet this requirement" (2026-11-19).
            requirement = re.search(r"\b(?:requires?|required|must|need to|continue to|for the duration|while (?:you are )?in (?:this|the) role"
                                    r"|please confirm|confirm that you understand)\b", q) \
                and not re.search(r"\b(?:are|do) you (?:currently |presently |already )?(?:based|located|living|residing|live|reside)\b", q)
            if based and not requirement and not person.names_own_place(based.group(1)) \
                    and not re.search(r"\bor\b[^?]{0,40}\b(?:relocat\w*|willing|open|move|able)\b", q):
                enabled = False
            # "ARE YOU CURRENTLY ABLE TO COMMUTE to our office in Sarasota?" is
            # about today: Yes went out from another country (IPG, 2026-12-25).
            if re.search(r"\b(?:currently|presently|already) (?:able to |can )?commut\w*\b", q) and not re.search(
                    r"\brelocat\w*\b", q) and not person.names_own_place(q):
                enabled = False
            if options:
                choice = yes_option(options) if enabled else no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.97,"grounding_keys":[key],"short_reason":"work-mode preference"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if enabled else "No",
                    "confidence":0.94,"grounding_keys":[key],"short_reason":"work-mode preference"}

    if intent == "COMMUTABLE_DISTANCE":
        # This asks about the applicant's CURRENT commute, not willingness to
        # relocate.  Use explicit residence city/country and the city named in
        # the question.  Never spend an LLM call for an obvious Istanbul->Dublin
        # style fact.
        q = normalize_text(question)
        residence_city = normalize_text(_fact(facts, applicant, "city", "residence_city") or "")
        residence_country = normalize_text(_fact(facts, applicant, "country_residence") or "")
        target_tokens = [
            name for name in ("dublin","london","berlin","munich","munchen","hamburg","amsterdam","paris","vienna","wien","madrid","barcelona","lisbon","porto","freiburg","zagreb","stockholm")
            if name in q
        ]
        target = target_tokens[0] if target_tokens else ""
        if target and residence_city:
            yes = target in residence_city or residence_city in target
            if options:
                choice = yes_option(options) if yes else no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.995,"grounding_keys":["city"],"short_reason":"current residence vs named commute city"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if yes else "No",
                    "confidence":0.99,"grounding_keys":["city"],"short_reason":"current residence vs named commute city"}
        # A COMMUTE LIST IS NOT ALWAYS A YES/NO.
        #
        # Devis offers three rows: within commuting distance / not within it but
        # open to self-relocation / not within it and not open to it. The city
        # table above is Europe-only, so Washington DC matched nothing, and a
        # required question with a truthful row available was left to a model.
        # The applicant lives in one city and is willing to relocate.
        if options and residence_city:
            job_location = normalize_text(str(job.get("location") or ""))
            elsewhere = bool(job_location) and (
                residence_city not in job_location
                and (not residence_country or residence_country not in job_location)
            )
            if elsewhere:
                relocate = _fact(facts, applicant, "willing_to_relocate")
                willing = bool(relocate) if relocate is not None else False
                wanted = (
                    ("but am open to self relocation", "but open to self relocation",
                     "but am willing to relocate", "but willing to relocate")
                    if willing else
                    ("and am not open to self relocation", "not willing to relocate")
                )
                choice = _match_any(options, wanted)
                if choice:
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": choice,
                        "confidence": 0.98,
                        "grounding_keys": ["city", "willing_to_relocate"],
                        "short_reason": "lives elsewhere; relocation stance is recorded",
                    }

        # A PLAIN YES/NO IS ANSWERED BY THE JOB'S OWN LOCATION.
        #
        # Long View (Calgary) asked "Do you reside within 50km of a Long View
        # office?" with Yes/No. The rows above are relocation phrasings, so
        # nothing matched and a model said Yes for an applicant in Istanbul.
        # The office in question is the one this job sits in: the applicant's
        # own city there is Yes, anywhere else is No. A remote posting names
        # no office, so it stays open.
        job_location = normalize_text(str(job.get("location") or ""))
        if residence_city and job_location and not any(
            x in job_location for x in ("remote", "anywhere", "worldwide")
        ):
            same_city = residence_city in job_location
            elsewhere = not same_city and (
                not residence_country or residence_country not in job_location
            )
            if same_city or elsewhere:
                if options:
                    choice = yes_option(options) if same_city else no_option(options)
                    if choice:
                        return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                                "confidence":0.98,"grounding_keys":["city"],"short_reason":"current residence vs the job's office location"}
                else:
                    return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if same_city else "No",
                            "confidence":0.97,"grounding_keys":["city"],"short_reason":"current residence vs the job's office location"}

        # If the prompt only names a different country and we know the applicant
        # lives in Türkiye, that is also deterministically not a current commute.
        if person.home() and any(x in q and not person.home().named_in(x) for x in ("ireland","united kingdom"," uk ","germany","netherlands","france","spain","portugal","croatia","sweden")):
            if options:
                choice = no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,"confidence":0.99,"grounding_keys":["country_residence"],"short_reason":"current residence country differs"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"No","confidence":0.99,"grounding_keys":["country_residence"],"short_reason":"current residence country differs"}
    return UNHANDLED
