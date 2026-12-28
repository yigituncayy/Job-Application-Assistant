"""Getting from an advert to an application form.

A posting is not an application, and neither is a career landing page with
questions pre-rendered below the fold.  Something has to be pressed, and which
thing depends entirely on what the page is:

* the form is already on screen        -> press nothing
* a plain Apply CTA is visible         -> press it, fast, before any AI call
* pressing it revealed a form in place -> work that form, do not re-enter
* pressing it revealed a second menu   -> press the real choice once
* nothing here is an application       -> transition, or hand over the tab

That branching is why this is a phase and not a step in a pipeline.  Each entry
below is one of those situations, named, so a new one can be added without
touching the others.

The vetoes matter as much as the finding.  A control that hands the applicant
to a third-party login is not an entry, and a run that pressed one lost the
application: see ``probe/starter.py``.
"""

from __future__ import annotations

import re
import time
from typing import Any

from ..... import obs
from ...exceptions import ManualCheckpoint, SkipCurrentJob
from ...probe.deep_dom import deep_script
from .outcome import PhaseResult, carry_on, repeated_click, restart

NAME = "entry"


# ---------------------------------------------------------------------------
# Before the page is classified: the common case, made fast
# ---------------------------------------------------------------------------

def _apply_href(starter: Any) -> str:
    """The same-site ".../apply/..." address a starter link points to, or ""."""
    try:
        return str(starter.evaluate(
            """el => { const a = el.closest('a[href]'); if (!a) return '';
              const u = new URL(a.href, location.href);
              return /^https?:$/.test(u.protocol) && u.hostname === location.hostname
                && u.href.split('#')[0] !== location.href.split('#')[0]
                && /\\/(apply|application|bewerben|bewerbung)(\\/|$)/i.test(u.pathname) ? u.href : ''; }"""
        ) or "")
    except Exception:  # noqa: BLE001
        return ""


#: 'covered' = a form whose boxes all lie UNDER other page content (its own
#: Apply button unfolds it); 'answered' = a form on top that holds answers.
_FORM_LAYER_JS = r"""() => {
  const x0 = window.scrollX, y0 = window.scrollY;
  const pinned = el => { for (let n = el; n && n !== document.body; n = n.parentElement)
    if (['fixed', 'sticky'].includes(getComputedStyle(n).position)) return true; return false; };
  let verdict = '';
  for (const form of document.querySelectorAll('form')) {
    const boxes = [...form.querySelectorAll('input,textarea')].filter(el => {
      if (el.tagName === 'INPUT' && !['text', 'email', 'tel'].includes(el.type)) return false;
      const r = el.getBoundingClientRect(), s = getComputedStyle(el);
      return r.width > 60 && r.height > 14 && s.visibility !== 'hidden' && s.display !== 'none';
    });
    if (boxes.length < 3) continue;
    let covered = 0, open = 0;
    for (const el of boxes.slice(0, 5)) {
      el.scrollIntoView({block: 'center', behavior: 'instant'});
      const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
      if (!hit || pinned(hit)) continue;
      if (hit === el || form.contains(hit) || hit.contains(form) && hit.tagName === 'LABEL') open += 1;
      else if (!hit.contains(el)) covered += 1;
    }
    if (open && boxes.filter(el => el.value.trim()).length >= 2) { verdict = 'answered'; break; }
    if (!open && covered >= 3) verdict = 'covered';
  }
  window.scrollTo({left: x0, top: y0, behavior: 'instant'});
  return verdict;
}"""


def _form_layer(adapter: Any) -> str:
    try:
        return str(adapter.page.evaluate(_FORM_LAYER_JS) or "")
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.form_layer")
        return ""


_ATS_HOST = re.compile(
    r"(?:^|\.)(?:myworkdayjobs\.com|myworkdaysite\.com|successfactors\.(?:com|eu)|taleo\.net|icims\.com|"
    r"oraclecloud\.com|greenhouse\.io|lever\.co|smartrecruiters\.com|ashbyhq\.com)$"
)


def _direct_ats_link(adapter: Any) -> str:
    """The posting's own link into its ATS, when a chat button stands beside it.

    Intact's "Apply Now" opens Paradox's chat window, which is not a form; the
    link next to it ("Manual Application", aria "Apply directly on WorkDay")
    is the application. Three jobs ended in a loop on the button (2026-12-20).
    """
    try:
        found = adapter.page.evaluate(r"""() => {
          if (!document.querySelector('[class*="ParadoxApply"], script[src*="paradox.ai"]')) return [];
          return [...new Set([...document.querySelectorAll('a[href^="http"]')]
            .filter(a => /\b(apply|application|postuler|bewerb)/i.test((a.innerText || '') + ' ' + (a.getAttribute('aria-label') || '')))
            .map(a => a.href.split('#')[0]))];
        }""") or []
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.direct_ats_link")
        return ""
    from urllib.parse import urlsplit
    links = [u for u in found if _ATS_HOST.search((urlsplit(str(u)).hostname or "").casefold())]
    here = (urlsplit(str(adapter.page.url or "")).hostname or "").casefold()
    if len(links) != 1 or _ATS_HOST.search(here):
        return ""
    return str(links[0])


#: The posting's own line, never a condition ("If you have already applied...").
_ALREADY_APPLIED = re.compile(
    r"(?im)^\s*(?:you(?:'ve|’ve| have)?(?: already)? applied (?:for|to) this (?:job|position|role|vacancy|posting)\b"
    r"|sie haben sich (?:bereits )?(?:am .{4,20} )?(?:auf|für) diese (?:stelle|position) beworben"
    r"|vous avez (?:déjà )?postulé (?:à|pour) (?:ce poste|cet emploi|cette offre))")


def _leave_account_deletion(adapter: Any) -> None:
    """The site put us on its delete-my-account page: nothing here is ours to press.

    GovernmentJobs sends an account whose new Terms of Use were declined from
    every application to AccountSettings#delete (2026-12-25). Accepting those
    terms is the applicant's decision, so the job ends here, untouched.
    """
    url = str(getattr(adapter.page, "url", "") or "")
    if not re.search(r"(?i)account-?_?settings[^#]*#delete|/(?:delete|close|deactivate)[-_]?(?:my[-_]?)?account\b", url):
        return
    obs.event("entry.account_deletion_page", level="WARNING", url=url[:200])
    raise SkipCurrentJob(
        "Site hesap silme sayfasına yönlendirdi; hiçbir şeye basılmadı. Siteye girip yeni kullanım şartlarını "
        "kendin kabul etmen gerekiyor, sonra başvurular açılır.")


def _stop_if_already_applied(adapter: Any) -> None:
    """The second card of a sent job (Airbus, 2026-12-20): "You applied for this
    job on ..." and "View Application", which was opened and filled as a form."""
    try:
        text = str(adapter.page.evaluate("() => String(document.body.innerText || '').slice(0, 6000)") or "")
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.already_applied")
        return
    found = _ALREADY_APPLIED.search(text)
    if found:
        raise SkipCurrentJob(f"Bu ilana zaten başvurulmuş: {found.group(0).strip()}")


