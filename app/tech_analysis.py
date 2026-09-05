"""What the market asks for, and where the applicant's gaps are.

Every application leaves evidence behind: the advert text, the questions the
employer asked, the job title, the country.  This module reads that evidence
out of the existing databases and turns it into a ranked answer to one
question - which technologies should be learned next.

Extraction is dictionary-based on purpose.  A language model would cost tokens
per advert and give a different answer on every run; a curated alias table is
free, deterministic, and easy to correct when it gets something wrong.  A
table can never know every technology, so :func:`mine_unknown_terms` reports
the terms adverts keep using that the table has no entry for - the dictionary
grows out of its own blind spots instead of out of guesswork.

Where a technology is named matters as much as whether it is.  Each advert is
cut into requirement, nice-to-have and boilerplate sections first, so a "must
have Kubernetes" outweighs a "Kubernetes is a plus", and a benefits paragraph
counts for nothing at all.
"""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_LINKEDIN_DB = _ROOT / "data" / "linkedin_apply.db"
_EXTERNAL_DB = _ROOT / "data" / "external_local_memory.db"
#: The external engine's own job table. Advert bodies land in
#: linkedin_apply.db.job_descriptions whichever engine captured them, but only
#: the Easy Apply engine also writes to that database's ``jobs`` table. 128 of
#: 206 captured adverts therefore had no title and no company at all, which
#: sent two thirds of them into the "Other" family and made the per-role view
#: useless. Every one of those 128 is described here.
_TRACKING_DB = _ROOT / "data" / "external_apply.db"
_PROFILE = _ROOT / "app" / "external" / "profile.json"

#: The vocabulary lives in its own module so it can be edited - and extended
#: from the GUI - without touching the analysis.  ``TECHNOLOGIES`` is kept as a
#: name here because the rest of the project already imports it.
from app.tech_dictionary import (  # noqa: E402
    CATEGORIES,
    CATEGORY_LABELS,
    BODY_MARKER_SCORE,
    BODY_MARKER_WEIGHT,
    JOB_FAMILIES,
    LANGUAGES,
    SENIORITY,
    ignored_terms,
    reset_cache as _reset_dictionary_cache,
    technologies,
)

TECHNOLOGIES = technologies()

_PROFICIENCY = re.compile(
    r"\b(fluent|fluency|native|proficien|advanced|intermediate|bilingual|"
    r"spoken|written|speak|level|command of|knowledge of|mother tongue|"
    r"[abc][12]\b|anyanyelvi|besz[eé]lsz|nyelv|livello|madrelingua|conoscenza|"
    r"nivel|n[ií]vel|dom[ií]nio|kenntnisse|verhandlungssicher|"
    r"seviye|seviyesinde|bilgisi|hakimiyet)",
    re.I,
)


def reload_dictionary() -> None:
    """Pick up a dictionary the GUI has just written to."""
    global TECHNOLOGIES, _PATTERNS, _ALIAS_WORDS, _ANCHOR_INDEX
    _reset_dictionary_cache()
    TECHNOLOGIES = technologies()
    _PATTERNS = None
    _ANCHOR_INDEX = None  # derived from _PATTERNS, so it dies with it
    _ALIAS_WORDS = None


#: A heading opens a section; every line until the next heading inherits it.
#: The weight decides how much a technology named there is worth.
_SECTION_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Checked first: "nice to have" also contains the word "have".
    ("optional", (
        "nice to have", "nice-to-have", "good to have", "would be a plus",
        "is a plus", "preferred qualification", "preferred skills", "bonus",
        "desirable", "advantageous", "advantage if", "considered a plus",
        "előny", "elony", "tercihen", "artı olarak", "avantaj", "gradito",
        "graditi", "costituisce titolo", "wünschenswert", "von vorteil",
        "opcional", "valorizamos", "ser[aá] valorizado", "atout",
    )),
    ("noise", (
        "what we offer", "we offer", "what's in it for you", "whats in it for you",
        "benefit", "perks", "why join", "why work", "why choose", "about us",
        "about the company", "about our company", "our story", "who is ",
        "compensation", "salary", "next step", "interested\\?", "apply now",
        "how to apply", "equal opportunit", "diversity", "our values",
        "cosa offriamo", "perché scegliere", "retribuzione", "qual è il prossimo",
        "amiért érdemes", "rólunk", "wir bieten", "über uns", "unser angebot",
        "ne sunuyoruz", "biz kimiz", "hakkımızda", "şirket hakkında",
        "o que oferecemos", "sobre nós", "lo que ofrecemos", "sobre nosotros",
    )),
    ("required", (
        "requirement", "requisit", "qualification", "what we are looking for",
        "what we're looking for", "what we’re looking for", "who are we looking for",
        "what you offer", "what you bring", "what you'll bring", "your profile",
        "about you", "ideal candidate", "must have", "must-have", "we expect",
        "you have", "hard skills", "technical skills", "skill tecniche",
        "competenze", "to be successful", "desired experience", "key skills",
        "your skills", "your experience", "responsibilit", "what you'll do",
        "what you will do", "what you’ll do", "your role", "in this role",
        "key duties", "your tasks", "day to day",
        "aranan nitelik", "aradığımız", "nitelikler", "beklentiler", "görev",
        "sorumluluk", "téged keresünk", "teged keresunk", "feladat", "elvárás",
        "elvaras", "anforderungen", "dein profil", "ihre aufgaben", "aufgaben",
        "profilo", "le tue attività", "perfil", "requisitos", "o que procuramos",
        "funciones", "tareas",
    )),
)

#: How much one mention is worth, by the section it was found in.
_BUCKET_WEIGHT = {"required": 2.0, "neutral": 1.0, "optional": 0.5, "noise": 0.0}

#: Years asked for: "3+ years", "min. 5 anni", "en az 2 yıl", "3 év tapasztalat".
_YEARS_RE = re.compile(
    r"(\d{1,2})\s*(?:\+|-\s*\d{1,2}|\s*to\s*\d{1,2})?\s*"
    r"(?:years?|yrs?|yıl|yil|év|anni|años|anos|jahre|ans)\b",
    re.I,
)


