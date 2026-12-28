from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree as ET


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9+#.]+", " ", str(value or "").casefold()).strip()


CATEGORY_KEYWORDS: dict[str, tuple[tuple[str, int], ...]] = {
    "cloud_devops": (
        ("devops", 8), ("cloud", 7), ("platform engineer", 7),
        ("site reliability", 7), ("sre", 6), ("terraform", 5),
        ("ansible", 4), ("kubernetes", 5), ("docker", 4),
        ("aws", 4), ("gcp", 4), ("azure cloud", 5),
        ("cloud engineer", 8), ("cloud administrator", 7),
        ("cloud operations", 6), ("infrastructure as code", 6),
    ),
    "it_support": (
        ("technical support", 9), ("it support", 9), ("service desk", 9),
        ("help desk", 9), ("helpdesk", 9), ("desktop support", 8),
        ("field support", 8), ("support engineer", 7), ("support specialist", 7),
        ("support technician", 8), ("it technician", 7), ("1st line", 7),
        ("first line", 7), ("2nd line", 7), ("second line", 7),
        ("user support", 7), ("workplace", 4), ("endpoint support", 6),
    ),
    "systems_infrastructure": (
        ("system administrator", 10), ("systems administrator", 10),
        ("sysadmin", 10), ("systems engineer", 8), ("system engineer", 8),
        ("infrastructure engineer", 9), ("infrastructure administrator", 9),
        ("network administrator", 10), ("network engineer", 9),
        ("networking engineer", 9), ("linux administrator", 9),
        ("linux system administrator", 10), ("windows administrator", 9),
        ("microsoft 365 administrator", 9), ("m365 administrator", 9),
        ("azure administrator", 7), ("data center technician", 7),
        ("datacenter technician", 7), ("it administrator", 8),
        ("infrastructure", 5), ("network", 4), ("server", 3),
    ),
}


# "2nd line" is a tier, not a helpdesk: "IP Core 2nd Line Ops Expert" runs a
# carrier network and got the letter about helping end users (2026-12-27).
_LINE_TIERS = {"1st line", "first line", "2nd line", "second line"}
_OPERATIONS_TITLE = re.compile(
    r"\b(?:ip|network\w*|noc|core|routing|transmission|telecom\w*|infrastructure|cloud|servers?|linux|systems?)\b")


@dataclass(frozen=True, slots=True)
class CoverLetterChoice:
    category: str
    path: Path | None
    score: int


class CoverLetterSelector:
    def __init__(
        self,
        *,
        search_paths: Iterable[str | Path],
        files: dict[str, str],
        fallback_category: str = "systems_infrastructure",
    ) -> None:
        self.search_paths = [Path(p).expanduser() for p in search_paths]
        self.files = {str(k): str(v) for k, v in files.items() if str(v).strip()}
        self.fallback_category = fallback_category if fallback_category in self.files else next(iter(self.files), "")

    def _find(self, filename: str) -> Path | None:
        name = str(filename or "").strip()
        if not name:
            return None
        raw = Path(name).expanduser()
        if raw.is_absolute() and raw.exists() and raw.is_file():
            return raw
        for folder in self.search_paths:
            candidate = folder / name
            if candidate.exists() and candidate.is_file():
                try:
                    return candidate.resolve()
                except Exception:
                    return candidate
        return None

    def choose(self, *, title: str = "", description: str = "") -> CoverLetterChoice:
        haystack = _norm(f"{title} {description}")
        ignored = _LINE_TIERS if (_OPERATIONS_TITLE.search(_norm(title))
                                  and "support" not in _norm(title)) else set()
        scores: dict[str, int] = {category: 0 for category in self.files}
        for category, keywords in CATEGORY_KEYWORDS.items():
            if category not in scores:
                continue
            for keyword, points in keywords:
                if keyword not in ignored and _norm(keyword) in haystack:
                    scores[category] += int(points)

        # Support roles should not be swallowed by generic "network/system"
        # wording in the job description.  Explicit title matches get a boost.
        title_norm = _norm(title)
        for category, keywords in CATEGORY_KEYWORDS.items():
            if category not in scores:
                continue
            for keyword, points in keywords:
                if keyword not in ignored and _norm(keyword) in title_norm:
                    scores[category] += int(points) * 2

        category = max(scores, key=scores.get) if scores else self.fallback_category
        if scores and scores.get(category, 0) <= 0:
            category = self.fallback_category
        path = self._find(self.files.get(category, ""))
        return CoverLetterChoice(category=category, path=path, score=int(scores.get(category, 0)))


def extract_docx_text(path: Path) -> str:
    """Extract plain paragraph text from a DOCX with stdlib only.

    This avoids adding python-docx just to paste an already-written cover letter
    into ATS textareas.
    """
    if not path.exists() or path.suffix.casefold() != ".docx":
        return ""
    try:
        with zipfile.ZipFile(path) as archive:
            xml = archive.read("word/document.xml")
        root = ET.fromstring(xml)
    except Exception:
        return ""

    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs: list[str] = []
    # A line break inside a paragraph is text too: "Kind regards,<w:br/>Zoë
    # Sample" reached every textarea as "Kind regards,Zoë Sample".
    tag = "{" + ns["w"] + "}"
    for para in root.findall(".//w:p", ns):
        parts: list[str] = []
        for node in para.iter():
            if node.tag == tag + "t":
                parts.append(node.text or "")
            elif node.tag in {tag + "br", tag + "cr"}:
                parts.append("\n")
            elif node.tag == tag + "tab":
                parts.append("\t")
        text = "".join(parts).strip()
        if text:
            paragraphs.append(text)
    return "\n\n".join(paragraphs).strip()
