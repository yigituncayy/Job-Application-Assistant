"""Local message evidence: separate current requests from boilerplate/future steps.

No model or network access. Keep original sentences for a readable audit trail.
"""
from __future__ import annotations

import re
import unicodedata

# v4: job-relatedness gate + outcome. Every stored verdict predates both,
# so bumping this re-triages the mailbox instead of leaving half of it on
# rules that no longer exist.
RULES_VERSION = "credentials-first-v7"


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
FUTURE = re.compile(
    r"\bif (?:your (?:application|qualifications|resume)|you (?:are|were)|you're|there is|you won't hear)|"
    r"\b(?:falls|sofern|wenn)\b.*(?:bewerbung|profil|geeignet|auswahl)|"
    r"\bwe will (?:contact|review|get back)|\bwill be (?:reviewing|evaluated)|"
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
        if REQUEST.search(folded):
            requests.append(sentence)
    return "\n".join(active), requests, future