@dataclass
class Demand:
    """One technology, as the market asks for it and as the applicant has it."""

    name: str
    category: str
    adverts: int = 0
    required_in: int = 0
    optional_in: int = 0
    weight: float = 0.0
    questions: int = 0
    titles: Counter = field(default_factory=Counter)
    countries: Counter = field(default_factory=Counter)
    companies: Counter = field(default_factory=Counter)
    partners: Counter = field(default_factory=Counter)
    years_asked: list[float] = field(default_factory=list)
    my_years: float | None = None
    #: 0-100, filled by :func:`collect` once every technology has been counted.
    demand: float = 0.0

    @property
    def mentions(self) -> int:
        """Raw pieces of evidence, for display rather than for ranking."""
        return self.adverts + self.questions

    @property
    def must_share(self) -> float:
        """Share of the adverts that named it under a requirement heading."""
        return 0.0 if not self.adverts else self.required_in / self.adverts

    @property
    def need_years(self) -> float | None:
        """Years the adverts typically ask for, when any of them said."""
        if not self.years_asked:
            return None
        return round(statistics.median(self.years_asked), 1)

    @property
    def shortfall(self) -> float:
        """0 when the applicant already meets what the adverts ask for."""
        need = self.need_years or 3.0
        have = self.my_years or 0.0
        if have >= need:
            return 0.0
        if have <= 0:
            # Missing entirely is worse than shallow.
            return 1.0
        return round((need - have) / need * 0.7, 3)

    @property
    def gap(self) -> float:
        """How much this technology is worth learning next; 0 when covered."""
        return round(self.demand * self.shortfall, 1)


@dataclass
class AdvertFit:
    """One captured advert, scored against what the applicant can show."""

    job_id: str
    title: str
    company: str
    country: str
    mode: str
    family: str
    level: str
    captured_at: str
    wanted: list[str] = field(default_factory=list)
    have: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    years_asked: float | None = None

    #: Below this many recognised technologies a percentage says nothing.
    SCORABLE = 4

    @property
    def scored(self) -> bool:
        return len(self.wanted) >= self.SCORABLE

    @property
    def fit(self) -> int:
        if not self.wanted:
            return 0
        return round(len(self.have) / len(self.wanted) * 100)

    @property
    def off_target(self) -> bool:
        """An advert the dictionary recognised almost nothing in.

        Either the advert is from a different discipline entirely, or it is
        written in a language the table has no aliases for.  Both mean the
        search that found it is spending applications badly.
        """
        return len(self.wanted) <= 1


@dataclass
class UnknownTerm:
    """A term the adverts keep using that the dictionary has no entry for."""

    term: str
    adverts: int
    #: The title of one advert it appeared in, so the user can go and look.
    example: str = ""
    #: The line it appeared on - the only thing that makes its category
    #: guessable. "Vault" says nothing; "Terraform, Vault and Consul" does.
    context: str = ""


@dataclass
class RoleDemand:
    """One job family and the stack its adverts ask for.

    ``wanted`` counts ADVERTS, not mentions: a technology named five times in
    one advert still counts once, so the percentage means "share of these
    adverts that asked for it" rather than how wordy the advert was.
    """

    family: str
    adverts: int = 0
    titles: Counter = field(default_factory=Counter)
    countries: Counter = field(default_factory=Counter)
    levels: Counter = field(default_factory=Counter)
    wanted: Counter = field(default_factory=Counter)
    missing: Counter = field(default_factory=Counter)
    #: (technology, adverts asking, percent of this family) - filled by roles()
    top: list[tuple[str, int, int]] = field(default_factory=list)
    #: Years the applicant can show for each technology in ``top``.
    have_years: dict[str, float | None] = field(default_factory=dict)

    def summary(self, limit: int = 8) -> str:
        """The one-line answer: "Network Engineer wants X, Y, Z"."""
        return ", ".join(name for name, _, _ in self.top[:limit])


@dataclass
class LearningStep:
    """One technology, priced in adverts rather than in demand score."""

    name: str
    category: str
    #: How many captured adverts ask for it at all.
    adverts: int
    #: Of those, the share that ask for it under a requirement heading.
    must_share: float
    #: Percentage points this adds to the average fit across the corpus.
    gain: float
    #: What the average fit becomes once it is learned.
    average_fit: float
    #: Adverts that cross the fit bar because of this step.
    unlocked: int
    #: Adverts above the bar once this step and every step above it are done.
    total_unlocked: int


@dataclass
class CategoryScore:
    """A whole area of work, rolled up from the technologies inside it."""

    key: str
    label: str
    demand: float = 0.0
    gap: float = 0.0
    covered: int = 0
    total: int = 0

    @property
    def coverage(self) -> float:
        return 0.0 if not self.total else self.covered / self.total


