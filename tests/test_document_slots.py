from __future__ import annotations

"""Regression tests for the wrong-document upload.

The bug, observed live on a real application (NFON via join.com): the applicant
reached ``/apply/coverLetter``, the step whose heading reads "Confirm your cover
letter", and the engine uploaded ``Candidate_CV.pdf`` into it. The employer
received the CV twice and no cover letter at all.

Two independent defects produced it, and both are pinned here:

1. ``_repair_extracted_label`` named ANY file control with no readable label of
   its own "CV / Resume". join's dropzone is a bare drag-and-drop area, so it
   was named after the CV and ``_file_slot`` then handed it the CV.
2. Nothing in the engine knew what the STEP was asking for. A step page keeps
   the finished steps drawn in its progress bar, so "CV / Resume" is on screen
   throughout the cover-letter step -- every context-widening heuristic in the
   engine reads it as evidence for the CV.

The tests are written against the contract (which document is chosen), never
against the wording of a label, so a copy change cannot silently pass them.
"""

import ast
import shutil
import subprocess
from pathlib import Path

import pytest

from app.external.local_engine.form_engine import FormEngine
from app.external.local_engine.models import DetectedField, FileBundle

ENGINE_SOURCE = Path(FormEngine.__module__.replace(".", "/") + ".py")
ENGINE_SOURCE = Path(__file__).resolve().parents[1] / ENGINE_SOURCE


RESUME = Path("C:/Users/me/Desktop/Candidate_CV.pdf")
COVER = Path("C:/repo/assets/cover_letters/Candidate_CL_Systems_Infrastructure.docx")


class _Scope:
    """The two page reads _page_document_slot is allowed to make."""

    def __init__(self, url: str, heading: str = "", own: str = "") -> None:
        self.url = url
        self._heading = heading
        self._own = own
        self.evaluations = 0

    def evaluate(self, script, *args):
        self.evaluations += 1
        return self._heading

    def locator(self, selector):  # pragma: no cover - exercised via _file_slot
        return _Locator(self._own)


class _Locator:
    def __init__(self, own: str) -> None:
        self._own = own
        self.first = self

    def count(self) -> int:
        return 1

    def evaluate(self, script, *args):
        return self._own


def _engine(url: str, *, heading: str = "", own: str = "", cover: Path | None = COVER):
    engine = FormEngine.__new__(FormEngine)
    scope = _Scope(url, heading=heading, own=own)
    engine._scope = scope
    engine.page = scope
    engine._page_document_slot_cache = None
    engine._last_dom_signature = None
    engine.files = FileBundle(
        resume=RESUME,
        cover_letter_text=Path("Cover_Letter_General.txt"),
        cover_letter_file=cover,
        rule="default_resume",
        detected_country="germany",
    )
    return engine


def _file_field(label: str, *, key: str = "e0", context: str = "", required: bool = False):
    return DetectedField(
        key=key,
        fingerprint=key,
        kind="file",
        label=label,
        required=required,
        context_text=context,
    )


# ---------------------------------------------------------------------------
# The step detector
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://join.com/companies/nfon/16649080/apply/coverLetter", "cover"),
        ("https://join.com/companies/nfon/16649080/apply/cv?trackId=e652", "resume"),
        ("https://join.com/companies/nfon/16649080/apply/cover-letter", "cover"),
        ("https://boards.example.com/careers/apply/motivation_letter", "cover"),
        # An ordinary single-page form claims no document.
        ("https://boards.greenhouse.io/acme/jobs/4455#app", ""),
        ("https://acme.com/careers/job/senior-systems-administrator/apply", ""),
        # A company slug is not a CV step.
        ("https://join.com/companies/cvent/551/apply", ""),
    ],
)
def test_step_url_names_the_document(url: str, expected: str):
    assert _engine(url)._page_document_slot() == expected


def test_main_heading_is_read_when_the_url_says_nothing():
    engine = _engine("https://careers.example.com/apply", heading="Confirm your cover letter")
    assert engine._page_document_slot() == "cover"


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("Confirm your cover letter", "cover"),
        ("Upload your CV", "resume"),
        ("Add a cover letter", "cover"),
        ("Please attach your profile photo", "photo"),
        # A job title that merely contains a document word asks for nothing.
        ("Senior Photo Editor", ""),
        ("Photo Editor (all genders)", ""),
        ("IT System Administrator (all genders)", ""),
        ("Apply for this job", ""),
    ],
)
def test_a_heading_must_ask_for_the_document(heading: str, expected: str):
    """An ATS renders the job title as its h1; that must decide nothing.

    Without this the advert for a photography role would read as a photo
    upload step and refuse to upload the CV on an ordinary application form.
    """
    engine = _engine("https://careers.example.com/apply", heading=heading)
    assert engine._page_document_slot() == expected


def test_progress_bar_wording_is_not_a_step_signal():
    """The exact evidence that caused the bug must stay inert.

    Only the URL tail and the main heading are trusted. A heading naming both
    documents -- which is what a stepper renders into an h2 -- is ambiguous and
    must decide nothing.
    """
    engine = _engine(
        "https://careers.example.com/apply",
        # The instruction word is present, so only the ambiguity can reject it.
        heading="Upload your CV / Resume, Cover letter, Questions",
    )
    assert engine._page_document_slot() == ""


def test_heading_read_is_cached_per_url_and_dom_signature():
    engine = _engine("https://careers.example.com/apply", heading="Upload your cover letter")
    assert engine._page_document_slot() == "cover"
    assert engine._page_document_slot() == "cover"
    assert engine._scope.evaluations == 1

    # A step transition that leaves the URL untouched still invalidates it.
    engine._last_dom_signature = ("changed",)
    assert engine._page_document_slot() == "cover"
    assert engine._scope.evaluations == 2


