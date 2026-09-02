from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable


def _norm(value: str) -> str:
    value = str(value or '').casefold()
    value = value.replace('&', ' and ')
    value = re.sub(r'[^a-z0-9+.#]+', ' ', value)
    return re.sub(r'\s+', ' ', value).strip()


@dataclass(slots=True)
class MatchDecision:
    accepted: bool
    score: int
    reason: str


# Strong title families. These are intentionally narrower than the search API
# because Shortlist search is recall-oriented and can return unrelated jobs for
# broad keyword queries.
_TITLE_RULES: tuple[tuple[re.Pattern[str], int, str], ...] = (
    (re.compile(r'\b(?:linux\s+)?systems?\s+administrator\b', re.I), 100, 'system administrator'),
    (re.compile(r'\bit\s+administrator\b', re.I), 94, 'it administrator'),
    (re.compile(r'\bnetwork\s+administrator\b', re.I), 100, 'network administrator'),
    (re.compile(r'\bnetwork(?:ing)?\s+(?:systems?\s+)?engineer\b', re.I), 96, 'network engineer'),
    (re.compile(r'\binfrastructure\s+engineer\b', re.I), 96, 'infrastructure engineer'),
    (re.compile(r'\bit\s+infrastructure\b', re.I), 92, 'it infrastructure'),
    (re.compile(r'\bsystems?\s+engineer\b', re.I), 92, 'systems engineer'),
    (re.compile(r'\bcloud\s+support\s+engineer\b', re.I), 96, 'cloud support'),
    (re.compile(r'\btechnical\s+support\s+engineer\b', re.I), 92, 'technical support engineer'),
    (re.compile(r'\bit\s+support\s+engineer\b', re.I), 90, 'it support engineer'),
    (re.compile(r'\bfield\s+support(?:\s+engineer|\s+technician)?\b', re.I), 82, 'field support'),
    (re.compile(r'\bservice\s+desk\b|\bhelp\s*desk\b', re.I), 80, 'service desk'),
    (re.compile(r'\bmicrosoft\s*365\s+administrator\b|\bm365\s+administrator\b', re.I), 98, 'm365 administrator'),
    (re.compile(r'\bazure\s+administrator\b', re.I), 98, 'azure administrator'),
    (re.compile(r'\bsoc\s+analyst\b|\bsecurity\s+operations\s+(?:center\s+)?analyst\b', re.I), 95, 'soc analyst'),
    (re.compile(r'\bcyber\s*security\s+analyst\b|\bsecurity\s+analyst\b', re.I), 82, 'security analyst'),
    (re.compile(r'\bnoc\s+engineer\b|\bnetwork\s+operations\s+(?:center\s+)?engineer\b', re.I), 86, 'noc engineer'),
    (re.compile(r'\bdata\s+cent(?:er|re)\s+(?:technician|operations|engineer)\b', re.I), 82, 'data center'),
    (re.compile(r'\bcritical\s+operations\s+technician\b', re.I), 78, 'critical operations'),
    (re.compile(r'\bit\s+specialist\b', re.I), 76, 'it specialist'),
    (re.compile(r'\bsupport\s+and\s+deployment\s+specialist\b', re.I), 68, 'support/deployment'),
    # North American titles for the same work. "Desktop Support Technician"
    # and "IT Support Specialist" are the standard American postings for this
    # profile and matched nothing at all, so each one scored 0 and was
    # rejected before a human ever saw it.
    (re.compile(r'\bdesktop\s+support\b', re.I), 84, 'desktop support'),
    (re.compile(r'\b(?:it|technical|technology)\s+support\s+(?:specialist|analyst|technician)\b', re.I), 86, 'it support specialist'),
    (re.compile(r'\bsystems?\s+support\s+(?:specialist|analyst|technician|engineer)\b', re.I), 84, 'systems support'),
    (re.compile(r'\b(?:it|information\s+technology)\s+technician\b', re.I), 78, 'it technician'),
    (re.compile(r'\bend\s*user\s+(?:support|computing|services)\b', re.I), 78, 'end user support'),
    (re.compile(r'\bit\s+operations\s+(?:technician|specialist|analyst|engineer)\b', re.I), 82, 'it operations'),
)

_HARD_SENIORITY = re.compile(
    r'\b(?:senior|sr\.?|lead|principal|staff|manager|director|head|architect|chief|vp|vice\s+president)\b',
    re.I,
)

_HARD_UNRELATED = re.compile(
    r'\b(?:sales|marketing|account\s+executive|business\s+development|product\s+owner|product\s+manager|'
    r'project\s+manager|program\s+manager|logistics|coordinator|client\s+advisor|customer\s+success|'
    r'data\s+scientist|data\s+analyst|software\s+developer|frontend|front\s*end|backend|back\s*end|'
    r'golang|java\s+developer|\.net\s+developer|electrical|mechanical|civil|controls\s+project|'
    r'sap\s+(?:consultant|integration|developer)|finance|hr|human\s+resources|recruiter)\b',
    re.I,
)