@dataclass
class Analysis:
    """Everything one pass over the databases produced."""

    demand: dict[str, Demand]
    families: Counter
    adverts: int
    questions: int
    fits: list[AdvertFit] = field(default_factory=list)
    languages: Counter = field(default_factory=Counter)
    countries: Counter = field(default_factory=Counter)
    modes: Counter = field(default_factory=Counter)
    levels: Counter = field(default_factory=Counter)
    advert_families: Counter = field(default_factory=Counter)
    unknown: list[UnknownTerm] = field(default_factory=list)

    def ranked_gaps(self, limit: int = 20) -> list[Demand]:
        return sorted(
            (entry for entry in self.demand.values() if entry.gap > 0),
            key=lambda entry: -entry.gap,
        )[:limit]

    def strengths(self, limit: int = 20) -> list[Demand]:
        return sorted(
            (entry for entry in self.demand.values()
             if entry.demand and entry.shortfall == 0 and (entry.my_years or 0) > 0),
            key=lambda entry: -entry.demand,
        )[:limit]

    def learning_path(self, limit: int = 10, bar: int = 80) -> list[LearningStep]:
        """What each missing technology would be worth, in the order to take them.

        The gap score ranks technologies by how loudly the market asks for
        them. That is not the same question as *what happens to me if I learn
        this*, and only a corpus of real adverts can answer the second one:
        here it is measured against the adverts themselves, by re-scoring
        every one of them as if the technology had been added.

        Two numbers, because they say different things. ``gain`` is how many
        points it adds to the average fit, which is exact and independent of
        order - fit is linear in what you know, so learning A does not change
        what B is worth. ``unlocked`` is how many adverts cross ``bar`` per
        cent, which is NOT independent: an advert needs its whole shortfall
        closed before it crosses, so this is counted cumulatively down the
        list and depends on everything above it.
        """
        scored = [item for item in self.fits if item.scored]
        if not scored:
            return []
        wanted = [set(item.wanted) for item in scored]
        have = [set(item.have) for item in scored]
        sizes = [len(group) for group in wanted]

        def average() -> float:
            return sum(len(h) / s for h, s in zip(have, sizes)) / len(scored) * 100

        def crossing() -> int:
            return sum(1 for h, s in zip(have, sizes) if len(h) / s * 100 >= bar)

        missing = {
            name for entry in self.demand.values()
            if entry.demand and not (entry.my_years or 0)
            for name in (entry.name,)
        }
        baseline, crossed = average(), crossing()
        steps: list[LearningStep] = []
        for _ in range(limit):
            best, best_gain = "", 0.0
            for name in missing:
                gain = sum(
                    1 / size for group, held, size in zip(wanted, have, sizes)
                    if name in group and name not in held
                )
                if gain > best_gain:
                    best, best_gain = name, gain
            if not best:
                break
            missing.discard(best)
            for group, held in zip(wanted, have):
                if best in group:
                    held.add(best)
            entry = self.demand[best]
            steps.append(LearningStep(
                name=best,
                category=entry.category,
                adverts=entry.adverts,
                must_share=entry.must_share,
                gain=round(average() - baseline, 1),
                average_fit=round(average(), 1),
                unlocked=crossing() - crossed,
                total_unlocked=crossing(),
            ))
            baseline, crossed = average(), crossing()
        return steps

    def categories(self) -> list[CategoryScore]:
        """Demand and gap per area of work, strongest demand first.

        One technology at a time answers "what should I learn on Saturday".
        Rolled up per area it answers the larger question - which corner of
        the market this profile is weakest in.
        """
        scores: dict[str, CategoryScore] = {
            key: CategoryScore(key=key, label=label) for key, label in CATEGORIES
        }
        for entry in self.demand.values():
            if not entry.demand:
                continue
            score = scores.setdefault(
                entry.category,
                CategoryScore(key=entry.category, label=category_label(entry.category)),
            )
            score.demand += entry.demand
            score.gap += entry.gap
            score.total += 1
            if (entry.my_years or 0) > 0:
                score.covered += 1
        rows = [score for score in scores.values() if score.total]
        for score in rows:
            score.demand = round(score.demand, 1)
            score.gap = round(score.gap, 1)
        return sorted(rows, key=lambda score: -score.demand)

    def roles(self, *, min_adverts: int = 2, top: int = 14) -> list[RoleDemand]:
        """What each kind of role actually asks for.

        The gap tables answer "what should I learn next" across the whole
        market at once, which blurs the thing that decides where to apply: a
        Network Engineer advert and a System Administrator advert want
        different stacks, and a technology that looks like a small gap overall
        can be in nearly every advert of one family.

        Rolled up per job family, so each row reads the way the question is
        actually asked -- "Network Engineer adverts want ..." -- with the share
        of that family's adverts naming each technology.
        """
        buckets: dict[str, RoleDemand] = {}
        for fit in self.fits:
            family = fit.family or "Other"
            role = buckets.setdefault(family, RoleDemand(family=family))
            role.adverts += 1
            role.titles[fit.title.strip()] += 1
            if fit.country:
                role.countries[fit.country] += 1
            if fit.level:
                role.levels[fit.level] += 1
            for name in dict.fromkeys(fit.wanted):
                role.wanted[name] += 1
            for name in dict.fromkeys(fit.missing):
                role.missing[name] += 1

        rows = [role for role in buckets.values() if role.adverts >= min_adverts]
        for role in rows:
            role.top = [
                (name, count, round(100.0 * count / role.adverts))
                for name, count in role.wanted.most_common(top)
            ]
            role.have_years = {
                name: self.demand[name].my_years
                for name, _, _ in role.top
                if name in self.demand
            }
        return sorted(rows, key=lambda role: -role.adverts)

    def off_target(self) -> list[AdvertFit]:
        return [item for item in self.fits if item.off_target]


_PATTERNS: dict[str, tuple[str, re.Pattern[str], tuple[str, ...]]] | None = None


def _anchor(alias: str) -> str:
    """A plain substring every match of ``alias`` must contain, or "".

    ``find_technologies`` is the hot loop of the whole module - it runs once
    per line of every advert, against every entry in the table.  A substring
    test is an order of magnitude cheaper than a regex, so each alias carries
    the longest literal it cannot match without, and the regex only runs when
    that literal is actually on the line.  An alias with an optional character
    has no such literal and simply opts out.
    """
    text = re.sub(r"\(\?-i:|\(\?:|[()]", "", alias.replace(r"\b", ""))
    if "*" in text:
        return ""
    best = ""
    for chunk in re.split(r"(?<!\\)[|\[\]{}^$]", text):
        # "check ?point": the ? makes the character before it optional, so
        # that character cannot be part of a literal every match contains.
        pieces = re.split(r"(?<!\\)\?", chunk)
        for index, piece in enumerate(pieces):
            if index < len(pieces) - 1:  # this piece is followed by a "?"
                piece = piece[:-2] if piece[-2:-1] == "\\" else piece[:-1]
            plain = re.sub(r"\\(.)", r"\1", piece)
            if len(plain) > len(best):
                best = plain
    return best.casefold() if len(best) >= 2 else ""


def _compiled() -> dict[str, tuple[str, re.Pattern[str], tuple[str, ...]]]:
    global _PATTERNS
    if _PATTERNS is None:
        built: dict[str, tuple[str, re.Pattern[str], tuple[str, ...]]] = {}
        for name, (category, aliases) in TECHNOLOGIES.items():
            parts = []
            anchors: list[str] = []
            for alias in aliases:
                if any(ch in alias for ch in "\\?()[]|+"):
                    parts.append(alias)
                else:
                    # A bare alias also matches its plural: adverts say
                    # "firewalls" while the applicant's list says "firewall".
                    parts.append(r"\b" + re.escape(alias) + r"s?\b")
                anchors.append(_anchor(alias))
            built[name] = (
                category,
                re.compile("|".join(parts), re.I),
                () if not all(anchors) else tuple(anchors),
            )
        _PATTERNS = built
    return _PATTERNS


_ANCHOR_INDEX: tuple[re.Pattern[str], dict[str, tuple[str, ...]], tuple[str, ...]] | None = None