def _pass_terms_step(adapter: Any, body: str) -> bool:
    """A wizard's first step that holds only "I agree to the terms" and Next.

    PeopleSoft (a university's portal, 2026-12-25): one ticked box, a step list
    and "Next" in the header. One box is no form and Next is no Apply button,
    so the page was read as a posting without a way in. Once per page text.
    """
    page = adapter.page
    seen = getattr(adapter, "_terms_steps_passed", None)
    if not isinstance(seen, set):
        seen = adapter._terms_steps_passed = set()
    if not body.strip() or body in seen:
        return False
    try:
        boxes = page.locator("input[type=checkbox]:visible")
        others = page.locator(
            "input[type=text]:visible, input[type=email]:visible, input[type=password]:visible,"
            " input[type=radio]:visible, input[type=file]:visible, select:visible, textarea:visible")
        if boxes.count() != 1 or others.count():
            return False
        box = boxes.first
        label = str(box.evaluate(
            "e => [e.title, e.getAttribute('aria-label'), ...[...(e.labels || [])].map(l => l.innerText)].join(' ')") or "")
        if not re.search(r"(?i)\b(?:i|we)\s+(?:\w+\s+){0,3}(?:agree|accept|acknowledge)\b", label):
            return False
        nexts = page.get_by_role("button", name=re.compile(r"^\s*(?:next|continue|proceed)\s*$", re.I))
        target = next((nexts.nth(i) for i in range(min(nexts.count(), 6)) if nexts.nth(i).is_visible()), None)
        if target is None:
            return False
        seen.add(body)
        if not box.is_checked() and box.get_attribute("aria-checked") != "true":
            box.click(timeout=4_000)
            page.wait_for_timeout(700)
        print(f"      [ENTRY] şartlar adımı: '{label.strip()[:60]}' işaretli, Next basılıyor")
        obs.event("entry.terms_step_passed", label=label.strip()[:120])
        adapter.click_and_wait(target, "entry")
        return True
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.terms_step")
        return False


def _leaves_the_open_form(adapter: Any, starter: Any) -> bool:
    """True for a menu link ("Join us") on a page whose own form is open.

    Solita's advert ends in its form (its Apply is an "#apply" link); the menu's
    "Join us" was taken for the entry and the form was left (2026-12-22). A link
    into an application address stays an entry.
    """
    try:
        away = starter.evaluate(
            """el => { const a = el.closest('a[href]'); if (!a) return false;
              const u = new URL(a.href, location.href);
              return /^https?:$/.test(u.protocol) && u.origin + u.pathname !== location.origin + location.pathname
                && !/apply|application|bewerb|postul|candidat|solicit|job|vacan|position|\\d{5}/i.test(u.pathname + u.search); }""")
        return bool(away) and bool(adapter.application_form_already_open())
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.leaves_open_form")
        return False


def _unreachable_embed(frame: Any) -> str:
    """The embed's own address when the page around it lets no click through.

    neros.tech scrolls with its own script: the browser cannot bring the
    Greenhouse frame's buttons into view, every click timed out and the CV and
    phone country were never set (2026-12-25). The same form opens by itself.
    """
    if not re.search(r"greenhouse\.io/(?:[^?]*/)?embed/job_app", str(frame.url or "")):
        return ""
    probe = frame.locator("button:visible, input[type=text]:visible")
    try:
        probe.first.wait_for(state="visible", timeout=6_000)
    except Exception:  # noqa: BLE001 - not drawn: the normal path waits for it
        return ""
    # A page whose scrolling is driven by a script passes this probe at rest and
    # fails later, in the middle of the form (same page, second run).
    try:
        if frame.page.evaluate(
            "() => !!(window.lenis || window.ScrollTrigger || window.ScrollSmoother || window.LocomotiveScroll"
            " || [...document.scripts].some(s => /lenis|ScrollTrigger|ScrollSmoother|locomotive-scroll/i.test(s.src)))"
        ):
            return str(frame.url)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.scripted_scroll")
    last = probe.nth(min(probe.count() - 1, 8))
    for _ in range(2):
        try:
            last.click(trial=True, timeout=1_800)
            return ""
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "entry.unreachable_embed")
    return str(frame.url)


def _board_form(adapter: Any) -> str:
    """The Greenhouse/Ashby form behind an employer page that did not draw it."""
    from ....board_lookup import direct_form, names_board_job

    job = adapter.job
    url = next((str(u) for u in (getattr(job, "posting_url", ""), getattr(job, "external_url", ""), getattr(adapter.page, "url", ""))
                if names_board_job(u)), "")
    if not url:
        return ""
    try:
        # The embedded form arrives after the shell: give it its few seconds.
        for _ in range(8 if "_jid=" in url else 1):
            frame = next((f for f in adapter.page.frames
                          if re.search(r"greenhouse\.io|ashbyhq\.com", str(f.url or ""))), None)
            if frame is not None:
                return _unreachable_embed(frame)
            if adapter.application_form_already_open():
                return ""
            adapter.page.wait_for_timeout(500)
        # The company's own social links name its board when its name does not
        # (Branch's board is "branchmetrics"); the job id and title still decide.
        handles = adapter.page.evaluate("""() => [...new Set([...document.querySelectorAll('a[href]')].map(a =>
            (a.href.match(/(?:linkedin\\.com\\/company|(?:twitter|x|facebook|instagram|github)\\.com)\\/([\\w-]+)/i) || [])[1])
            .filter(Boolean))].slice(0, 8)""")
        return direct_form(url, str(getattr(job, "company", "") or ""), str(getattr(job, "title", "") or ""),
                           list(handles or []))
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.board_form")
        return ""


def _restore_paycor_job(adapter: Any) -> None:
    """Put the job's own query back on the page when a redirect dropped it.

    ``?gnk=job&gni=<id>`` makes Paycor's embed show that one job. Priority Tax
    Relief forwards /careers-new/ to /careers/ without it, so the whole list
    came up and its state filter was answered as the application (2026-12-26).
    ``posting_url`` is read because ``external_url`` follows the redirect.
    """
    from urllib.parse import urlsplit

    original = str(getattr(adapter.job, "posting_url", "") or getattr(adapter.job, "external_url", "") or "")
    here = str(getattr(adapter.page, "url", "") or "")
    wanted = re.search(r"[?&](gni=[0-9a-f]{16,})", original, re.I)
    if not wanted or wanted.group(1) in here or getattr(adapter, "_paycor_restored", False):
        return
    ours, now = urlsplit(original), urlsplit(here)
    if ours.hostname != now.hostname:
        return
    adapter._paycor_restored = True
    try:
        print("      [ENTRY] yönlendirmede düşen ilan numarası sayfaya geri konuyor (Paycor)")
        obs.event("entry.paycor_job_restored", url=here[:200])
        adapter.page.goto(f"https://{now.netloc}{now.path}?{ours.query}", wait_until="domcontentloaded", timeout=60_000)
        for _ in range(16):
            if any("JobIntroduction" in str(f.url or "") for f in adapter.page.frames):
                break
            adapter.page.wait_for_timeout(500)
        adapter.page.wait_for_timeout(1_500)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.paycor_job")


