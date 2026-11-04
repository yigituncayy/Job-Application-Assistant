"""Local message evidence: separate current requests from boilerplate/future steps.

No model or network access. Keep original sentences for a readable audit trail.
"""
from __future__ import annotations

import html
import re
import unicodedata

# Bumping this re-triages the mailbox instead of leaving half of it on rules
# that no longer exist. ordered-categories-v1: the 2026-10 rewrite (LinkedIn
# templates, RECEIVED/STATUS/INCOMPLETE/ACCOUNT/JOB_ALERT/NEWSLETTER).
RULES_VERSION = "ordered-categories-v2"


def normalized(text: str) -> str:
    text = text.casefold().replace("ı", "i").replace("’", "'")
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", text)
                            if not unicodedata.combining(c)).split())


FOOTER = re.compile(
    r"email client cannot display|to view this email|view (?:web|online) version|"
    r"privacy policy|datenschutzerklarung|daten ausschlie|"
    r"not the intended recipient|nicht der richtige adressat|"
    r"confidential and|rechtlich geschutzt|unerlaubte kopieren|"
    r"ensure email delivery|address book|safe sender|do not reply to this|"
    r"unsubscribe|registered trademarks|registered office", re.I)
#: A request with a "not" in it is the opposite of a request.
#:
#: "Please do not respond" parsed as please + (do not) + respond and became
#: a current request, which is how three pure acknowledgements -- ALTEN,
#: Husky, Marsh -- reached ISLEM GEREKIYOR 86 at the top of the report.
#: Every one of them was an automated receipt that says so in its own
#: first line.
NEGATED = re.compile(
    r"\b(?:do not|dont|does not|no need to|need not|never|nicht|kein[e]?|bitte nicht|niet|geen|nie\b|gerek yok|etmeyin|yanitlamayin|yapmayin|cevaplamayin)\b", re.I)
FUTURE = re.compile(
    r"\bif (?:your (?:application|qualifications|resume)|you (?:are|were)|you're|there is|you won't hear)|"
    r"\b(?:falls|sofern|wenn)\b.*(?:bewerbung|profil|geeignet|auswahl)|"
    r"\bwe will (?:contact|review|get back|let you know|invite|inform|notify)|"
    r"\bwill be (?:reviewing|evaluated)|\bwhether we will\b|"
    r"\bwir werden.*(?:bearbeiten|prufen|melden)|\bdu horst.*von uns", re.I)
REQUEST = re.compile(
    r"\b(?:please|kindly|could you|can you|we ask you to|you (?:must|need to))\s+"
    r"(?:\w+\s+){0,3}(?:complete|upload|provide|send|submit|confirm|verify|sign|reply|respond|choose|select|book|schedule|share)\b|"
    r"\b(?:start|complete|take) (?:your |the |this |a )?(?:ai interview|screening|assessment|test|questionnaire)\b|"
    r"\bplease (?:ensure|make sure)\b.{0,65}\b(?:uploaded|upload|create|created)\b|"
    r"\b(?:verify|confirm) your email\b|"
    r"\bbitte\b.{0,100}\b(?:senden|schicken|hochladen|ausfullen|bestatigen|antworten|mitteilen|vereinbaren)\b|"
    r"\b(?:senden|schicken|teilen) sie uns\b|"
    r"\b(?:sende|schicke|bestatige|beantworte)\b.{0,70}\b(?:uns|unterlagen|lebenslauf|termin|frage)\w*|"
    r"\blade\b.{0,80}\bhoch\b|\bfull(?:e)?\b.{0,80}\baus\b|"
    r"\bwir bitten (?:sie|dich)\b.{0,90}\b(?:senden|ausfullen|bestatigen|mitteilen)\b|"
    r"\b(?:lutfen|rica ediyoruz)\b.{0,100}\b(?:gonder|yukle|doldur|onayla|bildir|tamamla)\w*\b|"
    r"\b(?:graag|gelieve)\b(?! bevestigen wij).{0,80}\b(?:sturen|invullen|bevestigen|antwoorden)\b|"
    r"\bcomplete the form\b|\bfill out the (?:following )?form\b|\b(?:click|use) the (?:following )?link and fill\b|"
    r"\b(?:we|i) (?:still )?(?:need|require) (?:the following|some (?:more|additional)|additional|more|further)\b|"
    r"\b(?:wir )?ben(?:o|oe)tigen (?:noch|weitere|von ihnen|von dir|folgende)\b|\bfehlende unterlagen\b|"
    r"\b(?:avremmo|abbiamo) (?:necessita|bisogno) di\b|\bnecesitamos (?:que|algunos|mas)\b|"
    r"\bnous avons besoin de\b|\bwe hebben nog\b.{0,50}\bnodig\b|\beksik (?:belge|evrak)\b|\bihtiyacimiz var\b", re.I)