def _trie_pattern(words: list[str]) -> str:
    """Collapse literals into one regex that shares their common prefixes.

    A flat ``a|b|c|...`` alternation of 672 literals makes the engine retry
    every branch at every character. The same words as a prefix trie are
    matched in one pass, measured at ~20x on this corpus with identical
    results. The optional ``?`` on a word that is also a prefix of a longer
    one keeps matching greedy, so "azure devops" still wins over "azure".
    """
    root: dict = {}
    for word in words:
        node = root
        for char in word:
            node = node.setdefault(char, {})
        node[""] = {}

    def render(node: dict) -> str | None:
        if not node or (len(node) == 1 and "" in node):
            return None  # a leaf: the caller has already emitted its character
        branches: list[str] = []
        singles: list[str] = []
        terminal = False
        for char, child in sorted(node.items()):
            if char == "":
                terminal = True
                continue
            rendered = render(child)
            if rendered is None:
                singles.append(re.escape(char))
            else:
                branches.append(re.escape(char) + rendered)
        if singles:
            branches.append(singles[0] if len(singles) == 1
                            else "[" + "".join(singles) + "]")
        body = branches[0] if len(branches) == 1 else "(?:" + "|".join(branches) + ")"
        # The ? has to cover the whole continuation, not just its last atom:
        # "azure\ (?:ad|devops)?" makes the SPACE mandatory and matches
        # "azure " for a word that is only ever "azure".
        return "(?:" + body + ")?" if terminal else body

    return render(root) or r"(?!)"


def _anchor_index():
    """One literal scan that says which entries are worth testing properly.

    Asking each entry "is any of your anchors in this line?" is a substring
    search per anchor per entry per line - on a 400-advert corpus that was
    23 million of them and two thirds of the whole analysis. The anchors are
    literals, so one trie finds all of them in a single pass, and only the
    handful of entries it names then run their real pattern.
    """
    global _ANCHOR_INDEX
    if _ANCHOR_INDEX is None:
        owners: dict[str, set[str]] = {}
        always: list[str] = []
        for name, (_, _, anchors) in _compiled().items():
            if not anchors:
                always.append(name)  # no usable literal: it always has to run
                continue
            for anchor in anchors:
                owners.setdefault(anchor, set()).add(name)
        # The scan is non-overlapping, so "azure devops" consumes the "azure"
        # inside it and Azure would never be proposed for an advert that only
        # says "Azure DevOps". A nested anchor therefore hands its entries to
        # every anchor that contains it, and the real patterns decide.
        original = {anchor: set(names) for anchor, names in owners.items()}
        for short, names in original.items():
            for long in owners:
                if long != short and short in long:
                    owners[long] |= names
        _ANCHOR_INDEX = (
            re.compile(_trie_pattern(list(owners))),
            {anchor: tuple(sorted(names)) for anchor, names in owners.items()},
            tuple(always),
        )
    return _ANCHOR_INDEX


def find_technologies(text: str) -> set[str]:
    """Canonical technology names mentioned in ``text``."""
    body = re.sub(r"\s+", " ", str(text or ""))
    if not body:
        return set()
    low = body.casefold()
    scanner, owners, always = _anchor_index()
    candidates = set(always)
    for match in scanner.finditer(low):
        candidates.update(owners[match.group(0)])
    if not candidates:
        return set()
    compiled = _compiled()
    return {name for name in candidates if compiled[name][1].search(body)}


def title_family(title: str, body: str = "") -> str:
    """Which discipline a job belongs to.

    Scored rather than first-match: a "Traction System Engineer" is not a
    sysadmin merely because the word "System" appears in the title, and the
    specific marker ("traction") has to be able to outweigh the generic one.
    When the advert body is available it votes too, but only through its
    strongest markers - that is how a "Lead Systems Engineer" whose text is
    all satellites and avionics stops being filed under system administration.
    """
    low = re.sub(r"\s+", " ", str(title or "")).casefold()
    if not low:
        return "Other"
    text = re.sub(r"\s+", " ", str(body or "")).casefold()[:6000]
    best, best_score = "Other", 0
    for family, markers in JOB_FAMILIES:
        score = 0
        for weight, marker in markers:
            if re.search(marker, low):
                score += weight
            elif text and weight >= BODY_MARKER_WEIGHT and re.search(marker, text):
                score += BODY_MARKER_SCORE
        if score > best_score:
            best, best_score = family, score
    return best


def seniority(title: str, years_asked: float | None = None) -> str:
    """The level the advert states, or the one its years imply.

    Most IT titles say nothing: "System Engineer" is 91% of this corpus, and
    calling all of them "Mid" was a claim the title never made. So a silent
    title falls back to the years the advert asks for -- which the section
    reader has already extracted -- and only says "Unstated" when there is
    nothing to go on at all.
    """
    low = re.sub(r"\s+", " ", str(title or "")).casefold()
    for label, marker in SENIORITY:
        if low and re.search(marker, low):
            return label
    if years_asked is not None:
        if years_asked >= 7:
            return "Senior"
        if years_asked >= 4:
            return "Mid"
        if years_asked >= 1:
            return "Junior"
    return "Unstated"


def category_label(category: str) -> str:
    """The Turkish name of a category key."""
    return CATEGORY_LABELS.get(category, category)


#: LinkedIn writes the arrangement into the location: "Lisbon, Portugal (Hybrid)".
_MODES = {"remote": "Remote", "hybrid": "Hybrid", "on-site": "On-site",
          "on site": "On-site", "onsite": "On-site"}


def work_mode(location: str) -> str:
    """Remote / Hybrid / On-site, as the listing stated it."""
    match = re.search(r"\(([^)]{2,20})\)\s*$", str(location or "").strip())
    if match:
        return _MODES.get(match.group(1).strip().casefold(), "")
    return ""


def location_country(location: str) -> str:
    """The country out of a LinkedIn location string.

    ``detected_country`` in the jobs table is the routing decision, not
    geography - it is "Default/Other" for most rows.  The location string the
    listing itself carried is far richer: the last comma-separated part of
    "Madrid, Community of Madrid, Spain (Hybrid)" is the country.
    """
    text = re.sub(r"\([^)]*\)", " ", str(location or ""))
    text = re.sub(r"\s+", " ", text).strip(" ,")
    if not text:
        return ""
    tail = text.split(",")[-1].strip()
    # "Lisbon Metropolitan Area", "Greater Munich Area" name a city, not a
    # country, and no amount of trimming turns one into the other.
    if re.search(r"\b(metropolitan|greater|area|region|province)\b", tail, re.I):
        return ""
    if not 2 <= len(tail) <= 40:
        return ""
    # Some scraped rows carry the employer in the location column. No country
    # name is four words long or ends in a corporate suffix.
    if len(tail.split()) > 3 or re.search(
        r"\b(gmbh|ltd|inc|s\.?[apr]\.?[la]?|srl|bv|nv|ag|group|solutions?|"
        r"services?|technolog\w*|engineering|consulting|systems?)\b",
        tail, re.I,
    ):
        return ""
    # "Toronto, ON" and "Austin, TX" end at a subdivision, not a country, and
    # 16 Ontario adverts were being counted as a country called "ON".
    country = _SUBDIVISIONS.get(tail.upper())
    if country:
        return country
    # Anything else this short is an abbreviation nobody has taught us; a
    # country invented from one would be counted alongside the real ones.
    if len(tail) <= 3 and tail.upper() == tail:
        return ""
    return tail


