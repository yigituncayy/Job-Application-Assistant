"""Render plain text to a PDF, with no third-party dependency.

An upload control that accepts only ``.pdf`` is common, and the applicant's
cover letters are ``.docx``: join.com refused
``Candidate_CL_Systems_Infrastructure.docx`` with ``accept=.pdf`` and the
application went out with no cover letter at all. The letter's text is already
readable (``cover_letter.extract_docx_text``), so the missing piece is only a
file in the shape the site asks for.

Deliberately minimal and deliberately dependency-free: one of the standard
fourteen fonts, no images, no embedded font programme. What it must get right
is the applicant's own name, which is why the encoding carries the Turkish
letters rather than folding them to ASCII.
"""

from __future__ import annotations

import re
from pathlib import Path

#: A4 in PostScript points, and a 2 cm margin.
PAGE_WIDTH = 595.28
PAGE_HEIGHT = 841.89
MARGIN = 56.7
FONT_SIZE = 11.0
LEADING = 15.5

#: Characters outside WinAnsi that a Turkish applicant's letter really uses,
#: mapped to their Adobe glyph names. Anything else is folded to ASCII, which
#: is the right trade for a stray typographic quote and the wrong one for a
#: name -- hence this table.
_GLYPHS: dict[str, tuple[int, str]] = {
    "ğ": (0x90, "gbreve"),      # ğ
    "Ğ": (0x8D, "Gbreve"),      # Ğ
    "ş": (0x9D, "scedilla"),    # ş
    "Ş": (0x8E, "Scedilla"),    # Ş
    "ı": (0x9E, "dotlessi"),    # ı
    "İ": (0x8F, "Idotaccent"),  # İ
}

#: Folded when they cannot be encoded: punctuation a word processor inserts.
_FOLD = {
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", "…": "...", " ": " ",
    "•": "-", "​": "",
}

#: Helvetica advance widths (1/1000 em) for the printable WinAnsi range. Only
#: used to wrap lines; a wrong width costs a ragged margin, never a lost word.
_WIDTHS = {
    " ": 278, "!": 278, '"': 355, "#": 556, "$": 556, "%": 889, "&": 667,
    "'": 191, "(": 333, ")": 333, "*": 389, "+": 584, ",": 278, "-": 333,
    ".": 278, "/": 278, ":": 278, ";": 278, "<": 584, "=": 584, ">": 584,
    "?": 556, "@": 1015, "[": 278, "\\": 278, "]": 278, "^": 469, "_": 556,
    "`": 333, "{": 334, "|": 260, "}": 334, "~": 584,
}
for _c in "0123456789":
    _WIDTHS[_c] = 556
for _c in "abcdeghknopqsuvxyz":
    _WIDTHS[_c] = 556
for _c in "fijlt":
    _WIDTHS[_c] = 278
_WIDTHS["r"] = 333
_WIDTHS["w"] = 722
_WIDTHS["m"] = 833
for _c in "ABDEHKNPRSUVXYZ":
    _WIDTHS[_c] = 722
for _c in "CGOQ":
    _WIDTHS[_c] = 778
for _c in "FIJLT":
    _WIDTHS[_c] = 611
_WIDTHS["I"] = 278
_WIDTHS["M"] = 833
_WIDTHS["W"] = 944


def _char_width(char: str) -> int:
    return _WIDTHS.get(char, 556)


def _text_width(text: str) -> float:
    return sum(_char_width(char) for char in text) * FONT_SIZE / 1000.0


def _encode(text: str) -> bytes:
    """WinAnsi plus the Turkish glyphs above; everything else folded."""
    out = bytearray()
    for char in text:
        if char in _GLYPHS:
            out.append(_GLYPHS[char][0])
            continue
        if char in _FOLD:
            for folded in _FOLD[char]:
                out.extend(folded.encode("cp1252", errors="replace"))
            continue
        try:
            out.extend(char.encode("cp1252"))
        except UnicodeEncodeError:
            out.extend(b"?")
    return bytes(out)