#: Characters that render as nothing. Marketing and ATS templates pad their
#: preheaders with thousands of them, and one inside a word breaks every
#: vocabulary ("\u200c\u200cIT Systems").
_INVISIBLE = re.compile("[\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
#: A stylesheet that leaked into a text part: "ul, ol { margin: 0px !important }".
_CSS_RULE = re.compile(r"[\w#.,:\s*>-]{0,80}\{[^{}]{0,400}:[^{}]{0,400}\}")
#: What the applicant typed into the form, sent back as a copy (Workable). Its
#: questions and answers are not the firm talking to anybody.
_APPLICATION_COPY = re.compile(
    r"(?:here(?:'|\u2019)?s|here is|below is) a copy of your application.*|"
    r"(?:nachfolgend|anbei) (?:eine|die) kopie (?:ihrer|deiner) (?:bewerbung|angaben).*", re.I | re.S)


def clean_body(body: str) -> str:
    """The text a person would see. Idempotent, safe to call twice.

    Measured on 8258 real mails: text parts arrive with HTML entities left in
    ("f&uuml;r", "Yigit&nbsp;Tuncay"), invisible padding and CSS, and each of
    those silently defeats a vocabulary written for the visible words.
    """
    if not body:
        return ""
    text = html.unescape(html.unescape(body)) if "&" in body else body
    text = text.replace("\u00a0", " ")
    text = _INVISIBLE.sub("", text)
    text = _CSS_RULE.sub(" ", text)
    text = _APPLICATION_COPY.sub("", text)
    return text


#: Where the quoted history of a reply starts. Everything below it was written
#: earlier, often by the applicant: "Could you move it to Wednesday 4 November?"
#: in a quote made the date of a rescheduled interview the wrong one.
_QUOTE_START = re.compile(
    r"^\s*(?:>(?![>=-]{2})|-{2,}\s*(?:original message|urspr\u00fcngliche nachricht|forwarded message)|"
    r"on\s[\s\S]{5,160}?\swrote:|am\s[\s\S]{5,160}?\sschrieb\s[\s\S]{0,80}?:|le\s.{5,120}\sa\s\u00e9crit\s?:|"
    r"el\s.{5,120}\sescribi\u00f3:|.{5,120}\starihinde\s.{0,80}yazd\u0131:|"
    r"op\s.{5,120}\sschreef\s.{0,80}:|(?:from|von|van|de|kimden):\s.{3,160}$(?=\s*^\s*(?:sent|gesendet|date|datum|verzonden|envoy\u00e9|tarih|to|an):))",
    re.I | re.M)


def without_quote(body: str) -> str:
    """The part of a reply its sender wrote now. A body that is nothing but a
    quote is kept whole, so nothing is ever classified from an empty string."""
    match = _QUOTE_START.search(body or "")
    if not match or not (body or "")[:match.start()].strip():
        return body or ""
    return body[:match.start()].rstrip()


#: "Did you send a Word file? Send it again as a PDF." The question is the
#: condition, so the instruction after it is not addressed to everybody.
_CONDITION_ASKED = re.compile(
    r"^\W*(?:haben sie|hast du|did you|have you|heeft u|heb je)\b.*\?$")


def sentences(body: str) -> list[str]:
    # Remove URLs, not the surrounding instruction or the linked button text.
    text = re.sub(r"https?://\S+", "", body)
    # Plain-text mail is hard-wrapped at ~76 columns, so a line break is not a
    # sentence break: "den Auswahlprozess mit anderen\nBewerbern fortzusetzen"
    # split into two halves and neither half was a rejection. A single break
    # after an unfinished line joins; a blank line or ended sentence splits.
    # Only a long line is a wrapped one; "Dear Yigit" on its own stays apart.
    lines = text.splitlines()
    joined: list[str] = []
    for line in lines:
        stripped = line.strip()
        previous = joined[-1] if joined else ""
        if (
            stripped and previous
            and len(previous) >= 45
            and previous[-1:] not in ".!?:;"
            and (stripped[:1].isalnum() or stripped[:1] in "(\"'")
        ):
            joined[-1] = previous + " " + stripped
        else:
            joined.append(stripped)
    text = "\n".join(joined)
    # "as we can.In the meantime, ..." has no space after the stop: templates
    # lose it when their paragraphs are flattened, and the whole mail then read
    # as one sentence, conditional from end to end. Lowercase before the stop
    # and a capital after it never happens inside a domain or an abbreviation.
    text = re.sub(r"(?<=[a-z\u00e0-\u024f)])([.!?])(?=[A-Z\u00c0-\u017f])", r"\1\n", text)
    return [" ".join(s.split()) for s in re.split(r"(?<=[.!?])\s+|[\r\n]+", text) if s.strip()]


def evidence(body: str) -> tuple[str, list[str], list[str]]:
    active, requests, future = [], [], []
    previous = ""
    for sentence in sentences(body):
        folded = normalized(sentence)
        conditioned, previous = bool(_CONDITION_ASKED.search(previous)), folded
        if FOOTER.search(folded):
            continue
        if FUTURE.search(folded) and not REQUEST.search(folded):
            future.append(sentence)
            continue
        active.append(sentence)
        match = REQUEST.search(folded)
        # The negation is looked for inside the MATCH, not the sentence: a
        # real instruction often sits beside an unrelated "not" ("please
        # upload your CV, the file must not exceed 5 MB").
        # "We will contact you if we need additional information" is a promise.
        promised = match and re.search(r"\bif we\b", folded[:match.end()])
        if match and not conditioned and not promised and not NEGATED.search(match.group(0)):
            requests.append(sentence)
    return "\n".join(active), requests, future