#: The subdivision codes LinkedIn writes instead of a country. Only the two
#: countries whose listings do this; everywhere else names the country itself.
_SUBDIVISIONS: dict[str, str] = {
    code: "Canada" for code in
    ("AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT")
} | {
    code: "United States" for code in
    ("AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
     "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
     "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
     "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
     "WI", "WY", "DC")
} | {
    # Countries whose own abbreviation is short enough to be mistaken for one.
    "UK": "United Kingdom", "GB": "United Kingdom",
    "US": "United States", "USA": "United States",
    "UAE": "United Arab Emirates",
}


_SECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] | None = None


def _section_patterns() -> tuple[tuple[str, re.Pattern[str]], ...]:
    """One compiled alternation per bucket, instead of ~120 `re.search` calls
    against every line of every advert."""
    global _SECTION_PATTERNS
    if _SECTION_PATTERNS is None:
        _SECTION_PATTERNS = tuple(
            (bucket, re.compile("|".join(markers)))
            for bucket, markers in _SECTION_RULES
        )
    return _SECTION_PATTERNS


def _bucket_for(line: str) -> str | None:
    """The section a heading line opens, or None when it is not a heading."""
    low = line.strip().casefold()
    if not low or len(low) > 90 or low.endswith((".", ";", ",")):
        return None
    for bucket, pattern in _section_patterns():
        if pattern.search(low):
            return bucket
    return None


def split_sections(text: str) -> list[tuple[str, str]]:
    """Cut an advert into ``(bucket, line)`` pairs.

    Adverts do not label their paragraphs consistently, so anything before the
    first recognised heading - and anything under a heading nobody recognises -
    stays "neutral" and is counted at face value.
    """
    out: list[tuple[str, str]] = []
    bucket = "neutral"
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        heading = _bucket_for(line)
        if heading is not None:
            bucket = heading
        # The heading itself often carries the technology: "Extensive
        # experience with Python and Terraform".
        out.append((bucket, line))
    return out


def years_in(text: str) -> float | None:
    """The largest number of years a line asks for, when it asks for any."""
    best: float | None = None
    for match in _YEARS_RE.finditer(str(text or "")):
        try:
            value = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if 0 < value <= 20 and (best is None or value > best):
            best = value
    return best


def read_advert(text: str) -> tuple[dict[str, str], dict[str, float], float | None]:
    """Score one advert.

    Returns ``(section per technology, years asked per technology, seniority)``
    where seniority is the largest year figure the advert names anywhere
    outside its benefits boilerplate.
    """
    buckets: dict[str, str] = {}
    years: dict[str, float] = {}
    seniority: float | None = None
    rank = {"required": 3, "neutral": 2, "optional": 1, "noise": 0}
    #: "5+ years of hands-on experience with:" hands its figure to the list
    #: that follows it, for as long as that list runs.
    carried: float | None = None
    carry_left = 0
    for bucket, line in split_sections(text):
        names = find_technologies(line)
        line_years = years_in(line)
        if line_years is not None and bucket != "noise":
            seniority = line_years if seniority is None else max(seniority, line_years)
        applies = line_years
        if applies is None and carry_left > 0:
            applies = carried
            carry_left -= 1
        if line_years is not None and line.rstrip().endswith(":"):
            carried, carry_left = line_years, 3
        elif line_years is not None:
            carry_left = 0
        for name in names:
            if rank[bucket] > rank.get(buckets.get(name, "noise"), 0):
                buckets[name] = bucket
            if applies is not None and bucket != "noise":
                years[name] = max(years.get(name, 0.0), applies)
    return {k: v for k, v in buckets.items() if v != "noise"}, years, seniority


def languages_in(text: str) -> set[str]:
    """Spoken languages the advert asks for, at a stated level."""
    found: set[str] = set()
    for line in str(text or "").splitlines():
        if not _PROFICIENCY.search(line):
            continue
        for name, markers in LANGUAGES.items():
            if any(re.search(marker, line, re.I) for marker in markers):
                found.add(name)
    return found


# --------------------------------------------------------------------------- #
# Terms the dictionary does not know yet
# --------------------------------------------------------------------------- #

_CANDIDATE_RE = re.compile(
    r"(?<![\w/.+#-])("
    r"\.[A-Za-z]{2,10}"                                    # .NET
    # TCP/IP, S/4HANA, Log4j - and German compounds, which run long:
    # at ten characters "IT-Infrastruktur" was mined as "IT-Infrastruk".
    r"|[A-Za-z][A-Za-z0-9]*(?:[./+#-][A-Za-z0-9]{1,20})+"
    r"|[A-Z]{2,7}[0-9]{0,3}"                               # ITIL, K8S, SAP
    r"|[A-Z][a-z]+[A-Z][A-Za-z]*"                          # NetBackup, OpenShift
    r"|[A-Z][a-z]{2,15}"                                   # Vault, Oracle, Grafana
    r")"
)