_HARD_HARDWARE = re.compile(r'\b(?:hardware|hw)\b', re.I)
_LANGUAGE_TITLE = re.compile(r'\b(?:french|german|dutch|spanish|italian|polish)\s+(?:speaking|required)\b', re.I)

_COUNTRY_WORDS = {
    'Germany': ('germany', 'deutschland'),
    'Netherlands': ('netherlands', 'nederland'),
    'Belgium': ('belgium', 'belgie', 'belgië', 'belgique'),
    'Austria': ('austria', 'österreich', 'osterreich'),
    'Ireland': ('ireland',),
    'Portugal': ('portugal',),
    'Spain': ('spain', 'españa', 'espana'),
    'Czech Republic': ('czech republic', 'czechia'),
    'Poland': ('poland', 'polska'),
    'Denmark': ('denmark', 'danmark'),
    'Sweden': ('sweden', 'sverige'),
    'Finland': ('finland', 'suomi'),
    'Norway': ('norway', 'norge'),
    'Estonia': ('estonia', 'eesti'),
    'Latvia': ('latvia', 'latvija'),
    'Lithuania': ('lithuania', 'lietuva'),
    'United Kingdom': ('united kingdom', 'uk', 'great britain'),
    'Türkiye': ('turkiye', 'türkiye', 'turkey'),
    'United States': ('united states', 'usa'),
    'Canada': ('canada',),
    'France': ('france',),
    'Italy': ('italy', 'italia'),
    'Switzerland': ('switzerland', 'schweiz', 'suisse', 'svizzera'),
}


def _explicit_country(location: str) -> str:
    n = _norm(location)
    if not n:
        return ''
    for country, aliases in _COUNTRY_WORDS.items():
        if any(re.search(rf'\b{re.escape(_norm(alias))}\b', n) for alias in aliases):
            return country
    return ''


def location_matches(job_location: str, requested_location: str) -> bool:
    requested = str(requested_location or '').strip()
    if not requested or _norm(requested) in {'remote', 'anywhere'}:
        return True
    job_country = _explicit_country(job_location)
    requested_country = _explicit_country(requested) or requested
    # If the result states a different explicit country, reject it. If it only
    # states a city/region, trust Shortlist's country filter.
    if job_country and _norm(job_country) != _norm(requested_country):
        return False
    return True


def evaluate_job(
    *,
    title: str,
    location: str,
    requested_location: str,
    source_query: str = '',
    snippet: str = '',
    min_score: int = 72,
) -> MatchDecision:
    title_text = str(title or '').strip()
    if not title_text:
        return MatchDecision(False, 0, 'başlık yok')

    if not location_matches(location, requested_location):
        return MatchDecision(False, 0, f'lokasyon uyuşmuyor: {location}')

    if _HARD_SENIORITY.search(title_text):
        return MatchDecision(False, 5, 'senior/lead/manager/architect seviye')
    if _LANGUAGE_TITLE.search(title_text):
        return MatchDecision(False, 10, 'başlıkta zorunlu yerel dil sinyali')
    if _HARD_UNRELATED.search(title_text):
        return MatchDecision(False, 5, 'hedef dışı rol ailesi')

    best_score = 0
    best_reason = 'zayıf başlık eşleşmesi'
    for pattern, score, reason in _TITLE_RULES:
        if pattern.search(title_text):
            if score > best_score:
                best_score = score
                best_reason = reason

    ntitle = _norm(title_text)
    nquery = _norm(source_query)
    if nquery:
        q_tokens = {t for t in nquery.split() if len(t) > 2 and t not in {'and', 'the'}}
        t_tokens = set(ntitle.split())
        overlap = len(q_tokens & t_tokens)
        best_score += min(8, overlap * 2)

    # Hardware-only system roles are not the target unless networking/support
    # wording also exists.
    if _HARD_HARDWARE.search(title_text) and not re.search(r'network|support|infrastructure', title_text, re.I):
        best_score -= 35
        best_reason += '; hardware ağırlıklı'

    # A tiny snippet bonus is allowed only when it contains our infra stack.
    nsnippet = _norm(snippet)
    infra_hits = sum(
        token in nsnippet
        for token in (
            'active directory', 'windows server', 'microsoft 365', 'azure', 'vmware',
            'proxmox', 'network', 'firewall', 'linux', 'infrastructure', 'soc', 'siem',
        )
    )
    best_score += min(8, infra_hits * 2)

    accepted = best_score >= int(min_score)
    return MatchDecision(accepted, max(0, min(100, best_score)), best_reason)


def unique_jobs_by_url(jobs: Iterable[object]) -> list[object]:
    seen: set[str] = set()
    out: list[object] = []
    for job in jobs:
        url = str(getattr(job, 'url', '') or '')
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(job)
    return out
