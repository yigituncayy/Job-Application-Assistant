"""Answering the page: the ordered pass, then the things that are not fields.

``fill_visible_form`` is the sole ordered writer and it is deliberately the
only one.  An earlier build ran six independent rescue scans after it, which
was slow and, worse, could rediscover a neighbouring control and overwrite an
answer that had already been verified -- Phone written into Address Line 2 was
the live example.

What follows the ordered pass is everything an applicant also has to do on a
form and that is not a question: accept a data-processing dialog, write a cover
letter into a free-text box, decline marketing, tick the consents the site
requires, and save a work-history row so the page's own Next becomes usable.
Saving a row re-renders the page, so that one ends the step.
"""

from __future__ import annotations

import re
import time
from typing import Any

from ..... import obs
from ...exceptions import LocationBlocked, SkipCurrentJob
from .outcome import PhaseResult, carry_on, restart

NAME = "fill"


def applies(run: Any) -> bool:
    """Only a page that is agreed to be a form gets written to."""
    return run.form_is_open


def _history_editor_waiting(form: Any) -> bool:
    """An opened history row/editor still holds empty boxes: fill it first.

    Otherwise the pre-fill pass opened the next section (Revolut: Education's
    editor was left blank while three work rows were added)."""
    try:
        for field in form.extract_fields():
            if form._editor_kind(field) in {"education", "work_experience"} and not form._field_effectively_answered(field):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def execute(run: Any) -> PhaseResult:
    adapter = run.adapter
    # A FORM NOT WRITTEN IN ENGLISH HIRES LOCALLY (user, 2026-10-18). The
    # LinkedIn advert is checked first; a form that turns out German/Dutch/...
    # on the employer's own site is dropped here, before anything is typed.
    _skip_non_english_form(adapter)
    # A portal that already holds the applicant's account is signed into
    # before its registration-shaped form is filled (account_registry).
    flow = getattr(adapter, "account_flow", None)
    if flow is not None and flow.sign_in_if_known():
        adapter.mark_progress()
        return restart("kayıtlı hesapla giriş yapıldı; form yeniden okunacak")
    # HISTORY ROWS ARE ADDED FIRST, NOT LEFT FOR LAST (user, 2026-10-15). The
    # after-fill pass below forgot Education on Revolut and on most sites the
    # rows were never opened: a section with an Add and profile records is
    # opened row by row before the rest of the form, then the form is read.
    rows_wanted = (
        not getattr(adapter, "history_written_by_the_site", False)
        and not _history_editor_waiting(adapter.form)
        and _history_may_advance(adapter)
    )
    if rows_wanted:
        # ...BUT AFTER THE CV. UltiPro rebuilds the form from the CV: the
        # Education editor opened before it was orphaned, its overlay stayed
        # over the new form's "Save and continue" and every MDA Space / Mark
        # Anthony job ended as LOOP (2026-12-20). Once per page.
        try:
            if adapter.form.documents_first_pass(run.fields_before):
                run.fields_before = None
                adapter.mark_progress()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "fill.documents_before_history")
        rows_wanted = not _history_editor_waiting(adapter.form)
    if rows_wanted and adapter.form.handle_structured_history():
        print("      -> structured work/education history advanced (before fill)")
        adapter.mark_progress()
        return restart("iş/eğitim geçmişi satırı eklendi; form yeniden okunacak")
    # A text-only notice laid over the form (UltiPro "Accessibility Note" /
    # "Dismiss Note") makes everything behind it inert: MNP filled 0 fields
    # and pressed "Save and continue" three times. It is closed first.
    from .action import _close_notice_modal

    if _close_notice_modal(adapter) or adapter.form.accept_ticked_privacy_dialog():
        run.fields_before = None
    if adapter.form.fix_parsed_education_card() + adapter.form.fill_weekly_hours():
        run.fields_before = None
    _fill_t0 = time.perf_counter()
    filled = adapter.form.fill_visible_form(initial_fields=run.fields_before)
    # The CV parser redraws the form and empties the week written above
    # (Dayforce, 2026-12-25); only blank days are written again.
    filled += adapter.form.fill_weekly_hours() + adapter.form.fix_parsed_education_card()
    fill_ms = int((time.perf_counter()-_fill_t0)*1000)
    if fill_ms >= 250 or run.starter_clicked:
        print(f"[PERF] ordered field fill: {fill_ms}ms filled={filled}")
    from .action import _decline_login_offer

    if _decline_login_offer(adapter.page):
        adapter.mark_progress()
        return restart("giriş önerisi kapatıldı; formun kalanı okunacak")
    # A truthful answer can close the form ("You have to meet these
    # requirements to be able to apply"); stop here instead of fighting the
    # disabled controls it leaves behind.
    adapter.check_location_blocked()

    # V92: fill_visible_form() is the sole ordered writer.  The former
    # broad deterministic preflight repeated six independent rescue
    # scans after that pass.  Besides being slow, it could rediscover a
    # neighbouring/footer control and overwrite an already verified
    # operation (for example Phone -> Address Line 2 or a stepper).
    # Validation below is intentionally read-only; a bounded recovery
    # pass is started only when the live coverage gate proves a gap.

    privacy_dialog = adapter.form.accept_privacy_dialog()
    if privacy_dialog:
        print(f"      ✓ privacy/data-processing dialog accepted: {privacy_dialog}")
        adapter.mark_progress()
    cover_text = adapter.form.fill_cover_letter_textareas()
    adapter.clear_marketing()
    future_opt_ins = adapter.form.accept_future_opportunity_opt_ins()
    if future_opt_ins:
        print(f"      ✓ future-role/talent-pool consent accepted: {future_opt_ins}")
    consent_count = adapter.form.accept_required_consents()
    if consent_count:
        print(f"      ✓ required consent accepted: {consent_count}")
        # Ticking a consent can open its policy ("please confirm that you have
        # read", Ørsted SuccessFactors): answered here, not left to the agent.
        adapter.page.wait_for_timeout(500)
        _close_notice_modal(adapter)
    if filled or privacy_dialog or cover_text or future_opt_ins or consent_count:
        adapter.mark_progress()

    # Legacy ATS history editors require a local Save/Add action before
    # the page-level Next arrow becomes usable. Handle that transition
    # and rescan on the next deterministic step.
    if (
        not getattr(adapter, "history_written_by_the_site", False)
        and _history_may_advance(adapter)
        and adapter.form.handle_structured_history()
    ):
        print("      -> structured work/education history advanced")
        adapter.mark_progress()
        return restart("iş/eğitim geçmişi satırı kaydedildi")

    return carry_on()