# ---------------------------------------------------------------------------
# Labelling an upload control that says nothing about itself
# ---------------------------------------------------------------------------

def test_unlabelled_upload_still_defaults_to_the_cv():
    """The default must not change: most bare dropzones really are the CV."""
    assert FormEngine._repair_extracted_label(
        "", kind="file", semantic_hint="", context="Apply for this role"
    ) == "CV / Resume"


def test_unlabelled_upload_on_a_cover_letter_step_is_not_called_a_cv():
    label = FormEngine._repair_extracted_label(
        "", kind="file", semantic_hint="", context="", page_slot="cover"
    )
    assert FormEngine._document_slot_in(label) == "cover"


def test_section_context_outranks_the_step():
    label = FormEngine._repair_extracted_label(
        "",
        kind="file",
        semantic_hint="",
        context="Profile photo | Drag a picture here",
        page_slot="cover",
    )
    assert FormEngine._document_slot_in(label) == "photo"


def test_ambiguous_section_context_defers_to_the_step():
    """A container holding CV, cover letter and photo has told us nothing."""
    label = FormEngine._repair_extracted_label(
        "",
        kind="file",
        semantic_hint="",
        context="Documents | CV / Resume Cover letter Profile photo",
        page_slot="cover",
    )
    assert FormEngine._document_slot_in(label) == "cover"


# ---------------------------------------------------------------------------
# Which file is actually uploaded
# ---------------------------------------------------------------------------

def test_join_cover_letter_step_does_not_receive_the_cv():
    """The reported failure, end to end."""
    engine = _engine("https://join.com/companies/nfon/16649080/apply/coverLetter")
    field = _file_field("CV / Resume")
    assert engine._file_slot(field) == "cover"
    assert engine._file_answer(field) == str(COVER)


def test_cover_letter_step_uploads_nothing_when_no_cover_letter_exists():
    """Declining beats sending the wrong document to a real employer."""
    engine = _engine(
        "https://join.com/companies/nfon/16649080/apply/coverLetter", cover=None
    )
    assert engine._file_answer(_file_field("CV / Resume", required=True)) is None


def test_an_explicitly_labelled_cv_control_still_wins():
    """A combined step may carry a real CV field under a cover-letter heading."""
    engine = _engine(
        "https://careers.example.com/apply",
        heading="Cover letter",
        own="Upload your CV",
    )
    field = _file_field("CV / Resume")
    assert engine._file_slot(field) == "resume"
    assert engine._file_answer(field) == str(RESUME)


def test_the_cv_step_is_untouched():
    engine = _engine("https://join.com/companies/nfon/16649080/apply/cv?trackId=e652")
    field = _file_field("CV / Resume")
    assert engine._file_slot(field) == "resume"
    assert engine._file_answer(field) == str(RESUME)


def test_an_ordinary_form_is_untouched():
    engine = _engine("https://boards.greenhouse.io/acme/jobs/4455")
    assert engine._file_answer(_file_field("Resume/CV")) == str(RESUME)
    assert engine._file_answer(_file_field("Cover Letter")) == str(COVER)
    assert engine._file_answer(_file_field("Add File", required=True)) == str(RESUME)
    assert engine._file_answer(_file_field("Add File")) is None


def test_proactive_cv_upload_is_refused_on_a_foreign_document_step():
    engine = _engine("https://join.com/companies/nfon/16649080/apply/coverLetter")
    engine._check_cancelled = lambda: None
    assert engine.try_resume_upload_via_button() is False


def test_a_control_without_an_accessible_name_does_not_override_the_step():
    """join's dropzone states nothing about itself, so the step decides.

    ``_control_own_document_slot`` is deliberately restricted to an accessible
    name. Widening it back to the surrounding text would re-open the bug: that
    text is the finished CV step, still drawn in the progress bar.
    """
    engine = _engine(
        "https://join.com/companies/nfon/16649080/apply/coverLetter", own=""
    )
    assert engine._control_own_document_slot(_file_field("CV / Resume")) == ""
    assert engine._file_slot(_file_field("CV / Resume")) == "cover"


# ---------------------------------------------------------------------------
# The injected scripts
# ---------------------------------------------------------------------------

def _script(name: str, marker: str) -> str:
    """Pull a JS string literal out of the engine source by its content.

    Matching on a marker rather than a position, so moving the literal does not
    silently test nothing.
    """
    tree = ast.parse(ENGINE_SOURCE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and marker in node.value
            # Docstrings quote these selectors too; a script is a function.
            and "=>" in node.value
        ):
            return node.value
    raise AssertionError(f"{name}: no script containing {marker!r}")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize(
    ("name", "marker"),
    [
        ("_PAGE_HEADING_JS", 'aria-level="1"'),
        ("_control_own_document_slot", "aria-labelledby"),
    ],
)
def test_injected_scripts_parse(name: str, marker: str, tmp_path: Path):
    """A syntax error here would be swallowed and silently disable the fix.

    ``_page_document_slot`` degrades to "" when its evaluate raises, which is
    the correct behaviour for logging but would hand the CV back to the cover
    letter step without a word in the log.
    """
    out = tmp_path / "under_test.js"
    out.write_text("module.exports = " + _script(name, marker) + ";\n", encoding="utf-8")
    result = subprocess.run(
        ["node", "--check", str(out)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