def _resume_taleo_draft(adapter: Any) -> bool:
    """A started Taleo application is continued from "My Jobpage".

    Signed in with a draft, the posting carries no Apply button at all, only
    the tab "My Jobpage"; the page agent pressed skip links instead (Raymond
    James, 2026-12-25). There the job's own row offers "Finish ...".
    """
    page = adapter.page
    if ".taleo.net" not in str(getattr(page, "url", "") or ""):
        return False
    try:
        tab = page.locator('a[id$="myJobPageTabAction"]:visible')
        if not tab.count() or page.locator(
                'a[id*="applyOnline" i]:visible, input[id*="applyOnline" i]:visible, input[value*="Apply" i]:visible').count():
            return False
        title = str(getattr(adapter.job, "title", "") or "")
        tab.first.click(timeout=8_000)
        page.wait_for_load_state("domcontentloaded", timeout=30_000)
        page.wait_for_timeout(2_500)
        target = page.evaluate_handle("""title => {
          const clean = s => String(s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
          const rx = /\\b(finish|complete|continue|resume)\\b.*\\b(submission|draft|application|profile)\\b|^(finish|continue|resume)$/i;
          const links = [...document.querySelectorAll('a,input[type=button],input[type=submit],button')]
            .filter(a => a.offsetParent && rx.test(clean(a.innerText || a.value || a.title)));
          const words = clean(title).split(/[^a-z0-9]+/).filter(w => w.length > 2);
          for (const link of links) {
            let row = link;
            for (let i = 0; i < 8 && row; i++, row = row.parentElement) {
              const text = clean(row.innerText);
              if (words.length && words.every(w => text.includes(w))) return link;
              if (text.length > 900) break;
            }
          }
          return null;
        }""", title).as_element()
        if target is None:
            said = " ".join(str(page.inner_text("body") or "").split())
            print(f"      [ENTRY] Taleo taslağı listede bulunamadı: {said[:500]}")
            return False
        print("      [ENTRY] Taleo taslağı 'My Jobpage' üzerinden sürdürülüyor")
        target.click(timeout=8_000)
        page.wait_for_load_state("domcontentloaded", timeout=30_000)
        page.wait_for_timeout(2_500)
        return True
    except Exception as exc:  # noqa: BLE001 - the normal entry path still runs
        obs.swallowed(exc, "entry.taleo_draft")
        return False


def _resume_adp_application(adapter: Any) -> bool:
    """An ADP application left half-way goes on from "My Applications".

    Its posting only says "Applied" (a dead button) although the employer still
    waits for the rest; the way in was sought among the similar jobs instead
    (2026-12-27). The list's own row offers "View task for <title>".
    """
    page = adapter.page
    here = re.match(r"(https://myjobs\.adp\.com/[^/]+/cx)/job-details\?.*\breqId=(\d+)", str(getattr(page, "url", "") or ""), re.I)
    if not here:
        return False
    try:
        buttons = page.locator("sdf-button:visible,button:visible")
        try:  # the posting draws itself seconds after the page has loaded
            buttons.filter(has_text=re.compile(r"^\s*appl(?:y|ied)\s*$", re.I)).first.wait_for(state="visible", timeout=10_000)
        except Exception:  # noqa: BLE001
            return False
        if not buttons.filter(has_text=re.compile(r"^\s*applied\s*$", re.I)).count():
            return False
        page.goto(f"{here.group(1)}/my-applications", wait_until="domcontentloaded", timeout=30_000)
        rows = page.locator('[aria-label^="View task" i],[aria-label^="View status" i]')
        rows.first.wait_for(state="visible", timeout=15_000)
        title = " ".join(str(getattr(adapter.job, "title", "") or "").casefold().split())
        tasks = page.locator('[aria-label^="View task" i]')
        for index in range(min(tasks.count(), 20)):
            name = " ".join(str(tasks.nth(index).get_attribute("aria-label") or "").casefold().split())
            if name.removeprefix("view task").removeprefix(" for").strip() != title:
                continue
            tasks.nth(index).click(timeout=8_000)
            page.wait_for_url(re.compile(r"/cx/app\?.*reqId=" + here.group(2)), timeout=15_000)
            page.wait_for_timeout(2_500)
            print("      [ENTRY] yarım kalan ADP başvurusu 'My Applications' üzerinden sürdürülüyor")
            obs.event("entry.adp_task_continued", url=str(page.url or "")[:200])
            return True
    except Exception as exc:  # noqa: BLE001 - the normal entry path still runs
        obs.swallowed(exc, "entry.adp_draft")
        return False
    raise SkipCurrentJob("Bu ilana zaten başvurulmuş: ADP 'Applied', bekleyen adım yok")


def _continue_started_application(adapter: Any) -> bool:
    """Say Yes to "Do you want to continue the previous application?", once.

    nCore asks it when an earlier try left a draft of this very posting. The
    page behind the dialog is inert, so no Apply was found, and the page agent
    answered No (2026-12-26).
    """
    if getattr(adapter, "_draft_continued", False):
        return False
    try:
        page = adapter.page
        boxes = page.locator('[role="dialog"]:visible,[role="alertdialog"]:visible,.modal:visible,[class*="popup" i]:visible,.sweet-alert:visible')
        for i in range(min(boxes.count(), 6)):
            box = boxes.nth(i)
            said = " ".join(str(box.inner_text(timeout=800) or "").split())
            if len(said) > 900 or not re.search(
                    r"(?i)\b(?:continue|resume) (?:the|your|a) (?:previous|existing|saved|started|earlier) application\b", said):
                continue
            yes = box.locator("button:visible,a:visible,[role=button]:visible,input[type=button]:visible").filter(
                has_text=re.compile(r"^\s*(?:yes|continue|resume)\b", re.I))
            if not yes.count():
                continue
            adapter._draft_continued = True
            print("      [ENTRY] yarım kalan başvuru sürdürülüyor (Yes)")
            obs.event("entry.draft_continued", url=str(page.url or "")[:200])
            yes.first.click(timeout=5_000)
            page.wait_for_timeout(3_500)
            return True
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "entry.continue_started")
    return False


def _is_open_tab(starter: Any) -> bool:
    """True when the starter is the selected tab of the page being read."""
    try:
        return bool(starter.evaluate(
            "el => { const t = el.closest('[role=\"tab\"]');"
            " return !!t && t.getAttribute('aria-selected') === 'true'; }", timeout=1500))
    except Exception as exc:  # noqa: BLE001 - unreadable: press it as before
        obs.swallowed(exc, "entry._is_open_tab")
        return False