def _history_may_advance(adapter: Any) -> bool:
    """A history "advance" that changes nothing is not progress.

    Frequentis (Avature Register): every step reported the history row
    advanced, restarted, and the page stayed the same until the loop guard
    stopped the job six steps later (2026-11-10). The same page with the
    same number of controls gets two advances; then the form is filled.
    """
    try:
        # A CARD FEWER TO FIX IS PROGRESS. Oracle refused three cards; after
        # two were repaired the page had the same controls again and the
        # school's card was never opened (KIK, 2026-12-25).
        controls = tuple(adapter.page.evaluate(
            "() => [document.querySelectorAll('input:not([type=hidden]),select,textarea').length,"
            " document.querySelectorAll('[data-profile-item-invalid=\"true\"]').length]") or (0, 0))
    except Exception:  # noqa: BLE001
        return True
    key = (str(adapter.page.url or "").split("#")[0], controls)
    seen = getattr(adapter, "_history_advances", None)
    if not isinstance(seen, dict):
        seen = {}
        adapter._history_advances = seen
    seen[key] = seen.get(key, 0) + 1
    return seen[key] <= 2


#: The advert itself turns the applicant away. Only the outright instruction
#: counts; "must be authorized to work" is a question the form asks.
_DO_NOT_APPLY_RX = re.compile(
    r"\b(?:[Pp]lease )?(?:[Dd]o not|DO NOT|[Dd]on't) apply if you (?:are not|aren't|do not have|don't have|are not (?:already|currently|legally))\b"
    r"[^.!?\n]{0,40}\b(?:authori[sz]ed|authori[sz]ation|eligible|permit|right|allowed|entitled)\b"
    r"[^.!?\n]{0,20}\bwork\b(?:[^.!?\n]{0,12}\bin (?:the )?(?P<where>[A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+)?))?",
)


