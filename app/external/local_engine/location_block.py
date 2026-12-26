"""Coğrafi olarak kapalı başvuru sayfasını tanı ve ilanı kalıcı olarak düşür.

NEDEN VAR: bazı işverenler ilanı değil BAŞVURUYU coğrafi olarak kilitliyor.
LinkedIn ilanı listelemeye ve Apply bağlantısını vermeye devam ediyor; ATS ise
"Sorry, this job is not available in your location." diyor. Bu sayfada
doldurulacak alan, basılacak CTA veya kurtarılacak bir şey yok — motor iki tur
generic recovery yakıyor, sonra da hiçbir şey yapamayacak bir insanı bekleyen
manual checkpoint'te duruyordu (ölçülen vaka: jobg8.com/403.aspx).

Metin her sayfada kocaman değil: bazen tek satırlık küçük bir uyarı, bazen
sadece iframe içinde, bazen çıplak bir 403 sayfası. Bu yüzden eşleşme
`rendered_body_text` üzerinden yapılır (görünen metin; `display:none` dalı ve
script kaynağı dahil değil) ve her frame ayrı taranır — punto önemli değil,
görünür olması yeterli.

YANLIŞ POZİTİFE KARŞI: kalıp her zaman okuyucunun KENDİ konumuna hitap eden
iyelik biçimini ister ("your location", "votre pays", "ulkenizde"). Bir ilan
metni "Türkiye'de açık değil" yazar; "senin konumunda açık değil" yazmaz —
onu yalnızca coğrafi duvar yazar. `dead_end` kolu ise ayrıca sayfanın kısa
olmasını şart koşar ve sadece motor zaten çıkışsız kaldığında sorulur.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from playwright.sync_api import Page

from .dom_utils import iter_scopes, rendered_body_text
from .utils import normalize_text
from ... import obs

#: `_run_one` bu durumu yazar, LinkedIn tarayıcısı da kartın X'ine basmak için
#: bunu okur. Terminal bir durumdur: konum değişmediği sürece bu ilan bir daha
#: denenmez.
LOCATION_BLOCK_STATUS = "LOCAL_LOCATION_BLOCKED"

# Kalıplar `normalize_text` çıktısına göre yazılmıştır: küçük harf, aksan
# düşmüş, kesme işareti boşluğa dönmüş ("n'est" -> "n est"). Bu yüzden hepsi
# ASCII'dir ve İngilizce dışı diller de aksansız yazılır.
_GAP = r"(?:\s+[a-z0-9.-]+){0,6}?\s+"

_DENIAL = (
    r"(?:"
    r"not\s+(?:currently\s+|presently\s+|yet\s+)?"
    r"(?:available|open|offered|accepting|accepted|accessible|supported|eligible|visible)"
    r"|no\s+longer\s+(?:available|accepting|open)"
    r"|unavailable"
    r"|unable\s+to\s+(?:accept|process|consider|offer)"
    r"|do(?:es)?\s+not\s+(?:accept|allow|support)"
    r"|don\s+t\s+(?:accept|allow|support)"
    r"|cannot\s+(?:accept|apply|be\s+accessed|be\s+viewed|be\s+completed)"
    r"|can\s+t\s+(?:accept|apply)"
    r"|(?:is\s+|are\s+)?(?:restricted|blocked|prohibited|not\s+permitted|not\s+allowed)"
    r")"
)

# İyelik şart: okuyucunun kendi konumu. "not available in Germany" bir ilan
# cümlesidir ve buraya girmez.
_PLACE = (
    r"(?:your|this)\s+"
    r"(?:current\s+|present\s+|detected\s+|selected\s+|geographic(?:al)?\s+)?"
    r"(?:location|country|region|area|territory|jurisdiction|geography|locale)"
)

_EXPLICIT_RULES = tuple(
    re.compile(pattern)
    for pattern in (
        # "sorry this job is not available in your location"
        _DENIAL + _GAP + _PLACE,
        # "applications from your country are not accepted"
        # "your location is not supported"
        _PLACE + _GAP + _DENIAL,
        # Doğrudan coğrafi kilit sözcükleri.
        r"\bgeo[- ]?(?:block(?:ed|ing)?|restrict(?:ed|ion)s?|fenc(?:ed|ing))\b",
        r"\bnot\s+available\s+in\s+your\b",
        r"\bwe\s+do\s+not\s+(?:hire|recruit|operate)\s+in\s+your\b",
        # Türkçe
        r"(?:bulundugunuz\s+(?:konumda|ulkede|bolgede)|konumunuzda|ulkenizde|bolgenizde)"
        + _GAP
        + r"(?:mevcut\s+degil|kullanilamaz|erisilemez|acik\s+degil|yayinda\s+degil)",
        # Almanca: "in Ihrer Region nicht verfügbar"
        r"(?:ihrer\s+region|ihrem\s+land|ihrem\s+standort|ihrer\s+gegend)"
        + _GAP
        + r"nicht\s+(?:verfugbar|verfuegbar|zuganglich|moglich)",
        # Fransızca: "n'est pas disponible dans votre pays"
        r"n\s+est\s+(?:pas|plus)\s+disponible"
        + _GAP
        + r"votre\s+(?:pays|region|zone|localisation|situation\s+geographique)",
        # İspanyolca / Portekizce
        r"no\s+(?:esta|se\s+encuentra)\s+disponible"
        + _GAP
        + r"(?:tu|su)\s+(?:pais|region|ubicacion|zona)",
        r"nao\s+(?:esta|se\s+encontra)\s+disponivel"
        + _GAP
        + r"(?:no\s+)?(?:seu|sua)\s+(?:pais|regiao|localizacao)",
        # İtalyanca
        r"non\s+e\s+(?:piu\s+)?disponibile"
        + _GAP
        + r"(?:tuo\s+paese|tua\s+regione|tua\s+zona|tua\s+posizione)",
        # Felemenkçe
        r"niet\s+beschikbaar" + _GAP + r"(?:jouw|uw)\s+(?:land|regio|locatie)",
        # A KNOCKOUT QUESTION CLOSES THE FORM. Teamtailor (bridge351): "Are
        # you currently located in Portugal?" -> No, then "You have to meet
        # these requirements to be able to apply"; the consent box went dead
        # and the run looped on it. The truthful answer ends the application.
        r"\byou\s+(?:have|need)\s+to\s+meet\s+(?:these|the|all\s+(?:the\s+)?)?\s*requirements?\s+to\s+(?:be\s+able\s+to\s+)?apply\b",
        r"\byou\s+do\s+not\s+meet\s+(?:the|these|our)\s+(?:minimum\s+|basic\s+)?requirements?\b",
        # A RESIDENCE-ONLY NOTICE ON VISIT. Madison (2026-10-08): "You're
        # visiting from a foreign country. We can only assist candidates with
        # residence in Belgium." -- the page has no apply path at all.
        r"\byou\s+re\s+visiting\s+from\s+a\s+foreign\s+country\b",
        r"\bwe\s+can\s+only\s+assist\s+candidates\s+with\s+(?:a\s+)?residen(?:ce|cy)\s+in\b",
        # A REMOTE ROLE BOUND TO ITS OWN COUNTRY. Langford Staffing (x2,
        # 2026-11-07): "candidates must be located in the same country, city,
        # or region where the job is posted ... Please only apply if you are
        # based in the location listed on this job posting. Remote does not
        # mean the position is open worldwide." The run fought the Province box.
        r"\bplease\s+only\s+apply\s+if\s+you\s+(?:are|live|reside)\s+(?:currently\s+)?(?:based|located|living|residing)?\s*in\s+the\s+(?:location|country|region|city)\b",
        # THE EMPLOYER'S FIREWALL ANSWERED, NOT THE SITE (TCS, 2026-12-26): "Your
        # request is blocked by ... Security Policy", F5's "The requested URL was
        # rejected". Nothing to press, and it is not worked around.
        r"\byour\s+request\s+(?:is|was|has\s+been)\s+blocked\s+by\b|\brequested\s+url\s+was\s+rejected\b",
        r"\bremote\s+does\s+not\s+mean\s+(?:the\s+)?(?:position|role|job)\s+is\s+open\s+(?:worldwide|globally|to\s+all\s+countries)\b",
        r"\bcandidates\s+must\s+be\s+(?:located|based|residing|resident)\s+in\s+the\s+same\s+(?:country|city|region)\s*(?:,\s*(?:city|region)\s*)?(?:,?\s*or\s+(?:region|city))?\s+where\s+the\s+(?:job|position|role)\s+is\s+(?:posted|based|located)\b",
    )
)

#: Çıkışsız sayfa: kısa gövde + erişim reddi. Yalnızca motor zaten hiçbir giriş
#: bulamamışken sorulur, çünkü tek başına bir bot duvarı da olabilir.
_DEAD_END_RE = re.compile(
    r"(?:\b403\b|\bforbidden\b|access\s+denied|denied\s+access|not\s+authori[sz]ed"
    r"|country\s+(?:is\s+)?(?:not\s+supported|blocked|restricted)"
    r"|content\s+is\s+not\s+available)"
)
_DEAD_END_URL_RE = re.compile(
    r"(?:/403(?:\.[a-z]+)?\b|access[-_]?denied|geo[-_]?block|not[-_]?available"
    r"|unavailable|forbidden)",
    re.I,
)
#: Bir hata sayfası bu kadar uzun olmaz; bu sınırın üstü gerçek içeriktir.
_DEAD_END_MAX_CHARS = 600


@dataclass(frozen=True, slots=True)
class LocationBlock:
    """Sayfanın kendi cümlesiyle kanıtlanmış coğrafi ret."""

    kind: str  # "explicit" | "dead_end"
    phrase: str
    url: str

    @property
    def reason(self) -> str:
        return f"location blocked ({self.kind}): {self.phrase}"[:300]


#: Coğrafi duvar kendi satırıdır ("Sorry, this job is not available in your
#: location."). Eşleşme bütün gövdede değil SATIRDA aranır ve satır kısa
#: olmalıdır: yan hak paragrafının içinde geçen "not available in your area"
#: gibi bir cümle böylece ilanı düşüremez.
_MAX_NOTICE_CHARS = 260


def _explicit_hit(raw: str) -> str:
    """Reddi ilan eden satırı sayfanın kendi yazımıyla döndür, yoksa ""."""
    # A notice is often one paragraph of several sentences: Pauwels' "Thank you
    # for your interest. Unfortunately, job applications are not available in
    # your region. To ensure ..." is 330 characters on one line and was never
    # read; "Apply now" was pressed three times. Each sentence is a line.
    # A sentence cut out of a longer line must be ABOUT applying, or a benefits
    # paragraph ("childcare not available in your area") would end the job.
    job_words = re.compile(r"\b(?:job|jobs|position|role|vacanc\w*|opening|application|applications|apply|applying|candidat\w*|bewerbung\w*|candidature|solicitud\w*|sollicitatie\w*)\b")
    pieces = []
    for line in raw.splitlines():
        parts = re.split(r"(?<=[.!?])\s+", line)
        pieces.append((line, False))
        if len(parts) > 1:
            pieces.extend((part, True) for part in parts)
    for line, cut in pieces:
        line = line.strip()
        if not line:
            continue
        normalized = normalize_text(line)
        if cut and not job_words.search(normalized):
            continue
        if not normalized or len(normalized) > _MAX_NOTICE_CHARS:
            continue
        if any(rule.search(normalized) for rule in _EXPLICIT_RULES):
            return line[:200]
    return ""


def _dead_end_hit(raw: str, url: str) -> str:
    normalized = normalize_text(raw)
    if len(normalized) > _DEAD_END_MAX_CHARS:
        return ""
    # SUCCESSFACTORS' "not authorized to access the functionality" is a deep
    # apply link opened without a session, not a region block: Swiss Re and
    # RINA were filed LOCATION_BLOCKED for good (2026-11-12). The supervisor
    # opens the posting's job_listing page instead.
    if re.search(r"(?i)successfactors\.|sapsf\.", url or "") and "not authorized to access the functionality" in normalized:
        return ""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    for line in lines:
        if _DEAD_END_RE.search(normalize_text(line)):
            return line[:200]
    # Gövde neredeyse boş ama adres zaten reddi söylüyor (403.aspx gibi).
    if len(normalized) <= 120 and _DEAD_END_URL_RE.search(url or ""):
        return (lines or [url])[0][:200]
    return ""


def detect_location_block(page: Page, *, allow_dead_end: bool = False) -> LocationBlock | None:
    """Sayfa başvuranın konumunu reddediyorsa kanıtı döndür, yoksa ``None``.

    ``allow_dead_end`` yalnızca motor formu da girişi de bulamadığında açılır:
    o noktada kısa bir 403 sayfası kurtarılabilir bir durum değildir.
    """
    scopes = iter_scopes(page)
    title = ""
    try:
        title = str(page.title() or "")
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "detect_location_block")

    for index, scope in enumerate(scopes):
        raw = rendered_body_text(scope)
        if index == 0 and title:
            raw = f"{title}\n{raw}"
        if not raw.strip():
            continue
        scope_url = str(getattr(scope, "url", "") or "")
        phrase = _explicit_hit(raw)
        kind = "explicit"
        if not phrase and allow_dead_end:
            phrase = _dead_end_hit(raw, scope_url)
            kind = "dead_end"
        if phrase:
            return LocationBlock(kind=kind, phrase=phrase, url=scope_url[:200])
    return None