#: Words that pass the shape test but say nothing about technology.  Kept in
#: one place so it stays obvious what the miner is throwing away.
_MINER_STOPWORDS = frozenset(
    """
    the and for you your our their his her its with from that this then than have has
    are was were will would should could must can may might not but any all one two
    three four five six seven eight nine ten new more most much many other others
    also into over under about above below after before between during within without
    such very well good great best strong able ability team teams work working works
    experience experiences knowledge skill skills role roles job jobs position
    company companies business businesses client clients customer customers user users
    product products project projects service services solution solutions system
    systems technology technologies technical support supporting environment
    environments platform platforms tool tools process processes quality time times
    year years month months day days week weeks people person staff manager management
    engineer engineers developer developers specialist analyst analysts consultant
    senior junior lead leader leading level levels degree university bachelor master
    english language languages communication communications written spoken fluent
    native office remote hybrid onsite home flexible salary benefits insurance
    contract fulltime full part permanent apply application applications
    candidate candidates career careers opportunity opportunities growth training
    learning development responsibilities responsibility requirements requirement
    qualifications qualification please contact email send resume interview
    join joining hiring hire looking search searching we us it is be as at in on of to
    an or if by do does did so up out no yes who what when where why how which
    plus bonus nice need needs needed required require requires including include
    ensure ensuring provide providing manage managing maintain maintaining implement
    implementing design designing build building deliver delivering improve improving
    monitor monitoring troubleshoot troubleshooting deploy deploying configure
    configuring install installing perform performing follow following report
    reporting document documenting collaborate collaborating communicate
    global international worldwide europe european germany france italy spain
    portugal poland hungary turkey netherlands belgium austria switzerland sweden
    norway denmark finland ireland romania greece czech slovakia bulgaria croatia
    berlin munich madrid barcelona lisbon milan rome paris amsterdam vienna warsaw
    budapest prague dublin london zurich istanbul ankara izmir stockholm helsinki
    january february march april may june july august september october november
    december monday tuesday wednesday thursday friday
    mid high low cross co full part in on off well long short up down self multi
    non pre post re sub inter intra end front back big new day based level term
    working impact assisted driven oriented focused related ready friendly minded
    house site party scale made first class edge art know all basic key machine
    store shop asap etc via per plus minus lgs ccnl cdi ltd gmbh inc srl spa
    machines domain controller controllers infrastructure location note details
    department overview culture leadership change control offer policy computer
    integration automation desktop stack tasks duties profile candidate ability
    open close produce respond programming retail wholesale finance banking
    healthcare pharma energy telecom manufacturing consulting agency startup
    hands powered foundation privacy linkedin xing indeed glassdoor ict it ai
    eur usd gbp cad chf pln sek nok dkk try huf ron czk
    ral rga fte mbo kpi kpis okr sop faq eta pto
    """.split()
)

#: Shapes that survive the stopword list but are still not technologies.
_MINER_REJECT = re.compile(r"^(?:[A-Z]{1,2}|[0-9.+#/-]+|.{0,2})$")

_ALIAS_WORDS: frozenset[str] | None = None


def _alias_words() -> frozenset[str]:
    """Every ordinary word the dictionary already uses, in any alias.

    ``find_technologies("Directory")`` finds nothing, because the entry is
    "active directory" - yet "Directory" is obviously not a discovery.  Half an
    alias is not a new technology, so both halves are blocked.
    """
    global _ALIAS_WORDS
    if _ALIAS_WORDS is None:
        words: set[str] = set()
        sources = [name for name in TECHNOLOGIES]
        for _, aliases in TECHNOLOGIES.values():
            sources.extend(aliases)
        for markers in LANGUAGES.values():
            sources.extend(markers)
        for raw in sources:
            plain = re.sub(r"\\b|\\|\?|\(|\)|\[|\]|\|", " ", raw)
            for word in re.findall(r"[A-Za-z][A-Za-z0-9]{1,}", plain):
                words.add(word.casefold())
        _ALIAS_WORDS = frozenset(words)
    return _ALIAS_WORDS


def _looks_like_heading(line: str) -> bool:
    """Title Case with several words - "Key Responsibilities", "Our Story"."""
    words = re.findall(r"[A-Za-z][A-Za-z'’-]*", line)
    if len(words) < 2:
        return False
    caps = sum(1 for word in words if word[:1].isupper())
    return caps / len(words) >= 0.6


def _candidate_terms(text: str, ignore: str = "") -> dict[str, str]:
    """Technology-shaped terms in one advert, minus everything already known.

    Returns each term with the line it was found on, which is what makes a
    category guessable later: "Vault" alone says nothing, "Terraform, Vault
    and Consul" says security tooling.

    Shape alone is not enough: ordinary prose is full of capitalised words and
    hyphenated adjectives.  So an ordinary-looking word is only kept when the
    line it sits on already names a technology - the company that writes
    "Terraform + Atlantis" is naming two tools, the one that writes "Key
    Responsibilities" is not.
    """
    blocked = set(re.findall(r"[A-Za-z0-9+#.]{2,}", str(ignore).casefold()))
    aliases = _alias_words()
    found: dict[str, str] = {}
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        heading = _looks_like_heading(stripped)
        shouting = stripped.upper() == stripped
        near_tech = bool(find_technologies(stripped))
        for match in _CANDIDATE_RE.finditer(stripped):
            token = match.group(1).strip(".")
            if not token or _MINER_REJECT.match(token):
                continue
            low = token.casefold()
            # "Dockerfiles" is the alias "dockerfile" wearing a plural, and
            # neither half of "Active Directory" is a discovery either.
            singular = low[:-1] if low.endswith("s") else low
            if (low in _MINER_STOPWORDS or singular in _MINER_STOPWORDS
                    or low in blocked or low in aliases or singular in aliases):
                continue
            # The alias words above are a cheap approximation; the dictionary
            # itself is the authority, and since the anchor index made a lookup
            # cheap there is no reason to keep guessing. "HTTP" is covered by
            # Routing & Switching and has no business being suggested.
            if find_technologies(token):
                continue
            body = token.lstrip(".")
            marked = any(ch in body for ch in "./+#-") or any(ch.isdigit() for ch in body)
            allcaps = body.isupper() and not marked
            camel = (not marked and not allcaps
                     and body[:1].isupper() and not body[1:].islower())
            if allcaps:
                # A shouted heading is not an acronym list.
                if shouting:
                    continue
            elif marked:
                # "hands-on", "day-to-day": a hyphenated adjective, not a product.
                if body.islower():
                    continue
                # "Full-time", "Mid-level", "Experience/Knowledge": every half is
                # an ordinary word, so joining them invents nothing new.
                parts = [p.casefold() for p in re.split(r"[./+#-]", body) if p]
                if parts and all(
                    part in _MINER_STOPWORDS or part in aliases or len(part) < 2
                    for part in parts
                ):
                    continue
                # "IT-Infrastruktur", "AI-powered", "Hands-on": a compound whose
                # first half is an ordinary word is that language's way of
                # writing a noun, not somebody's product. A real one leads with
                # the distinctive half - Log4j, TCP/IP, S/4HANA.
                if len(parts) == 2 and parts[0] in _MINER_STOPWORDS:
                    continue
            elif not camel:
                # An ordinary capitalised word needs company to be believable.
                if heading or not near_tech:
                    continue
                before = stripped[: match.start(1)].rstrip()
                if not before or before[-1] in ".!?:;•·–—*|":
                    continue
            found.setdefault(token, stripped[:160])
    return found