def _skip_when_told_not_to_apply(text: str) -> None:
    """"Do not apply if you are not authorized to work in Canada" ends the job.

    Job Bank says so on foreign-closed adverts; the run went on and opened a
    government account for nothing (2026-12-26).
    """
    from app import applicant
    found = _DO_NOT_APPLY_RX.search(str(text or ""))
    if not found or not found.group("where"):
        return
    if applicant.work_authorized_in(found.group("where")) is not False:
        return
    obs.event("job.told_not_to_apply", text=" ".join(found.group(0).split())[:160])
    raise LocationBlocked(f"İlan çalışma izni olmayanın başvurmamasını istiyor: {' '.join(found.group(0).split())[:100]}")


def _skip_non_english_form(adapter: Any) -> None:
    try:
        from ....language_gate import non_english
        from ...dom_utils import page_text
        text = page_text(adapter.page, limit=20_000)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "fill.form_language")
        return
    _skip_when_told_not_to_apply(text)
    from ....job_filters import citizens_only
    closed = citizens_only(text)
    if closed:
        at = " ".join(text.split()).find(closed[:60])
        obs.event("job.citizens_only", text=closed, before=" ".join(text.split())[max(0, at - 240):at] if at >= 0 else "")
        raise LocationBlocked(f"İlan yalnız o ülkenin vatandaşlarına açık: {closed[:100]}")
    # The employer's page says what the LinkedIn copy left out: "no sponsorship is
    # currently available" (Motion Recruitment, 2026-12-27). A form's own question
    # or answer row ("I will not require sponsorship") is not the advert speaking.
    from ....job_filters import refuses_sponsorship
    refused = refuses_sponsorship(_without_form_words(adapter, text))
    if refused and not re.search(r"(?i)\?|\b(?:I|you|your|my)\b", refused):
        obs.event("job.no_sponsorship", text=refused, url=str(adapter.page.url or "")[:200])
        raise SkipCurrentJob(f"İşveren vize desteği vermiyor: {refused[:100]}")
    # ...unless the note inside the question is the employer's own sentence: "Will you require
    # sponsorship ...? Note: We do not offer visa sponsorship for this position" (CommandLink, 2026-12-28).
    for said in re.finditer(r"(?i)\bwe (?:do not|don['\u2019]t|cannot|can['\u2019]t|will not|are (?:unable|not able) to)"
                            r" (?:currently |presently )?(?:offer|provide|sponsor)\b[^.?!\n]{0,80}", text):
        refused = refuses_sponsorship(said.group(0)) if re.search(r"(?i)\bvisa|sponsorship", said.group(0)) else ""
        if refused:
            obs.event("job.no_sponsorship", text=refused, url=str(adapter.page.url or "")[:200])
            raise SkipCurrentJob(f"İşveren vize desteği vermiyor: {refused[:100]}")
    language = non_english(text)
    # THE SITE'S HOME PAGE IS NOT THE ADVERT. Lufthansa Systems' English advert
    # was dropped because its Apply link led to the Hungarian start page, which
    # holds no form (2026-12-03). Page text counts on the job's own address or
    # beside a form; the form's questions are read either way.
    if language and not _job_page_or_form(adapter):
        obs.event("job.language_not_judged", language=language, url=str(adapter.page.url or "")[:200])
        language = ""
    if not language:
        language = _form_questions_language(adapter)
    if not language:
        from ....language_gate import required_language
        demanded = required_language(_without_form_words(adapter, text)) if _job_page_or_form(adapter) else ""
        if demanded:
            near = [" ".join(text[max(0, m.start() - 60):m.end() + 60].split())
                    for m in list(re.finditer(re.escape(demanded), text, re.I))[:4]]
            obs.event("job.language_required", language=demanded, url=str(adapter.page.url or "")[:200], near=near)
            raise SkipCurrentJob(f"İlan konuşmadığı bir dili şart koşuyor ({demanded}); atlandı")
    if language and _open_english_version(adapter):
        return _skip_non_english_form(adapter)
    if language:
        obs.event("job.language_skipped", language=language, url=str(adapter.page.url or "")[:200])
        raise SkipCurrentJob(f"Form dili İngilizce değil ({language}); yerel alım, atlandı")