def open_from_landing(run: Any) -> None:
    """Press a visible Apply CTA before paying for anything else.

    Only on the first step, and only when the applicant has not already opened
    the form by hand.  Sets ``run.starter_clicked`` so the phases after this
    know a click happened and the page they are about to read is a NEW one.
    """
    adapter = run.adapter
    _leave_account_deletion(adapter)
    if run.step != 1:
        return
    # THE EMPLOYER'S OWN ADVERT DECIDES TOO. adesso's LinkedIn card read as
    # English, its landing page is German ("sehr gute Deutschkenntnisse"):
    # the engine pressed JETZT BEWERBEN three times for nothing.
    from .fill import _skip_non_english_form
    _skip_non_english_form(adapter)

    # MANUEL SEKME MODU: kullanıcı formu zaten açıp hazırlamış. Yeniden "Apply"
    # aramak hem gereksiz hem riskli -- sticky header'daki bir Apply formu
    # sıfırlayabiliyor ya da başka sayfaya götürüyor.
    if getattr(adapter, "assume_form_open", False):
        if adapter.application_form_already_open():
            print("      -> form zaten açık; Apply araması atlanıyor")
            run.starter_clicked = True
            return
        print("      -> form açık değil; normal Apply akışı")

    _stop_if_already_applied(adapter)
    if _continue_started_application(adapter) or _resume_adp_application(adapter):
        run.starter_clicked = True
        run.safe_url = str(adapter.page.url or run.safe_url)
        return
    _restore_paycor_job(adapter)
    direct = _direct_ats_link(adapter) or _board_form(adapter)
    if direct:
        print(f"      [ENTRY] işverenin kendi ATS formu doğrudan açılıyor: {direct[:110]}")
        obs.event("entry.direct_ats_link", url=direct[:200])
        adapter.page.goto(direct, wait_until="domcontentloaded", timeout=60_000)
        run.starter_clicked = True
        run.safe_url = str(adapter.page.url or run.safe_url)
        return

    started = time.perf_counter()
    starter = adapter._fast_application_starter()
    if starter is None:
        # Embedded ATS content can arrive after the corporate shell is
        # complete. Recheck the whole frame tree before asking AI.
        for _ in range(4):
            adapter.check_cancelled()
            adapter.page.wait_for_timeout(400)
            starter = adapter._fast_application_starter()
            if starter is not None:
                break
    print(f"[PERF] Apply fast-find: {int((time.perf_counter() - started) * 1000)}ms")
    if starter is None:
        if _resume_taleo_draft(adapter):
            run.starter_clicked = True
            run.safe_url = str(adapter.page.url or run.safe_url)
        return
    # APPLY IS A TOGGLE ON SOME PAGES. Eneco draws its form under the banner
    # until Apply is pressed (the button shares the form's container, so it
    # read as "inside the form" and the hidden form was filled and sent without
    # a CV); pressed again, it folds the answered form away (2026-12-12).
    layer = _form_layer(adapter)
    if layer == "answered":
        print("      -> form açık ve cevaplar içinde; Apply'a yeniden basılmıyor")
        return
    if layer != "covered" and adapter._starter_is_inside_active_form(starter):
        return
    if _leaves_the_open_form(adapter, starter):
        print(f"      -> form bu sayfada açık; menü bağlantısına basılmıyor: {adapter._action_label(starter)[:40]}")
        return

    # THE TAB ALREADY OPEN IS NOT A WAY IN. Ashby's "Application" tab on its own
    # /application page was pressed on every pass; when nothing moved the click
    # waited 20 s, and twice of that read as a loop (Fellow, 2026-12-28).
    if layer != "covered" and _is_open_tab(starter):
        print(f"      -> {adapter._action_label(starter)[:40]} sekmesi zaten açık; basılmıyor")
        return

    label = adapter._action_label(starter)
    before_url = str(getattr(adapter.page, "url", "") or "")
    clicked_at = time.perf_counter()
    try:
        adapter.click_application_starter_fast(
            starter, f"{adapter.name} application starter fast"
        )
    except Exception as exc:  # noqa: BLE001 - the slower finder gets a turn
        print(f"      ! fast Apply click retrying normally: {type(exc).__name__}")
        return

    _follow_dead_anchor(adapter, starter, before_url)

    if adapter._is_policy_document_url(str(getattr(adapter.page, "url", "") or "")):
        adapter._recover_from_policy_navigation(before_url or run.safe_url)
        print("      ! starter click reached legal/privacy document; rejected")
        return

    run.starter_clicked = True
    run.safe_url = str(getattr(adapter.page, "url", "") or run.safe_url)
    print(
        f"      -> application starter FAST: {label or 'Apply'} "
        f"({int((time.perf_counter() - clicked_at) * 1000)}ms)"
    )


def _feed_hidden_resume_input(run: Any) -> bool:
    """Give the CV to the method page's own upload choice, once per URL.

    The input is display:none; the page reacts only to its trigger ("Von
    Gerät aus" / "From device"), which opens the OS file chooser. The click
    is made inside expect_file_chooser so no OS window is ever left open.
    """
    adapter = run.adapter
    url = str(getattr(adapter.page, "url", "") or "").split("#")[0]
    fed = getattr(run, "resume_input_fed", None)
    if not isinstance(fed, set):
        fed = run.resume_input_fed = set()
    if url in fed:
        return False
    try:
        resume = str(getattr(getattr(adapter.form, "files", None), "resume", "") or "")
        hidden = adapter.page.locator(
            'form input[type=file][name*="resume" i], form input[type=file][id*="resume" i], '
            'form input[type=file][name*="lebenslauf" i], form input[type=file][name="cv" i], '
            'form input[type=file][id="cv" i]'
        )
        # R&S draws its CV-parse choice in web components with no <form>:
        # rus-upload > input[type=file] beside "Mein Gerät" (2026-12-11).
        if resume and hidden.count() != 1:
            hidden = adapter.page.locator("input[type=file]")
        if not resume or not hidden.count():
            return False
        if int(hidden.first.evaluate("el => el.files ? el.files.length : 0") or 0):
            return False
        trigger = adapter.page.locator("a, button, [role=button], label").filter(
            has_text=re.compile(
                r"^\s*(von ger(ä|a)t aus|mein ger(ä|a)t|my device|from (?:your |my )?(?:device|computer)|vom (?:computer|ger(ä|a)t)"
                r"|depuis (?:votre )?(?:appareil|ordinateur)|desde (?:tu |su )?(?:dispositivo|ordenador)"
                r"|dal (?:dispositivo|computer)|van (?:apparaat|computer))\s*\*?\s*$",
                re.I,
            )
        )
        trigger = trigger.filter(visible=True)
        if not trigger.count():
            # Avature names its choice as each employer likes ("Upload CV",
            # "With resume"); the trigger's own class/id says what it is
            # (Deloitte, Kyndryl, 2026-12-25).
            trigger = adapter.page.locator("a.uploadResumeTriggerFile, #methodButton--file").filter(visible=True)
        if not trigger.count():
            return False
        fed.add(url)
        print(f"      [ENTRY] başvuru yöntemi: CV cihazdan yükleniyor ({resume.split(chr(92))[-1]})")
        with adapter.page.expect_file_chooser(timeout=6_000) as chooser:
            trigger.first.click(timeout=5_000)
        chooser.value.set_files(resume)
        adapter.page.wait_for_timeout(2_000)
        # Avature then shows this door's own Continue, next to the login box
        # that would otherwise be taken for the page's question (Kyndryl).
        go_on = adapter.page.locator("#uploadFileResume").filter(visible=True)
        if go_on.count() == 1:
            here = str(adapter.page.url or "")
            go_on.first.click(timeout=5_000)
            for _ in range(60):
                if str(adapter.page.url or "") != here:
                    break
                adapter.page.wait_for_timeout(250)
        adapter.mark_progress()
        return True
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.feed_hidden_resume_input")
        return False


