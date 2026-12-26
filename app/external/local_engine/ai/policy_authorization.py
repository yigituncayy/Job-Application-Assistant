"""Deterministic authorization answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from app import applicant as person

import re

from .... import obs
from .intent_legal import (
    _claims_free_movement,
    citizenship_meets_requirement,
    required_citizenship_tokens,
)
from .option_matching import (
    _leading_boolean_option,
    _fact,
    _job_needs_no_permit,
    _match_any,
    _rank_sponsorship_option,
    _role_country_hint,
)
from .semantic_base import (
    _contains_any,
    _text,
    normalize_text,
)
from .legal_claim import PERMIT_NEEDED, legal_truth, read_legal_claim
from .policy_support import UNHANDLED


def _row_denying_citizenship_and_right(options) -> str | None:
    """The one row that says: not a citizen, and no permit either."""
    import re as _re

    best, best_score = None, 0
    for option in options or []:
        text = normalize_text(str(option))
        score = 0
        if _re.search(r"\b(not|non)\b.{0,40}\b(citizen|national|passport)", text) or "non eu" in text:
            score += 2
        if _re.search(
            r"\b(do not|don t|does not|no)\b.{0,25}\b(have|hold)?.{0,15}\b(right|permit|authori[sz]ation|visa)"
            r"|\b(need|require)s?\b.{0,20}\b(visa|permit|sponsor)", text,
        ):
            score += 2
        # Holding a visa/permit/right is a claim the applicant cannot make.
        if _re.search(r"\b(i hold|i have|holding|with (a|the) )\b.{0,25}\b(visa|permit|right|authori)", text) \
                and not _re.search(r"\b(do not|don t|no)\b.{0,25}\b(hold|have|right)", text):
            score -= 5
        if score > best_score:
            best, best_score = option, score
    return best if best_score >= 4 else None


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "CITIZENSHIP_REQUIREMENT":
        # THE QUESTION NAMES THE PASSPORT IT WANTS; THE PROFILE NAMES THE ONE
        # HE HAS. Nothing else decides this -- not the job country, not the
        # sponsorship fact, not how the sentence phrases the requirement.
        wanted = required_citizenship_tokens(question)
        meets = citizenship_meets_requirement(wanted, citizenship)
        if not wanted:
            return None
        if options:
            if meets:
                choice = _match_any(options, (
                    "Yes, I am", "Yes, I do", "Yes, I have", "Yes", "Ja", "Evet",
                ))
            else:
                choice = _match_any(options, (
                    "No, I am not", "No, I do not", "No, I don't", "No",
                    "Nein", "Hayir",
                    # A status list instead of a yes/no: the truthful row says
                    # the applicant is outside the requirement.
                    "Non-EU citizen", "Non EU citizen", "Third country national",
                    "Work permit required", "I require a work permit",
                    "I will need sponsorship", "Need sponsorship",
                ))
                # A STATUS SENTENCE THAT DENIES BOTH. Amadeus (Workday): "I am
                # not an EU/EEA or Swiss citizen and do not have the right to
                # work in the EEA" beside "...but I hold a VISA or work permit"
                # -- no keyword above names it, the model took the visa row and
                # the truth guard stopped the run.
                if not choice:
                    choice = _row_denying_citizenship_and_right(options)
                if choice and _claims_free_movement(choice):
                    obs.event(
                        "answer.false_status_rejected",
                        level="WARNING",
                        intent=intent,
                        option=str(choice)[:120],
                    )
                    choice = None
            if not choice:
                # No row states the truth. Declining sends the question on;
                # picking the only remaining row would claim a passport.
                return None
            return {"status": "planned", "intent": intent, "action": "select_option",
                    "value": choice, "confidence": 0.99,
                    "grounding_keys": ["country_citizenship"],
                    "short_reason": "citizenship requirement checked against own citizenship"}
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "Yes" if meets else "No", "confidence": 0.97,
                "grounding_keys": ["country_citizenship"],
                "short_reason": "citizenship requirement; options not observable"}

    # "ARE YOU PLANNING TO APPLY for a visa/work permit?" asks intent, not
    # standing. The applicant relocates for the job and needs one: Yes. Kyndryl x3 got No.
    if intent in {"WORK_AUTHORIZATION", "VISA_SPONSORSHIP"} and not _job_needs_no_permit(job, question) and re.search(
        r"\b(?:planning|plan|intend\w*|willing|prepared) to (?:apply|obtain|get|acquire)\b.{0,40}\b(?:visa|permit)\b",
        normalize_text(question),
    ):
        row = _match_any(options, ("Yes",)) if options else "Yes"
        if row:
            return {"status": "planned", "intent": intent,
                    "action": "select_option" if options else "fill_text", "value": row,
                    "confidence": 0.97, "grounding_keys": ["requires_visa_sponsorship"],
                    "short_reason": "will apply for the permit the job needs"}
    if intent == "WORK_AUTHORIZATION":
        permitted_role = _job_needs_no_permit(job)
        # "ARE YOU A U.S. PERSON?" ASKS WHO THE APPLICANT IS, NOT WHERE HE MAY
        # WORK.
        #
        # Export-control forms define the term with citizenship words -- US
        # citizen, US national, lawful permanent resident, asylee -- which is
        # why the question lands here at all. Answering it from the ROLE's
        # location would say Yes for a role at home, and the applicant is
        # a citizen of another country. The answer is their, not
        # the job's.
        if _contains_any(normalize_text(question), (
            "u s person", "us person", "u s persons", "us persons",
        )):
            authorized = person.country(str(citizenship or "")).iso2 == "US" or normalize_text(citizenship) in {
                "united states", "united states of america", "usa", "us",
            }
        else:
            # THE SENTENCE'S OWN COUNTRY DECIDES. "Can you work in the UK
            # without sponsorship?" on a role at home is a question
            # about the UK; reading only job.location answered it Yes.
            truth = legal_truth(
                read_legal_claim(question), facts=facts, applicant=applicant, job=job,
            )
            if truth is not None:
                authorized = truth
            elif permitted_role:
                authorized = True
            else:
                authorized = False if person.job_country(job) else person.standing_abroad()
        if options:
            if authorized:
                choice = _match_any(options, (
                    "Yes, I am authorized to work", "Yes, eligible to work", "I am eligible to work",
                    "I am authorized to work", "I have the right to work", "Yes",
                ))
            else:
                q = _text(question, job.get("location"))
                remote_outside = _contains_any(q, ("remote", "outside of the us", "outside the us"))
                choice = None
                if remote_outside:
                    choice = _match_any(options, (
                        "Doesn't apply - I'm applying from outside of the US to work remotely",
                        "Does not apply - applying remotely from outside", "Not applicable",
                    ))
                if not choice:
                    # Prefer the semantically explicit negative/legal option before a
                    # generic No. Multi-country ATS forms often encode sponsorship in
                    # the work-authorization option itself.
                    choice = _match_any(options, (
                        "No, I will need sponsorship", "No, I am not currently authorized",
                        "I am not currently eligible to work", "I will need sponsorship",
                        "Need sponsorship", "Require sponsorship",
                        "Requires sponsorship", "Not authorized",
                        # A STATUS list, not a yes/no: an Austrian form offered
                        # "EU citizen - no need to for work permit / Work permit
                        # for Austria available / Work permit required", and the
                        # bare "No" below fuzzy-matched the EU-citizen row. The
                        # applicant needs a permit; the truthful row is the
                        # one that says a permit is required.
                        # The truthful row, in the words these forms use. An
                        # Austrian list read "Non EU without work permit" and
                        # nothing matched it, so the field was left empty --
                        # better than the EU-citizen row it used to pick, but
                        # still a required question with no answer.
                        # JazzHR's citizenship/eligibility list has no "No":
                        # it names statuses. The applicant is a non-citizen who
                        # needs authorization, and saying so is the whole point
                        # of the question.
                        "Non-citizen seeking work authorization",
                        "Non citizen seeking work authorization",
                        "Non EU without work permit",
                        "Non-EU without work permit",
                        "Non EU citizen without work permit",
                        "Non-EU citizen - work permit required",
                        "Non-EU citizen", "Non EU", "Third country national",
                        "Work permit required", "Work permit is required",
                        "Requires work permit", "Visa required", "Needs a visa",
                        "Arbeitserlaubnis erforderlich",
                        "Keine Arbeitserlaubnis",
                        "No",
                    ))
                if not choice:
                    # A STATUS LIST'S DENIAL ROW, in any wording. City of
                    # Edmonton (Taleo): Citizen / Permanent Resident / Work
                    # Permit ... / "Not eligible to work in Canada at this
                    # time" -- matched nothing above, the policy fell through
                    # and five models picked the row at confidence 0.00, all
                    # refused (2026-11-19).
                    choice = next((
                        str(o) for o in options
                        if re.match(
                            r"(?i)\s*(?:i\s+am\s+)?(?:not|currently\s+not)\s+(?:currently\s+)?(?:eligible|authori[sz]ed|permitted|entitled)\b"
                            r"|\s*(?:i\s+)?(?:do\s+not|don'?t)\s+(?:have|hold)\s+(?:the\s+)?(?:right|authori[sz]ation|eligibility|permit)"
                            r"|\s*none of the above\b",
                            str(o),
                        )
                    ), None)
            # "NO, I AM NOT ENTITLED TO WORK IN CANADA" IS THE NO ROW. The matcher
            # ignores a bare "No" inside a sentence, so a plain two-row list had
            # no answer and the job was dropped (2026-12-26). The No row must
            # itself deny the right: "No, I do not need a permit" does not.
            if not choice:
                row = _leading_boolean_option(options, wanted=bool(authorized))
                if row and (authorized or not re.search(r"(?i)\b(?:need|requir)", row) and re.search(
                    r"(?i)\b(?:not|cannot|don'?t have)\b(?:\W+\w+){0,4}?\W+"
                    r"(?:entitled|eligible|authori[sz]\w+|allowed|permitted|(?:the |a )?(?:legal )?right|work)\b", row,
                )):
                    choice = row
            if not authorized:
                if choice and _claims_free_movement(choice):
                    # Never let a "no permit needed" row answer for an
                    # applicant who needs one, however it was matched.
                    obs.event(
                        "answer.false_status_rejected",
                        level="WARNING",
                        intent=intent,
                        option=str(choice)[:120],
                    )
                    choice = None
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": ["home_work_authorized" if permitted_role else "eu_work_authorized"],
                        "short_reason": "work authorization policy"}
            return None
        # "ON WHAT BASIS are you allowed to work in Europe?" asks the basis, in a
        # text box: a bare "No" was refused by the shape guard and the page
        # agent looped six times (Docplanner, 2026-11-13). The basis, in words.
        qn = _text(question)
        if str(kind or "").casefold() in {"text", "textarea"} and re.search(
            r"\b(?:on what basis|what basis|what is your (?:current )?(?:work|visa|immigration|residence) (?:status|permit|basis)|"
            r"which (?:visa|permit)|what (?:visa|permit|type of (?:visa|permit)))\b", qn,
        ):
            value = (
                "I am currently authorized to work there." if authorized else
                f"I am {person.citizen_phrase()} and do not currently hold a work permit for this location; "
                "I would require visa sponsorship."
            )
            return {"status": "planned", "intent": intent, "action": "fill_text", "value": value,
                    "confidence": 0.97,
                    "grounding_keys": ["home_work_authorized" if permitted_role else "eu_work_authorized"],
                    "short_reason": "work authorization basis, stated"}
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "Yes" if authorized else "No", "confidence": 0.94,
                "grounding_keys": ["home_work_authorized" if permitted_role else "eu_work_authorized"],
                "short_reason": "work authorization policy; options not observable"}

    if intent == "RESIDES_IN_COUNTRY":
        # "Do you currently live in Portugal?" is a fact about them, not about
        # the role: the country named in the question is the only one that
        # matters, and the applicant lives in Türkiye.
        lives_there = legal_truth(
            read_legal_claim(question), facts=facts, applicant=applicant, job=job,
        )
        if lives_there is None and options and _match_any(options, ("Yes", "Ja", "Oui", "Si", "Sim", "Evet")) \
                and _match_any(options, ("No", "Nein", "Non", "Nao", "Hayir")):
            # A YES/NO WITH NO PLACE IN IT ("Are you based in ?", "Are you
            # located in (Country)?" -- the template's blank) asks about the
            # role's place. Reboot Monkey: 18 applications said "Yes" for a
            # Danish/Swedish/Dutch site.
            place = normalize_text(str(job.get("location") or "") if isinstance(job, dict) else str(getattr(job, "location", "") or ""))
            at_home = person.names_own_place(place)
            choice = _match_any(options, ("Yes", "Ja", "Oui", "Si", "Sim", "Evet") if at_home
                                else ("No", "Nein", "Non", "Nao", "Hayir"))
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option",
                        "value": choice, "confidence": 0.97,
                        "grounding_keys": ["country_residence", "job.location"],
                        "short_reason": "unnamed place = the role's place; against the country of residence"}
        if lives_there is None:
            # "Where do you currently reside?" over a country list asks for
            # the country itself: the applicant's own row answers it.
            return _residence_country_row(intent, options, residence)
        if options:
            choice = _match_any(options, (
                "Yes", "Ja", "Oui", "Si", "Sim", "Evet",
            ) if lives_there else ("No", "Nein", "Non", "Nao", "Hayir"))
            if not choice:
                return None
            return {"status": "planned", "intent": intent, "action": "select_option",
                    "value": choice, "confidence": 0.98,
                    "grounding_keys": ["country_residence"],
                    "short_reason": "where the applicant actually lives"}
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "Yes" if lives_there else "No", "confidence": 0.95,
                "grounding_keys": ["country_residence"],
                "short_reason": "where the applicant actually lives"}

    if intent == "VISA_SPONSORSHIP":
        # "INDICATE ALL COUNTRIES for which you require sponsorship ... For
        # example, France, India" asks for names, not Yes/No (HPE, 2026-12-25).
        if not options and re.search(
            r"\b(?:indicate|list|name|specify|state|which|what)\b[^.?]{0,40}\b(?:countr(?:y|ies)|locations?)\b[^.?]{0,90}\b(?:sponsor\w*|visa|permit)\b",
            normalize_text(question),
        ):
            where = person.job_country(job)
            if not where:
                return None
            needed = not _job_needs_no_permit(job, question) and person.needs_sponsorship(where)
            return {"status": "planned", "intent": "SPONSORSHIP_COUNTRIES", "action": "fill_text",
                    "value": where.english if needed else "N/A", "confidence": 0.98,
                    "grounding_keys": ["requires_visa_sponsorship"],
                    "short_reason": "the job's country, where a permit is needed"}
        claim = read_legal_claim(question)
        named = (
            legal_truth(claim, facts=facts, applicant=applicant, job=job)
            if claim is not None and claim.topic == PERMIT_NEEDED and claim.country
            else None
        )
        if named is not None:
            # The question names its own country; the role's does not apply.
            required_sponsorship = named
        elif _job_needs_no_permit(job, question):
            # Resident in Turkiye and the role hires within a scope that
            # includes Turkiye -> no permission has to be sponsored.
            required_sponsorship = False
        else:
            required_sponsorship = person.needs_sponsorship(person.job_country(job))
        if options:
            if required_sponsorship:
                # Country-specific legal state owns the answer before generic
                # sentence ranking. Otherwise "won't need sponsorship" can win
                # merely because it contains the words need+sponsorship.
                role_country = _role_country_hint(job, question)
                candidates = []
                if role_country == "germany":
                    candidates.extend([
                        "Yes, will need sponsorship in Germany",
                        "Need sponsorship in Germany",
                    ])
                if role_country == "united states":
                    candidates.extend([
                        "Yes, will need sponsorship in the US",
                        "Need sponsorship in the US",
                    ])
                country_choice = _match_any(options, candidates)
                if country_choice:
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": country_choice,
                        "confidence": 0.997,
                        "grounding_keys": ["requires_visa_sponsorship"],
                        "short_reason": "country-specific sponsorship policy",
                    }
            if required_sponsorship:
                # "Not Required / Work Permit / Other" (CI Financial): the row
                # naming the permit type is the need.
                from .legal_claim import names_required_permit

                named_row = next((o for o in options if names_required_permit(str(o))), None)
                if named_row and not any(re.match(r"(?i)\s*yes\b", str(o)) for o in options):
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": named_row,
                        "confidence": 0.99,
                        "grounding_keys": ["requires_visa_sponsorship"],
                        "short_reason": "the permit the applicant will require",
                    }
            semantic_choice = _rank_sponsorship_option(
                options, required_now=required_sponsorship
            )
            if semantic_choice:
                return {
                    "status": "planned", "intent": intent,
                    "action": "select_option", "value": semantic_choice,
                    "confidence": 0.997,
                    "grounding_keys": ["requires_visa_sponsorship"],
                    "short_reason": "visible sponsorship state matches applicant policy",
                }
            if required_sponsorship:
                choice = _match_any(options, ("Yes, will need sponsorship", "I need sponsorship", "Need sponsorship", "Yes"))
                if not choice:
                    # TWO YES ROWS: "currently require" and "currently hold
                    # temporary work authorization, but will require". He holds
                    # none (Palo Alto Networks, 2026-12-25).
                    yes_rows = [str(o) for o in options if re.match(r"(?i)\s*yes\b", str(o))]
                    honest = [o for o in yes_rows if not re.search(
                        r"(?i)\b(?:hold|have|am on|on an?)\b.{0,30}\b(?:authori[sz]ation|visa|permit|opt|ead)\b", o)]
                    if len(yes_rows) > 1 and len(honest) == 1:
                        choice = honest[0]
            else:
                choice = _match_any(options, (
                    "I am eligible to work and won't need sponsorship", "I will not need sponsorship",
                    "No sponsorship required", "No",
                ))
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": ["requires_visa_sponsorship"], "short_reason": "visa sponsorship policy"}
            return None
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "Yes" if required_sponsorship else "No", "confidence": 0.94,
                "grounding_keys": ["requires_visa_sponsorship"], "short_reason": "visa sponsorship policy; options not observable"}
    return UNHANDLED


def _residence_country_row(intent, options, residence):
    """The applicant's country among the rows of a country list, or None."""
    from ..utils import canonical_country_option

    home = canonical_country_option(residence or "") or person.home().key
    rows = [option for option in (options or []) if canonical_country_option(option) == home]
    if len(options or []) < 20 or len(rows) != 1:
        return None
    return {"status": "planned", "intent": intent, "action": "select_option",
            "value": rows[0], "confidence": 0.98,
            "grounding_keys": ["country_residence"],
            "short_reason": "the country the applicant lives in"}
