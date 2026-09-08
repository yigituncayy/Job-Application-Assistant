"""Declared work stance: willingness questions are answerable, not unknown.

A form asks two different kinds of question and the engine used to treat them
the same way.  "Do you have a work permit" is a VERIFIABLE FACT: inventing one
is a lie, so a missing fact must stop the run.  "Would you be okay jumping on a
call with a customer?" is a STANCE: nothing can be looked up, because the only
person who owns the answer is the applicant.  Refusing it with
``manual_required`` was not caution - it threw away a question the applicant
had already answered ("yes to whatever the role needs") and stopped a finished
form on its last field.

So stance questions get their own intent.  Their answer is grounded in
``preferences`` (declared once, in profile.json), which keeps the rule the
engine lives by intact: an answer still comes from the applicant, never from
the model's imagination.

The veto list is the whole safety story.  Anything legal, financial,
demographic or documentary is NOT a stance even when it is phrased like one
("would you be willing to relocate" is fine; "are you comfortable disclosing
your salary history" is not).
"""
from __future__ import annotations

from .semantic_base import _contains_any, _text, normalize_text


#: Phrasings that ask what the applicant is prepared to do or prefers.
STANCE_MARKERS: tuple[str, ...] = (
    "would you be okay", "would you be ok", "are you okay with", "are you ok with",
    "are you comfortable", "would you be comfortable", "how comfortable",
    "are you willing", "would you be willing", "willing to",
    "are you open to", "would you be open", "open to",
    "would you consider", "do you mind", "would you mind",
    "are you happy to", "would you be happy",
    "do you prefer", "would you prefer", "what do you prefer",
    "your preference", "preferred way", "prefer to work",
    "how do you feel about", "are you able to work", "can you commit",
    "are you prepared to", "would you be ready", "are you ready to",
    "do you enjoy", "would you like to work",
    "rahat misiniz", "sorun olur mu", "olur mu", "ister misiniz",
    "istekli misiniz", "hazir misiniz", "tercih eder",
    "waere fuer sie", "sind sie bereit", "waeren sie bereit",
    "bent u bereid", "zou u bereid",
)

#: Topics whose answer is a checkable record, not an attitude. These keep the
#: strict path even when the sentence is worded as a willingness question.
STANCE_VETO: tuple[str, ...] = (
    "visa", "sponsor", "permit", "authoriz", "authoris", "right to work",
    "eligible to work", "citizen", "nationality", "passport", "residence",
    "criminal", "conviction", "felony", "offence", "offense",
    "background check", "drug test", "screening", "security clearance",
    "salary", "wage", "compensation", "pay expectation", "notice period",
    "degree", "diploma", "education", "gpa", "certification", "licence",
    "license", "years of experience", "how many years",
    "disability", "gender", "ethnic", "race", "veteran", "religion",
    "age", "date of birth", "marital",
    "consent", "gdpr", "privacy", "non-compete", "non compete",
    "reference", "referee", "notice", "resign",
)


def is_stance_question(label: str, context: str = "", options=None) -> bool:
    """Is this asking what the applicant is prepared to do, rather than a fact?

    Only the control's OWN label decides; context is read solely for the veto,
    so a legal paragraph next to a harmless question can block a stance answer
    but can never create one.
    """
    own = normalize_text(_text(label))
    if len(own) < 8:
        return False
    if _contains_any(own, STANCE_VETO):
        return False
    if _contains_any(normalize_text(_text(context))[:600], STANCE_VETO[:24]):
        return False
    if _contains_any(own, STANCE_MARKERS):
        return True
    # "X or Y?" with no marker verb: an either/or question about how the work
    # is done is still a stance question ("phone support or chat only?").
    return " or " in own and own.rstrip().endswith("?") and len(own) <= 240