def _follow_dead_anchor(adapter: Any, starter: Any, before_url: str) -> None:
    """An Apply LINK that did not navigate is followed by its own href.

    OpenText (Phenom): "Apply Now" is <a href=".../apply?jobSeqNo=..."
    target=_self>; the click sat 23 s and the page stayed, so the job-alert
    box beside it ("Email" + two consents) was filled as the application.
    """
    try:
        if str(getattr(adapter.page, "url", "") or "") != before_url:
            return
        # A click that opened a dialog in place did its job.
        if adapter.page.evaluate(
            "() => [...document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]')]"
            ".some(d => { const r = d.getBoundingClientRect(); return r.width > 50 && r.height > 50; })"
        ):
            return
        href = str(starter.evaluate(
            "el => { const a = el.closest('a[href]'); return a ? a.href : ''; }"
        ) or "")
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.follow_dead_anchor")
        return
    if not href.startswith("http") or href.split("#")[0] == before_url.split("#")[0]:
        return
    print(f"      -> Apply bağlantısı gezinmedi; href açılıyor: {href[:100]}")
    try:
        adapter.page.goto(href, wait_until="domcontentloaded", timeout=30_000)
        adapter.page.wait_for_timeout(1_500)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.follow_dead_anchor.goto")


# ---------------------------------------------------------------------------
# The click landed on a chooser, not on the form
# ---------------------------------------------------------------------------

def applies_choice_dialog(run: Any) -> bool:
    """An entry was pressed and what appeared is not an application."""
    return run.starter_clicked and not run.state.form_is_ready


def resolve_choice_dialog(run: Any) -> PhaseResult:
    """Answer an application-choice modal instead of pressing Apply again.

    An unqualified post-click page looks exactly like this: Workday answers
    "Apply" with "Autofill with Resume / Apply Manually / Use My Last
    Application" and the form never appears. Nothing re-read the dialog, so the
    run fell through to the page supervisor, which aimed at the page's own
    Apply button BEHIND the overlay -- answered, never clicked, and spun on one
    URL for ninety seconds.
    """
    adapter = run.adapter
    print(
        "[STARTER-VERIFY] click did not reveal a qualified application form; "
        f"{run.state.why}. Form engine withheld."
    )
    choice = adapter._dialog_application_choice()
    if choice is None:
        return carry_on()
    # THE ROW IS A LINK WITH THE FORM'S OWN ADDRESS. On Workday this click sat
    # 6 s for a row still animating in, failed, and the run then pressed the
    # vanished button for 25 s more -- on nearly every Workday job
    # (2026-12-20). A click that does not land is followed by its href.
    before, target = str(adapter.page.url or ""), _apply_href(choice)
    tabs = len(adapter.page.context.pages)
    try:
        choice.click(timeout=2_500 if target else 6_000, no_wait_after=True)
    except Exception as exc:  # noqa: BLE001 - the normal finders get a turn
        if "click action done" not in str(exc):
            obs.event("entry.choice_click_missed", level="WARNING", tail=str(exc)[-500:], href=target[:200])
            if not target:
                obs.swallowed(exc, "entry.resolve_choice_dialog")
                return carry_on()
    if target:
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and str(adapter.page.url or "") == before \
                and len(adapter.page.context.pages) == tabs:
            adapter.page.wait_for_timeout(100)
        if str(adapter.page.url or "") == before and len(adapter.page.context.pages) == tabs:
            print(f"      [DIALOG] tık sayfayı açmadı; satırın adresine gidiliyor: {target[:90]}")
            try:
                adapter.page.goto(target, wait_until="domcontentloaded", timeout=20_000)
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "entry.choice_href")
    adapter.page.wait_for_timeout(700)
    adapter.mark_progress()
    return restart("başvuru rota seçimi yapıldı")


# ---------------------------------------------------------------------------
# After classification: a CTA that reveals its form in place
# ---------------------------------------------------------------------------

def applies_reveal(run: Any) -> bool:
    """A landing CTA must win over below-fold controls, on the first step only.

    Teamtailor-style career pages keep application questions in the DOM before
    the prominent "Apply here" button is ever activated, so filling what is
    already there would answer a form the site does not consider open.

    Asks ``form_is_open`` rather than the classifier alone, so the answer does
    not depend on whether an earlier phase happened to run first. A page whose
    STRUCTURE already proves it is the application is not a landing page, and
    on one live applytojob.com form the classifier-only test said it was.
    """
    return (
        run.step == 1
        and not run.form_is_open
        and not run.starter_clicked
    )


def reveal_same_page_form(run: Any) -> PhaseResult:
    """Press the landing CTA and work whatever it reveals, without re-entering."""
    adapter = run.adapter
    starter = adapter.find_application_starter()
    if starter is None:
        return carry_on()

    label = adapter._action_label(starter)
    print(f"      -> application starter: {label or 'Apply'}")
    before_url = str(adapter.page.url or "")
    adapter.click_and_wait(
        starter, f"{adapter.name} application starter", scroll_answers=True
    )

    # Same-page ATS forms (BambooHR/Teamtailor/company-hosted) often reveal or
    # scroll the application into view without a URL change. Process what
    # appeared instead of discarding the step and re-running landing logic.
    try:
        adapter.page.wait_for_timeout(350)
        adapter.handle_cookie_banner()
        adapter.check_security(defer_if_form_unfinished=True)
        revealed = adapter.form.extract_fields()

        # Two-stage Apply menus (notably SuccessFactors) reveal a second Apply
        # item rather than the form. Press that revealed choice once.
        if not revealed and str(adapter.page.url or "") == before_url:
            second_stage = adapter.find_revealed_application_choice()
            if second_stage is not None:
                second_label = adapter._action_label(second_stage)
                print(f"      -> application dropdown choice: {second_label or 'Apply Now'}")
                adapter.click_and_wait(
                    second_stage, f"{adapter.name} application dropdown choice"
                )
                adapter.page.wait_for_timeout(450)
                adapter.handle_cookie_banner()
                adapter.check_security(defer_if_form_unfinished=True)
                revealed = adapter.form.extract_fields()

        if revealed:
            first_open = next((f for f in revealed if not f.answered), None)
            if first_open is not None:
                adapter.form.scroll_to_field(first_open.key)
        same_page = str(adapter.page.url or "") == before_url
        print(
            f"      -> application form revealed "
            f"({'same-page' if same_page else 'navigation'}), fields={len(revealed)}"
        )
    except Exception as exc:  # noqa: BLE001 - a revealed form still gets filled
        obs.swallowed(exc, "entry.reveal_same_page_form")

    adapter.mark_progress()
    # Account, entry and hydration phases must see the page the click opened.
    # Continuing with the landing snapshot can click Apply a second time or
    # skip filling the newly revealed form altogether.
    run.starter_clicked = True
    run.supervisor = {}
    run.reobserve()
    if not run.state.form_is_ready:
        from .hydration import wait_for_form_shell

        wait_for_form_shell(run)
    return carry_on()