def mine_unknown_terms(
    adverts: list[tuple[str, str, str]], *, minimum: int = 0, limit: int = 40
) -> list[UnknownTerm]:
    """Frequent terms no dictionary entry covers.

    ``adverts`` is ``(body, title, company)``.  The advert's own title and
    company name are excluded so employer names do not fill the list.

    The bar rises with the corpus, but slowly and with a ceiling: at one
    sighting per 25 adverts a 400-advert corpus demanded 16, and surfaced six
    candidates out of hundreds of real terms. The list is capped at ``limit``
    and sorted by frequency, so the cap does the filtering; the threshold only
    has to keep single accidents out.  Terms the user has dismissed never come
    back at all.
    """
    minimum = minimum or min(4, max(1, len(adverts) // 40))
    dismissed = ignored_terms()
    counts: Counter = Counter()
    examples: dict[str, str] = {}
    contexts: dict[str, str] = {}
    for body, title, company in adverts:
        for term, line in _candidate_terms(body, ignore=f"{title} {company}").items():
            if term.casefold() in dismissed:
                continue
            counts[term] += 1
            examples.setdefault(term, str(title) or str(company) or "")
            contexts.setdefault(term, line)
    # "Grafana" and "GRAFANA" are one finding; keep the commonest spelling.
    merged: dict[str, tuple[str, int]] = {}
    for term, count in counts.most_common():
        key = term.casefold()
        if key in merged:
            merged[key] = (merged[key][0], merged[key][1] + count)
        else:
            merged[key] = (term, count)
    rows = [
        UnknownTerm(term=term, adverts=count,
                    example=examples.get(term, ""), context=contexts.get(term, ""))
        for term, count in merged.values()
        if count >= minimum
    ]
    # Early on every term has been seen exactly once, and sorting those
    # alphabetically would cut the list off in the middle of the alphabet.
    # Shape breaks the tie instead: "KernelCare" before "Il/la".
    rows.sort(key=lambda row: (-row.adverts, -_term_shape(row.term),
                               row.term.casefold()))
    return rows[:limit]


def _term_shape(term: str) -> int:
    """How much a term looks like a product name rather than an accident."""
    body = term.lstrip(".")
    if any(ch in body for ch in "./+#-"):
        return 0
    if any(ch.isdigit() for ch in body):
        return 3
    if body[:1].isupper() and not body[1:].islower():  # CamelCase or ALLCAPS
        return 3 if not body.isupper() else 2
    return 2


# --------------------------------------------------------------------------- #
# Reading the databases
# --------------------------------------------------------------------------- #

def _connect(db: Path) -> sqlite3.Connection | None:
    if not db.exists():
        return None
    try:
        return sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5.0)
    except Exception:  # noqa: BLE001
        return None


def _query(connection: sqlite3.Connection | None, sql: str) -> list[tuple]:
    if connection is None:
        return []
    try:
        return list(connection.execute(sql))
    except Exception:  # noqa: BLE001 - the capture table may not exist yet
        return []


#: The capture step stores the advert body but rarely its metadata, because the
#: pane it reads does not carry it.  ``jobs`` knows all of it, so join.
_ADVERT_SQL = """
SELECT d.job_id,
       COALESCE(NULLIF(d.title,''), j.title, ''),
       COALESCE(NULLIF(d.company,''), j.company, ''),
       COALESCE(NULLIF(d.location,''), j.location, ''),
       COALESCE(NULLIF(d.country,''), ''),
       COALESCE(d.description,''),
       COALESCE(d.captured_at,'')
FROM job_descriptions d
LEFT JOIN jobs j ON j.job_id = d.job_id
"""

#: Values ``detected_country`` uses to mean "no routing rule applied".
_NON_COUNTRIES = {"", "default/other", "default", "other", "none"}


_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    "oca": 1, "şub": 2, "sub": 2, "nis": 4, "haz": 6, "tem": 7,
    "ağu": 8, "agu": 8, "eyl": 9, "eki": 10, "kas": 11, "ara": 12,
}


def _span_years(start: str, end: str) -> float:
    """Length of one role in years, from "April 2025 - May 2026" style dates."""

    def parse(text: str) -> tuple[int, int] | None:
        low = str(text or "").strip().casefold()
        if not low or low in {"present", "current", "devam", "halen"}:
            return None
        year = re.search(r"(19|20)\d{2}", low)
        if not year:
            return None
        month = 1
        for prefix, number in _MONTHS.items():
            if prefix in low:
                month = number
                break
        return int(year.group(0)), month

    first, last = parse(start), parse(end)
    if first is None:
        return 0.0
    if last is None:  # still there
        import datetime as _d

        now = _d.date.today()
        last = (now.year, now.month)
    months = (last[0] - first[0]) * 12 + (last[1] - first[1])
    return max(0.0, round(months / 12.0, 1))


def _cover_letter_text() -> str:
    """Read the .docx cover letters without needing python-docx."""
    import zipfile

    out: list[str] = []
    folder = _ROOT / "assets" / "cover_letters"
    if not folder.is_dir():
        return ""
    for path in sorted(folder.glob("*.docx")):
        try:
            with zipfile.ZipFile(path) as archive:
                xml = archive.read("word/document.xml").decode("utf-8", "replace")
            out.append(re.sub(r"<[^>]+>", " ", xml))
        except Exception:  # noqa: BLE001 - a missing letter is not an error
            continue
    return " ".join(out)


