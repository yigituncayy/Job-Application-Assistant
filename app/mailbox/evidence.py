"""Local message evidence: separate current requests from boilerplate/future steps.

No model or network access. Keep original sentences for a readable audit trail.
"""
from __future__ import annotations

import re
import unicodedata

# Bumping this re-triages the mailbox instead of leaving half of it on rules
# that no longer exist. ordered-categories-v1: the 2026-10 rewrite (LinkedIn
# templates, RECEIVED/STATUS/INCOMPLETE/ACCOUNT/JOB_ALERT/NEWSLETTER).
RULES_VERSION = "ordered-categories-v1"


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
    r"(?:\w+\s+){0,3}(?:complete|upload|provide|send|submit|confirm|verify|sign|reply|respond|choose|select|book|schedule)\b|"
    r"\b(?:start|complete|take) (?:your |the |this |a )?(?:ai interview|screening|assessment|test|questionnaire)\b|"
    r"\bplease (?:ensure|make sure)\b.{0,65}\b(?:uploaded|upload|create|created)\b|"
    r"\b(?:verify|confirm) your email\b|"
    r"\bbitte\b.{0,100}\b(?:senden|schicken|hochladen|ausfullen|bestatigen|antworten|mitteilen|vereinbaren)\b|"
    r"\b(?:senden|schicken|teilen) sie uns\b|"
    r"\b(?:sende|schicke|bestatige|beantworte)\b.{0,70}\b(?:uns|unterlagen|lebenslauf|termin|frage)\w*|"
    r"\blade\b.{0,80}\bhoch\b|\bfull(?:e)?\b.{0,80}\baus\b|"
    r"\bwir bitten (?:sie|dich)\b.{0,90}\b(?:senden|ausfullen|bestatigen|mitteilen)\b|"
    r"\b(?:lutfen|rica ediyoruz)\b.{0,100}\b(?:gonder|yukle|doldur|onayla|bildir|tamamla)\w*\b|"
    r"\b(?:graag|gelieve)\b.{0,80}\b(?:sturen|invullen|bevestigen|antwoorden)\b", re.I)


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
    return [" ".join(s.split()) for s in re.split(r"(?<=[.!?])\s+|[\r\n]+", text) if s.strip()]


def evidence(body: str) -> tuple[str, list[str], list[str]]:
    active, requests, future = [], [], []
    for sentence in sentences(body):
        folded = normalized(sentence)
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
        if match and not NEGATED.search(match.group(0)):
            requests.append(sentence)
    return "\n".join(active), requests, future