# ---------------------------------------------------------------------------
# No form here: transition, or hand the tab over
# ---------------------------------------------------------------------------

def _review_step_with_submit(adapter: Any) -> bool:
    """A step bar naming Review/Summary and a visible final Submit button."""
    from ...action_words import SUBMIT_WORDS

    try:
        found = adapter.page.evaluate(
            r"""(words) => {
              const clean = v => String(v || '').replace(/\s+/g, ' ').trim().toLowerCase();
              const visible = el => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
              const text = clean(document.body.innerText).slice(0, 20000);
              if (!/\b(review|summary|zusammenfassung|überprüfen|uberprufen|résumé de la candidature|overzicht|riepilogo|revisar|özet)\b/.test(text)) return false;
              const final = new Set(words.map(clean));
              return [...document.querySelectorAll('button,input[type=submit],[role=button]')]
                .some(b => visible(b) && !b.disabled && final.has(clean(b.innerText || b.value || b.getAttribute('aria-label'))));
            }""",
            [w for w in SUBMIT_WORDS if w not in {"send", "finish"}],
        )
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.review_step")
        return False
    return bool(found)


def _open_choice_in_form(adapter: Any) -> bool:
    """A visible radio group inside a <form> with nothing chosen."""
    try:
        return bool(adapter.page.evaluate(r"""() => {
          const groups = new Map();
          for (const r of document.querySelectorAll('form input[type=radio]')) {
            const box = r.getBoundingClientRect();
            const shown = box.width > 0 || r.labels?.[0]?.getBoundingClientRect().width > 0;
            if (!shown || !r.name) continue;
            groups.set(r.name, (groups.get(r.name) || false) || r.checked);
          }
          return [...groups.values()].some(chosen => !chosen);
        }"""))
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.open_choice")
        return False


def applies_gate(run: Any) -> bool:
    """Only when nothing on this page is an application, by any reading.

    A chat widget or a site search does not turn an advert into an application,
    and neither does a newsletter box. Apply can lead through several sites, so
    this is checked on every step, not only the first.
    """
    return not run.form_is_open and not run.form_started


def _open_menu_way_in(adapter: Any) -> Any:
    """The open menu's own row that leads to the application, if there is one."""
    try:
        rows = adapter.page.locator('[role="menuitem"]:visible').filter(has_text=re.compile(
            r"^\s*(?:proceed|continue|go)\s+to\s+(?:the\s+|your\s+)?application|"
            r"^\s*apply\s+(?:on|at|via)\s+(?:the\s+)?(?:company|employer)(?:'?s)?\s+(?:web)?site\b", re.I))
        return rows.first if rows.count() else None
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.open_menu")
        return None


def _pass_consent_window(run: Any) -> bool:
    """Apply opened a window: tick its consent, then take "fill out manually".

    Digital Recruiters (SEGULA, 2026-12-25): Apply opens an iframe with one
    data-consent tick over "Upload your CV" / "Fill out the CV manually", both
    dead until it is ticked. Nothing there is a form, so Apply was pressed
    again and the job was dropped. Once per address.
    """
    from ...probe.vendor_frames import app_frames

    page = run.adapter.page
    passed = getattr(run, "consent_windows_passed", None)
    if not isinstance(passed, set):
        passed = run.consent_windows_passed = set()
    before = str(page.url or "")
    if before in passed:
        return False
    door_rx = re.compile(
        r"^\s*(?:fill (?:out|in) (?:the |your |my )?(?:cv|resume|form|application)? ?manually|remplir (?:le |mon |votre )?(?:cv|formulaire)?.{0,20}manuellement"
        r"|(?:lebenslauf |formular )?manuell ausf(?:ü|u)llen|rellenar .{0,20}manualmente|compila(?:re)? .{0,20}manualmente)\s*$", re.I)
    for frame in app_frames(page):
        if frame == page.main_frame:
            continue
        try:
            boxes = frame.locator("input[type=checkbox]")
            door = frame.locator("a, button, [role=button]").filter(has_text=door_rx).filter(visible=True)
            if boxes.count() != 1 or not door.count():
                continue
            box_id = boxes.first.get_attribute("id") or ""
            caption = frame.locator(f'label[for="{box_id}"]').first if box_id else frame.locator("label").first
            said = caption.inner_text(timeout=2_000) if caption.count() else ""
            if not re.search(r"(?i)personal data|privacy|terms|gdpr|rgpd|donn(?:é|e)es|datenschutz|datos|dati", said):
                continue
            passed.add(before)
            if not boxes.first.is_checked():
                caption.click(timeout=4_000)
                page.wait_for_timeout(400)
            if not boxes.first.is_checked():
                continue
            print(f"      [ENTRY] başvuru penceresi: onay işaretlendi, elle doldurma seçiliyor ({said.strip()[:60]})")
            obs.event("entry.consent_window", url=before[:200])
            door.first.click(timeout=5_000)
            for _ in range(40):
                if str(page.url or "") != before:
                    break
                page.wait_for_timeout(250)
            run.adapter.mark_progress()
            return True
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "entry.consent_window")
    return False