def _declared_skills() -> dict[str, float]:
    """Years the applicant has stated about themselves, across every source.

    ``skills_years`` in the profile lists only a handful of headline
    technologies.  The applicant has however answered hundreds of "how many
    years of X" questions, and each answer was stored - those are their own
    declarations and are the most authoritative figures available.  Work
    history and cover letters add the technologies they used without ever
    being asked to put a number on them.
    """
    out: dict[str, float] = {}

    def note(text: str, years: float) -> None:
        for name in find_technologies(text):
            out[name] = max(out.get(name, 0.0), years)

    try:
        data = json.loads(_PROFILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}

    for raw, years in dict(data.get("skills_years") or {}).items():
        try:
            note(str(raw).replace("_", " "), float(str(years).replace(",", ".")))
        except (TypeError, ValueError):
            continue

    # Anything used in a role was used for as long as that role lasted.
    for entry in data.get("work_experience") or []:
        if not isinstance(entry, dict):
            continue
        span = _span_years(
            str(entry.get("start_date") or ""), str(entry.get("end_date") or "")
        )
        note(
            f"{entry.get('job_title') or ''} {entry.get('description') or ''}",
            span or 1.0,
        )

    # A mention in a certificate title or a cover letter proves the technology
    # is part of this applicant's story, but says nothing about how long they
    # used it. Record presence only; a real figure from below will override it.
    for item in data.get("certifications") or []:
        note(str(item.get("name") if isinstance(item, dict) else item), 1.0)

    note(_cover_letter_text(), 1.0)

    # The applicant's own answers to "how many years of X", as stored by both
    # engines. These outrank inference, so they are applied last with max().
    for db in (_LINKEDIN_DB, _EXTERNAL_DB):
        connection = _connect(db)
        for label, years in _query(
            connection, "select coalesce(display_name,''), years from skills"
        ):
            try:
                value = float(str(years).replace(",", "."))
            except (TypeError, ValueError):
                continue
            if 0 < value <= 15:
                note(str(label), value)
        if connection is not None:
            connection.close()

    return out


def collect() -> Analysis:
    """Read every source and score it."""
    linkedin = _connect(_LINKEDIN_DB)
    external = _connect(_EXTERNAL_DB)
    demand = {
        name: Demand(name=name, category=category)
        for name, (category, _) in TECHNOLOGIES.items()
    }
    families: Counter = Counter()
    countries: Counter = Counter()
    languages: Counter = Counter()
    modes: Counter = Counter()
    levels: Counter = Counter()
    advert_families: Counter = Counter()
    fits: list[AdvertFit] = []
    corpus: list[tuple[str, str, str]] = []

    mine = _declared_skills()
    for name, entry in demand.items():
        entry.my_years = mine.get(name)

    # 1. Advert bodies, with whatever the job table knows about each of them.
    #
    # The external engine records its jobs in a database of its own, so an
    # advert it captured arrives here with an empty title. Read that table once
    # and fill the gaps rather than classifying two thirds of the corpus as
    # "Other".
    external_meta: dict[str, tuple[str, str, str]] = {}
    tracking = _connect(_TRACKING_DB)
    if tracking is not None:
        try:
            for row in _query(
                tracking,
                "SELECT linkedin_job_id, COALESCE(title,''), COALESCE(company,''), "
                "COALESCE(location,'') FROM external_jobs",
            ):
                external_meta[str(row[0])] = (str(row[1]), str(row[2]), str(row[3]))
        finally:
            try:
                tracking.close()
            except Exception:
                pass

    adverts = 0
    for job_id, title, company, location, stored_country, body, captured_at in _query(
        linkedin, _ADVERT_SQL
    ):
        adverts += 1
        if not str(title).strip():
            fallback = external_meta.get(str(job_id))
            if fallback:
                title = title or fallback[0]
                company = company or fallback[1]
                location = location or fallback[2]
        corpus.append((str(body), str(title), str(company)))
        family = title_family(title, body)
        country = str(stored_country).strip()
        if country.casefold() in _NON_COUNTRIES:
            country = location_country(location)
        mode = work_mode(location)
        if country:
            countries[country] += 1
        if mode:
            modes[mode] += 1
        advert_families[family] += 1
        for language in languages_in(body):
            languages[language] += 1

        buckets, years, asked_years = read_advert(body)
        # The years the advert asks for are read out of its body, so the level
        # can only be decided once that has happened.
        level = seniority(title, asked_years)
        levels[level] += 1
        # The title is a requirement in its own right: "Kubernetes Engineer".
        for name in find_technologies(title):
            buckets.setdefault(name, "required")

        wanted = sorted(buckets)
        for name in wanted:
            entry = demand[name]
            entry.adverts += 1
            entry.weight += _BUCKET_WEIGHT[buckets[name]]
            if buckets[name] == "required":
                entry.required_in += 1
            elif buckets[name] == "optional":
                entry.optional_in += 1
            entry.titles[family] += 1
            if country:
                entry.countries[country] += 1
            if str(company).strip():
                entry.companies[str(company).strip()] += 1
            if name in years:
                entry.years_asked.append(years[name])
            for other in wanted:
                if other != name:
                    entry.partners[other] += 1

        have = [name for name in wanted if (demand[name].my_years or 0) > 0]
        fits.append(
            AdvertFit(
                job_id=str(job_id),
                title=str(title),
                company=str(company),
                country=country,
                mode=mode,
                family=family,
                level=level,
                captured_at=str(captured_at)[:16],
                wanted=wanted,
                have=have,
                missing=[name for name in wanted if name not in have],
                years_asked=asked_years,
            )
        )

    # 2. The questions employers actually asked.
    questions = 0
    rows = _query(linkedin, "select coalesce(raw_question,'') from question_answers")
    rows += _query(linkedin, "select coalesce(raw_question,'') from application_answers")
    rows += _query(external, "select coalesce(raw_question,'') from answer_memory")
    for (text,) in rows:
        if not str(text).strip():
            continue
        questions += 1
        for name in find_technologies(text):
            demand[name].questions += 1

    # 3. Every title applied to, for the job-family breakdown.
    for title, count in _query(
        linkedin, "select coalesce(title,''), count(*) from jobs group by title"
    ):
        families[title_family(title)] += int(count or 0)

    # 4. Turn two very differently sized channels into one comparable score.
    #    Hundreds of employer questions and a handful of captured adverts must
    #    not simply be added together, so each channel is scaled against its
    #    own strongest entry before the two are blended.
    top_weight = max((entry.weight for entry in demand.values()), default=0.0)
    top_questions = max((entry.questions for entry in demand.values()), default=0)
    for entry in demand.values():
        advert_share = entry.weight / top_weight if top_weight else 0.0
        question_share = entry.questions / top_questions if top_questions else 0.0
        if not adverts:  # nothing captured yet: the questions are all there is
            entry.demand = round(question_share * 100, 1)
        else:
            entry.demand = round((advert_share * 0.65 + question_share * 0.35) * 100, 1)

    for connection in (linkedin, external):
        if connection is not None:
            connection.close()

    return Analysis(
        demand=demand,
        families=families,
        adverts=adverts,
        questions=questions,
        fits=sorted(fits, key=lambda item: (item.scored, item.fit), reverse=True),
        languages=languages,
        countries=countries,
        modes=modes,
        levels=levels,
        advert_families=advert_families,
        unknown=mine_unknown_terms(corpus),
    )
