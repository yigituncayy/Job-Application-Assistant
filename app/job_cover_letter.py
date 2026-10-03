"""Job-specific letters shared by the two application engines.

The existing three categories remain the source of professional content.
The actual company and title personalise both uploaded files and pasted text.
"""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape


FILES = {
    "cloud_devops": "Candidate_CL_Cloud_DevOps.docx",
    "it_support": "Candidate_CL_IT_Support.docx",
    "systems_infrastructure": "Candidate_CL_Systems_Infrastructure.docx",
}


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


# Advert furniture a person never writes in a letter: gender markers, work
# mode, LinkedIn badges, locations tacked on after a separator.
_GENDER_TAG = re.compile(
    r"\(\s*(?:all\s+genders?|[mwfdxnh](?:\s*/\s*[mwfdxnh*]){1,3}|[mwfdxnh]\s*\*\s*[mwfdxnh]?|gn|w/m/d|m/w/d)\s*\)"
    r"|\b(?:[mwfdx]\s*/\s*){2}[mwfdx]\b|\ball\s+genders?\b",
    re.I,
)
_MODE_TAG = re.compile(
    r"\(\s*(?:verified job|hybrid|remote|on-?site|onsite|full[- ]?time|part[- ]?time|permanent|contract)\s*\)",
    re.I,
)
_TAIL = re.compile(
    r"\s*(?:[|–—]|\s-\s)\s*(?:remote|hybrid|on-?site|onsite|[A-ZÀ-Ý][\w .'-]{1,40}(?:\(hybrid\)|\(remote\))?)\s*$"
)


def role_title(title: str) -> str:
    """The job's name as a person would write it in a letter.

    AIXTRON's letter opened "...the Junior IT Infrastructure Engineer (all
    genders) – Delivery and Projects position"; an advert's gender marker and
    location suffix are the board's, not the applicant's words.
    """
    text = _clean(title)
    text = _GENDER_TAG.sub(" ", text)
    text = _MODE_TAG.sub(" ", text)
    # Brackets in an advert title hold a place, a stack or a code -- "(Oeiras)",
    # "(Windows, Active Directory & VMware)", "(SRE)" -- never the job's name.
    text = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", text)
    text = re.sub(r"(?i)\s*/\s*(?:hybrid|remote|on-?site)\b", " ", text)
    text = _clean(text)
    # "| Lisboa" is always the board's suffix (place or company).
    text = text.split(" | ")[0].split("|")[0]
    # "- Remote" / "– Munich": a work mode or ONE place word after a dash.
    # "– Delivery and Projects" and "– Security Focus" are the job itself.
    tail = re.search(r"\s[–—-]\s([^–—]+)$", text)
    if tail:
        part = tail.group(1).strip()
        if re.fullmatch(r"(?i)remote|hybrid|on-?site|onsite|home ?office", part) or re.fullmatch(
            r"[A-ZÀ-Ý][\wÀ-ÿ'.]+", part
        ) and not re.search(r"(?i)engineer|admin|support|operations|security|infrastructure|cloud|network", part):
            text = text[: tail.start()]
    return _clean(text.strip(" -–—|,/"))


def compose_letter(*, company: str, title: str, template: str) -> str:
    """Keep the selected category's prose, personalise its opening only."""
    company, title = _clean(company), role_title(title)
    if not title or not template.strip():
        return ""
    paragraphs = template.split("\n\n")
    target = f"the {title} position" + (f" at {company}" if company else "")
    opening = f"I am interested in {target}."
    # These are the published templates' opening sentences, not arbitrary
    # sentences containing 'role' (which could erase professional evidence).
    for index, paragraph in enumerate(paragraphs):
        if paragraph.startswith("I am applying for "):
            _, separator, remainder = paragraph.partition(". ")
            paragraphs[index] = opening + (" " + remainder if separator else "")
            break
    else:
        # A user-edited template without the stock opening still gets a role
        # reference without losing any of its paragraphs.
        index = next((i + 1 for i, p in enumerate(paragraphs) if p.startswith("Dear ")), 0)
        paragraphs.insert(index, opening)
    return "\n\n".join(paragraphs)


@dataclass(frozen=True)
class JobLetter:
    text: str
    text_path: Path
    docx: Path
    pdf: Path


def _write_docx(text: str, path: Path) -> None:
    paragraphs = []
    for paragraph in text.split("\n\n"):
        runs = '<w:br/>'.join(f'<w:t xml:space="preserve">{escape(line)}</w:t>' for line in paragraph.splitlines())
        paragraphs.append('<w:p><w:pPr><w:spacing w:after="180"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/><w:sz w:val="22"/></w:rPr>' + runs + '</w:r></w:p>')
    document = '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + ''.join(paragraphs) + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"/></w:sectPr></w:body></w:document>'
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr('_rels/.rels', '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        archive.writestr('word/document.xml', document)


def prepare_letter(*, root: Path, company: str, title: str, description: str, template_path: Path | None = None) -> JobLetter | None:
    from .external.local_engine.cover_letter import CoverLetterSelector, extract_docx_text

    if template_path is None:
        template_path = CoverLetterSelector(
            search_paths=[root / "assets" / "cover_letters"], files=FILES,
        ).choose(title=title, description=description).path
    template = extract_docx_text(template_path) if template_path else ""
    text = compose_letter(company=company, title=title, template=template)
    if not text:
        return None
    digest = hashlib.sha256(json.dumps([company, title, description, text], ensure_ascii=False).encode()).hexdigest()[:20]
    folder = root / "data" / "job_cover_letters" / digest
    folder.mkdir(parents=True, exist_ok=True)
    stem = "Candidate_Cover_Letter"
    result = JobLetter(text, folder / (stem + '.txt'), folder / (stem + '.docx'), folder / (stem + '.pdf'))
    if not result.docx.exists():
        _write_docx(text, result.docx)
    if not result.pdf.exists():
        from .external.local_engine.pdf_writer import text_to_pdf
        text_to_pdf(text, result.pdf, title=f"{title} - {company}")
    if not result.text_path.exists():
        result.text_path.write_text(text, encoding='utf-8')
    return result
