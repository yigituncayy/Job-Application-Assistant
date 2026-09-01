"""Decide whether a job advert is written in Turkish.

Both application engines need this and neither can import the other, so the
test lives here.

Accent counting alone does not work: German, French, Spanish and Portuguese
adverts are full of ö, ü and ç. The letters that are effectively Turkish-only
are ğ, ı and ş, and even those appear in stray brand names, so a decision also
requires ordinary Turkish function words to be present.
"""

from __future__ import annotations

import re

#: Letters essentially unique to Turkish among the languages these adverts use.
_TURKISH_LETTERS = "ğışĞİŞ"

#: Everyday Turkish words that a Turkish advert cannot avoid. Deliberately
#: function words and hiring boilerplate, not technology names.
_TURKISH_WORDS = (
    "ve", "ile", "için", "olarak", "veya", "gibi", "daha", "en az", "tercihen",
    "deneyim", "deneyimli", "bilgisi", "bilgi", "gereklidir", "aranıyor",
    "aranan", "nitelikler", "sorumluluklar", "görev", "görevler", "çalışma",
    "şirket", "şirketimiz", "ekibimize", "ekip", "yıl", "yılı", "adaylar",
    "aday", "başvuru", "iş", "işe", "alım", "pozisyon", "sahip", "yapabilen",
    "yetkinlik", "üniversite", "mezun", "askerlik", "sürücü", "belgesi",
    "esnek", "maaş", "yan haklar", "kariyer", "bünyemizde", "arıyoruz",
)

_WORD_RE = re.compile(r"[a-zçğıöşüâîû]+", re.I)


def turkish_score(text: str) -> tuple[int, int]:
    """Return (Turkish-only letters, Turkish function words) found in ``text``."""
    body = str(text or "")
    if not body.strip():
        return 0, 0
    low = body.casefold()
    letters = sum(low.count(ch) for ch in _TURKISH_LETTERS.casefold())
    words = set(_WORD_RE.findall(low))
    hits = sum(
        1 for token in _TURKISH_WORDS
        if (token in words) if " " not in token
    )
    hits += sum(1 for token in _TURKISH_WORDS if " " in token and token in low)
    return letters, hits


def is_turkish(text: str, *, minimum_length: int = 120) -> bool:
    """True when ``text`` reads as a Turkish advert.

    Short strings are refused outright: a title like "Sistem Uzmanı" is not
    enough evidence to switch the CV that gets submitted.
    """
    body = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(body) < minimum_length:
        return False
    letters, words = turkish_score(body)
    # Turkish-only letters plus real Turkish wording, or an overwhelming amount
    # of Turkish wording on its own (some adverts are typed without accents).
    return (letters >= 3 and words >= 3) or words >= 7