def _without_form_words(adapter: Any, text: str) -> str:
    """The page's text less the form's own labels and list rows.

    A form asking for "German" with the levels under it is a question, not the
    advert's demand: an English-only job was dropped on its second step
    (2026-12-26).
    """
    from ....language_gate import without_own_languages
    text = without_own_languages(text)
    try:
        words = adapter.page.evaluate("""() => [...document.querySelectorAll(
            'form label, form legend, form option, form [role=option], form th, select option, label[for]')]
            .slice(0, 4000).flatMap(e => String(e.innerText || e.textContent || '').split('\\n'))
            .map(t => t.replace(/\\s+/g, ' ').trim()).filter(t => t && t.length <= 90)""") or []
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "fill.form_words")
        return text
    own = {str(w).casefold() for w in words}
    return "\n".join(line for line in str(text or "").splitlines()
                     if " ".join(line.split()).casefold() not in own)


def _open_english_version(adapter: Any) -> bool:
    """The advert's own English page, when the site publishes one.

    LinkedIn linked the German address of an advert whose head names an
    English alternate (Telekom, 2026-12-25). Once per job, same site only,
    and never while a form is being filled; the page is judged again there.
    """
    if getattr(adapter, "_english_version_tried", False):
        return False
    adapter._english_version_tried = True
    try:
        link = str(adapter.page.evaluate("""() => {
            if (document.querySelector('input[type=file], input[type=email], input[type=password]')) return '';
            const a = [...document.querySelectorAll('link[rel~="alternate"][hreflang]')]
                .find(l => /^en\\b/i.test(l.hreflang));
            if (!a) return '';
            const to = new URL(a.href, location.href);
            return to.host === location.host && to.pathname !== location.pathname && to.pathname.length > 4
                ? to.href : '';
        }""") or "")
        if not link:
            return False
        adapter.page.goto(link, wait_until="domcontentloaded", timeout=30_000)
        adapter.page.wait_for_timeout(1_500)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "fill.english_version")
        return False
    print("      -> ilanın İngilizce sayfası açıldı")
    obs.event("job.english_version_opened", url=link[:200])
    return True


def _job_page_or_form(adapter: Any) -> bool:
    from urllib.parse import urlsplit

    here = urlsplit(str(adapter.page.url or ""))
    job = getattr(adapter, "job", None)
    for value in (getattr(job, "external_url", ""), getattr(job, "final_url", ""), getattr(job, "url", "")):
        target = urlsplit(str(value or ""))
        if target.netloc and target.netloc == here.netloc and target.path.strip("/") and target.path.rstrip("/") == here.path.rstrip("/"):
            return True
    try:
        return bool(adapter.page.evaluate(
            "() => document.querySelectorAll('input[type=file]').length > 0 || "
            "document.querySelectorAll('input:not([type=hidden]):not([type=search]):not([type=checkbox]):not([type=submit]),textarea,select').length >= 3"))
    except Exception:  # noqa: BLE001
        return True


def _form_questions_language(adapter: Any) -> str:
    """The language the form's OWN questions are written in, when not English.

    The page text is the advert, menus and an English cookie banner too: a
    Swedish question list (Kjell & Company), a Spanish consent form
    (Arquetipo) and a French one (Orange Business) read as English and were
    filled (2026-11-26). The question labels and their options are the form.
    Read once per step; frames are part of extract_fields.
    """
    form = getattr(adapter, "form", None)
    if form is None:
        return ""
    # One check per step: a single-page form (softgarden) keeps its URL while
    # step 3 asks the German questions, so the control count is in the key.
    try:
        controls = int(adapter.page.evaluate(
            "() => document.querySelectorAll('input:not([type=hidden]),select,textarea').length") or 0)
    except Exception:  # noqa: BLE001
        controls = -1
    url = (str(adapter.page.url or "").split("#")[0], controls)
    seen = getattr(adapter, "_form_language_checked", None)
    if not isinstance(seen, set):
        seen = set()
        adapter._form_language_checked = seen
    if url in seen:
        return ""
    try:
        fields = list(form.extract_fields() or [])
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "fill.form_questions_language")
        return ""
    if not fields:
        return ""
    seen.add(url)
    from ....language_gate import non_english_labels

    parts: list[str] = []
    for field in fields:
        # A lone consent box speaks the site's legal language, not the form's.
        if "checkbox" in str(getattr(field, "kind", "")).casefold() and len(getattr(field, "options", []) or []) <= 1:
            continue
        parts.append(str(getattr(field, "label", "") or ""))
        parts.extend(str(o or "") for o in list(getattr(field, "options", []) or [])[:12])
    return non_english_labels(" . ".join(parts))