def _application_mailbox(said: str) -> str:
    """The address applications go to, not the privacy notice's contact."""
    found = []
    for hit in re.finditer(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", said):
        # Shadow text has no spaces between blocks: "jobs@firm.huPurpose",
        # "teamrecruiting@firm.com" (the label before it).
        address = re.sub(r"(?<=[a-z])[A-Z]\w*$", "", hit.group(0))
        address = re.sub(r"^team(?=recruiting@)", "", address)
        name = address.split("@")[0].casefold()
        rank = 0 if re.search(r"recruit|apply|application|bewerb", name) else 1 if re.search(r"career|karriere|jobs?|talent|\bhr\b", name) else 2
        found.append((rank, len(found), address))
    return min(found)[2] if found else "site dialog"


def _stop_if_email_only(adapter: Any, notice: str) -> None:
    """Leave the job when the site takes applications by e-mail only.

    adesso (web component): APPLY NOW opens "By Applying via Email you agree
    ..." -- no form exists; four jobs looped on the button.
    """
    try:
        said = str(adapter.page.evaluate(r"""() => {
          const out = [document.body.innerText || ''];
          const walk = root => { for (const e of root.querySelectorAll('*')) {
            if (e.shadowRoot) { out.push(e.shadowRoot.textContent || ''); walk(e.shadowRoot); } } };
          walk(document);
          return out.join(' ').slice(0, 200000);
        }""") or "")
    except Exception:  # noqa: BLE001
        return
    if re.search(notice, said):
        from ...exceptions import SkipCurrentJob
        raise SkipCurrentJob(f"Email application only: {_application_mailbox(said)}")


def require_entry(run: Any) -> PhaseResult:
    """Move to the application, or stop and say what the page offered instead."""
    adapter = run.adapter
    if _pass_consent_window(run):
        return restart("başvuru penceresinin onayı verildi")
    # "APPLY NOW" CAN OPEN A MENU, NOT THE FORM. TalentHop offers "Step 1:
    # Analyze Resume Match" and "Proceed to Application" (a div role=menuitem);
    # pressing the button again only closed it (2026-12-25).
    proceed = _open_menu_way_in(adapter)
    starter = proceed or adapter.find_application_starter()
    if starter is not None and (proceed or not adapter._starter_is_inside_active_form(starter)):
        label = "Proceed to application" if proceed else adapter._action_label(starter)
        obs.event(
            "form.entry_transition",
            step=run.step, label=label, url=str(adapter.page.url),
        )
        # One press already opened no form; the site's own notice says why. Three
        # more presses took 100 s to reach the same answer (2026-12-26).
        if getattr(run, "starter_clicked", False) or run.step > 1:
            _stop_if_email_only(adapter, r"(?i)\bby applying via e-?mail\b")
        if repeated_click(adapter, label):
            # "Drop us a message at apply@companion.energy - Click to copy
            # email": the way in is a mailbox, the button only copies it.
            address = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", str(label or ""))
            if address:
                from ...exceptions import SkipCurrentJob
                raise SkipCurrentJob(f"Email application only: {address.group(0)}")
            _stop_if_email_only(adapter, r"(?i)\bappl(?:y|ying|ication)\s+(?:via|by|per)\s+e-?mail\b")
            # R&S: "Bewerbung starten" is the section's own anchor; the way in
            # is the hidden CV input below it (2026-12-11).
            if _feed_hidden_resume_input(run):
                return restart("CV başvuru yöntemi girişine verildi")
            raise ManualCheckpoint(
                f"Aynı giriş düğmesi sayfayı değiştirmiyor: {label}",
                code="action_loop", recoverable=False,
            )
        # THE START BUTTON CAN BE THE FORM'S OWN NEXT. Eurobank's first step
        # is one privacy Yes/No inside the application <form>, then "Start your
        # application"; pressed with the question empty it did nothing, and the
        # loop went on to Google's one-tap sign-in (2026-12-11).
        if re.match(r"(?i)\s*(?:start|begin|continue)\b.*\bappl", str(label or "")) \
                and _open_choice_in_form(adapter) and not run.supervisor.get("reclassified"):
            run.classify_as_form("unanswered question before the start button")
            print(f"      [ENTRY] '{label}' öncesi formda cevapsız soru var; önce form doldurulur")
            return carry_on()
        print(f"      [ENTRY] başvuru formuna geçiliyor: {label}")
        # A notice layer over the posting swallows the click (eightfold's
        # privacy backdrop): clear it first, once per page.
        before, target = str(adapter.page.url or ""), _apply_href(starter)
        tabs = len(adapter.page.context.pages)
        try:
            from .action import _close_notice_modal
            # Not the dialog the starter itself stands in ("Start Your
            # Application": closing it removed the button about to be pressed).
            if not starter.evaluate_all(deep_script(
                "els => { const s = window.__EAA.surface(); return !!(s && els[0] && s.contains(els[0])); }"
            )):
                _close_notice_modal(adapter)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "entry.close_notice_before_starter")
        adapter.click_application_starter_fast(
            starter, f"{adapter.name} entry {run.step}"
        )
        # A LINK THAT NAMES THE FORM'S ADDRESS IS FOLLOWED TO IT. TÜV's
        # "Direct application" (/apply/...) is a client-side route that took
        # seconds; the next pass pressed "Apply now" over it and the menu
        # opened and closed until the loop guard (2026-12-12).
        if target and str(adapter.page.url or "") == before:
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline and str(adapter.page.url or "") == before \
                    and len(adapter.page.context.pages) == tabs:
                adapter.page.wait_for_timeout(250)
            if str(adapter.page.url or "") == before and len(adapter.page.context.pages) == tabs:
                print(f"      [ENTRY] tık sayfayı açmadı; düğmenin adresine gidiliyor: {target[:90]}")
                obs.event("entry.href_followed", url=target[:300])
                try:
                    adapter.page.goto(target, wait_until="domcontentloaded", timeout=20_000)
                except Exception as exc:  # noqa: BLE001
                    obs.swallowed(exc, "entry.href_followed")
        return restart(f"giriş aksiyonu: {label}")

    # A METHOD PAGE WHOSE WAY IN IS THE CV ITSELF. Frequentis / R&S offer
    # "Von Gerät aus" over a display:none input#resumeFile: no field, no Apply
    # button, and "Ohne Lebenslauf" is refused. Feeding that input is the step.
    if _feed_hidden_resume_input(run):
        return restart("CV başvuru yöntemi girişine verildi")

    # A FORM STILL LOADING IS NOT A PAGE WITHOUT ONE.
    #
    # FERCHAU's Salesforce form is fetched only after cookie consent and shows
    # "Das Formular wird geladen ..." for several seconds; this gate had already
    # handed the tab over. Once per URL, give the page a bounded window to mount
    # its controls; it returns the moment any appear.
    url = str(getattr(adapter.page, "url", "") or "")
    # A single-page wizard keeps one URL for every step (Workday
    # .../apply/applyManually: My Information, My Experience, Application
    # Questions). Keyed on the URL alone, the wait was spent on the first step
    # and "Application Questions", still mounting, read as a page with no form.
    try:
        heading = str(adapter.page.evaluate(
            "() => [...document.querySelectorAll('h1,h2,h3,[role=heading]')]"
            ".filter(h => h.offsetParent && (h.innerText || '').trim())"
            ".slice(0, 3).map(h => h.innerText.trim().slice(0, 60)).join(' | ')"
        ) or "")
    except Exception:  # noqa: BLE001
        heading = ""
    # OUR OWN NEXT BROUGHT US HERE. After My Experience the Workday adapter
    # stands on "Application Questions" while no generic fill has run yet, so
    # the step was hunted for an Apply button for 25 s and re-read from the
    # start (CIBC, Morgan Stanley, 2026-12-26; 27 times this month).
    if getattr(adapter, "_own_next_pressed", False):
        try:
            questions = [f for f in adapter.form.extract_fields() if f.kind != "hidden"]
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "entry.own_next")
            questions = []
        obs.event("entry.own_next", questions=len(questions), heading=heading[:120],
                  state=run.state.why if run.state else "")
        if questions:
            run.classify_as_form("own Next led to a page with questions")
            run.form_started = adapter._application_form_started = True
            return restart("sihirbazın sonraki adımı form olarak okunacak")
    wait_key = f"{url}|{heading}"
    if url and wait_key not in run.entry_hydration_waited:
        run.entry_hydration_waited.add(wait_key)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            adapter.check_cancelled()
            adapter.page.wait_for_timeout(400)
            if run.reobserve().fields:
                obs.event("form.late_mount", url=url[:300])
                return restart("form geç yüklendi; sayfa yeniden okunacak")
            # Workday's "Start Your Application" lands on a Sign In screen
            # (Google / "Sign in with email", no box) a few seconds after the
            # probe: the wall arrived late, the account gate must see it.
            check_wall = getattr(adapter, "_page_is_account_wall", None)
            if callable(check_wall) and check_wall():
                obs.event("account.late_wall", url=url[:300])
                return restart("hesap duvarı geç yüklendi; giriş kapısı işlenecek")

    # A WIZARD LEFT ON ITS REVIEW STEP IS THE APPLICATION. Sanofi and Roche
    # (Phenom) end in a "Review" summary that holds no field, only the final
    # Submit; a run started there found "no form, no entry" and stopped on a
    # finished application. A step bar naming Review plus a visible final
    # Submit is the form's last page.
    # A CHECKLIST HUB HAS NO FIELDS OF ITS OWN: its sections are links
    # (CoreHR "Qualification Details | Mandatory"). Open the next one.
    try:
        if adapter.form._open_next_hub_section():
            run.form_started = adapter._application_form_started = True
            return restart("özet merkezinde bölüm açıldı")
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "entry.hub_section")

    if _review_step_with_submit(adapter):
        run.classify_as_form("review step with final submit")
        run.form_started = adapter._application_form_started = True
        print("      [ENTRY] özet (Review) adımı: başvurunun son sayfası")
        return restart("review adımı form olarak okunacak")

    # Ne form ne de giriş aksiyonu var. Sayfa başvuranın konumunu reddediyorsa
    # bu bir checkpoint değil, kapalı bir kapıdır: recovery de manuel yardım da
    # aynı cümleyi bulur.
    adapter.check_location_blocked(allow_dead_end=True)

    # A SERVER HICCUP ASKS FOR A REFRESH. Jabil's Workday answered "Something
    # went wrong. Please refresh the page and then try again." and the job
    # was dropped as having no entry. One reload per page, then re-read.
    try:
        body = str(adapter.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 4000)") or "")
    except Exception:  # noqa: BLE001
        body = ""
    if re.search(r"(?i)something went wrong|please refresh the page|bitte laden sie die seite neu|"
                 r"une erreur (?:s'est produite|est survenue)|se produjo un error|si [eè] verificato un errore|"
                 r"er is iets misgegaan|coś poszło nie tak|bir hata olu[sş]tu", body):
        reloaded = getattr(adapter, "_refresh_retried_urls", None)
        if not isinstance(reloaded, set):
            reloaded = adapter._refresh_retried_urls = set()
        here = str(adapter.page.url or "")
        if here not in reloaded:
            reloaded.add(here)
            print("      [ENTRY] sayfa 'yenileyin' hatası verdi; bir kez yenilenip yeniden okunuyor")
            obs.event("entry.refresh_retry", url=here[:200])
            try:
                adapter.page.reload(wait_until="domcontentloaded", timeout=45_000)
                adapter.page.wait_for_timeout(2500)
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "entry.refresh_retry")
            return restart("sayfa yenilendi")

    # What the page DID offer is the only useful thing to say here, and the
    # refusals are usually the answer: a page whose every apply-shaped control
    # is a third-party login has no entry we are willing to take.
    # A notice dialog over the form (BEKO's policy text) hides every field.
    from .action import _close_notice_modal, success_modal_result
    succeeded = success_modal_result(adapter)
    if succeeded is not None:
        return succeeded
    if _close_notice_modal(adapter):
        return restart("açık bilgi penceresi kapatıldı")
    # Apply went to Google's account chooser (Google Careers, Primetag).
    account_flow = getattr(adapter, "account_flow", None)
    if account_flow is not None and account_flow.pick_google_account():
        return restart("Google hesabı seçildi")
    # Taleo's privacy statement before the application (Cognizant: "I Confirm"
    # / "Back to Home") is the way in, not a dead end.
    if account_flow is not None and account_flow._accept_agreement_page(adapter.click_and_wait):
        return restart("gizlilik sözleşmesi kabul edildi")

    # THE PAGE NAMES ITS WAY IN. UniCredit after sign-in: 'Click on "Continue"
    # to go on with your application' and only Continue/Cancel (2026-11-11).
    named = re.search(
        r"(?i)\b(?:click|press|select|tap)\s+(?:on\s+)?(?:the\s+)?[\"'‘’“”«]([^\"'‘’“”»\n]{2,40})[\"'‘’“”»]"
        r"(?:\s+button)?\s+to\s+(?:go on|continue|proceed|start|begin|open)\b[^.\n]{0,30}\bapplication\b", body)
    tried = getattr(adapter, "_page_named_entry", None)
    if named and tried != str(adapter.page.url or ""):
        adapter._page_named_entry = str(adapter.page.url or "")
        try:
            target = adapter.page.get_by_role("button", name=re.compile(rf"^\s*{re.escape(named.group(1).strip())}\s*$", re.I)).first
            if not target.count():
                target = adapter.page.get_by_role("link", name=re.compile(rf"^\s*{re.escape(named.group(1).strip())}\s*$", re.I)).first
            if target.count():
                print(f"      [ENTRY] sayfanın söylediği giriş düğmesi: '{named.group(1).strip()}'")
                obs.event("entry.page_named_button", label=named.group(1).strip()[:60])
                adapter.click_and_wait(target, "entry")
                return restart("sayfanın adını verdiği düğme basıldı")
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "entry.page_named_button")

    if _pass_terms_step(adapter, body):
        run.form_started = adapter._application_form_started = True
        return restart("sihirbazın şartlar adımı geçildi")

    for row in (run.state.refused_entries if run.state else [])[:4]:
        print(f"      [ENTRY-VETO] {row['refused']}: {row['text'][:60]}")
    raise ManualCheckpoint(
        "Başvuru formu henüz açılmadı; güvenilir giriş aksiyonu bulunamadı.",
        code="application_entry_not_found",
    )