def _escape(raw: bytes) -> bytes:
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def wrap_paragraph(paragraph: str, max_width: float) -> list[str]:
    """Greedy wrap. A single word longer than the line is broken, not dropped."""
    words = paragraph.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if _text_width(candidate) <= max_width or not current:
            if _text_width(candidate) > max_width and not current:
                # One unbreakable word: cut it at the margin rather than
                # letting it run off the page.
                piece = ""
                for char in word:
                    if _text_width(piece + char) > max_width and piece:
                        lines.append(piece)
                        piece = char
                    else:
                        piece += char
                current = piece
                continue
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _paginate(text: str) -> list[list[str]]:
    usable_width = PAGE_WIDTH - 2 * MARGIN
    rows_per_page = max(1, int((PAGE_HEIGHT - 2 * MARGIN) // LEADING))
    lines: list[str] = []
    for paragraph in re.split(r"\r?\n", text.replace("\r\n", "\n")):
        lines.extend(wrap_paragraph(paragraph, usable_width))
    pages: list[list[str]] = []
    for start in range(0, max(1, len(lines)), rows_per_page):
        pages.append(lines[start:start + rows_per_page])
    return pages or [[""]]


def text_to_pdf(text: str, destination: Path, *, title: str = "") -> Path:
    """Write ``text`` as a PDF at ``destination`` and return the path."""
    pages = _paginate(str(text or ""))
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font_id = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        b"/Encoding << /Type /Encoding /BaseEncoding /WinAnsiEncoding "
        b"/Differences [" + b" ".join(
            f"{code} /{name}".encode("ascii")
            for code, name in sorted(_GLYPHS.values())
        ) + b"] >> >>"
    )

    content_ids: list[int] = []
    for lines in pages:
        stream = bytearray()
        stream += b"BT\n/F1 " + f"{FONT_SIZE:.2f}".encode() + b" Tf\n"
        stream += f"{LEADING:.2f}".encode() + b" TL\n"
        stream += f"{MARGIN:.2f} {PAGE_HEIGHT - MARGIN:.2f} Td\n".encode()
        for line in lines:
            stream += b"(" + _escape(_encode(line)) + b") Tj T*\n"
        stream += b"ET"
        content_ids.append(
            add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
                + bytes(stream) + b"\nendstream")
        )

    pages_id = len(objects) + len(pages) + 1
    page_ids: list[int] = []
    for content_id in content_ids:
        page_ids.append(add(
            b"<< /Type /Page /Parent " + str(pages_id).encode()
            + b" 0 R /MediaBox [0 0 " + f"{PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f}".encode()
            + b"] /Resources << /Font << /F1 " + str(font_id).encode()
            + b" 0 R >> >> /Contents " + str(content_id).encode() + b" 0 R >>"
        ))
    add(
        b"<< /Type /Pages /Kids [" + b" ".join(
            str(pid).encode() + b" 0 R" for pid in page_ids
        ) + b"] /Count " + str(len(page_ids)).encode() + b" >>"
    )
    catalog_id = add(b"<< /Type /Catalog /Pages " + str(pages_id).encode() + b" 0 R >>")
    info_id = add(
        b"<< /Title (" + _escape(_encode(title or destination.stem)) + b") "
        b"/Producer (linkedin-apply-assistant) >>"
    )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += str(index).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    xref_at = len(out)
    out += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n"
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        b"trailer\n<< /Size " + str(len(objects) + 1).encode()
        + b" /Root " + str(catalog_id).encode() + b" 0 R"
        + b" /Info " + str(info_id).encode() + b" 0 R >>\nstartxref\n"
        + str(xref_at).encode() + b"\n%%EOF\n"
    )

    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(bytes(out))
    return destination


#: What can be turned into a PDF without losing anything that matters. A
#: ``.docx`` cover letter is prose; a spreadsheet or an image is not, and
#: neither belongs here.
CONVERTIBLE_SUFFIXES = {".docx", ".txt", ".md", ".rtf"}

_DEFAULT_CACHE = Path(__file__).resolve().parents[3] / "data" / "converted_uploads"


def document_text(source: Path) -> str:
    """Plain text of a document the engine is willing to re-render."""
    suffix = source.suffix.casefold()
    if suffix == ".docx":
        from .cover_letter import extract_docx_text

        return extract_docx_text(source)
    if suffix in {".txt", ".md"}:
        for encoding in ("utf-8", "cp1254", "cp1252"):
            try:
                return source.read_text(encoding=encoding)
            except (UnicodeDecodeError, OSError):
                continue
        return ""
    if suffix == ".rtf":
        try:
            raw = source.read_text(encoding="cp1252", errors="ignore")
        except OSError:
            return ""
        body = re.sub(r"\'([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), raw)
        body = re.sub(r"\par[d]?\b", "\n", body)
        body = re.sub(r"\{\\*.*?\}", "", body, flags=re.S)
        body = re.sub(r"\[a-zA-Z]+-?\d*\s?", "", body)
        body = body.replace("{", "").replace("}", "")
        return re.sub(r"\n{3,}", "\n\n", body).strip()
    return ""


def pdf_rendition(source: Path, *, cache_dir: Path | None = None) -> Path | None:
    """A PDF carrying ``source``'s text, rendered once and then reused.

    Returns ``None`` when the document has no text worth sending -- an empty
    PDF is worse than no attachment, because the employer receives a blank
    page over the applicant's name.
    """
    source = Path(source)
    if not source.exists() or source.suffix.casefold() not in CONVERTIBLE_SUFFIXES:
        return None
    text = document_text(source).strip()
    if len(text) < 40:
        return None

    root = Path(cache_dir) if cache_dir else _DEFAULT_CACHE
    try:
        stamp = int(source.stat().st_mtime)
    except OSError:
        stamp = 0
    target = root / f"{source.stem}.{stamp}.pdf"
    if target.exists() and target.stat().st_size > 400:
        return target
    try:
        return text_to_pdf(text, target, title=source.stem.replace("_", " "))
    except Exception:
        return None
