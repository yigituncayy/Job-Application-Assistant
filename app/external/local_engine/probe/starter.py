"""Find the control that OPENS an application, and refuse the ones that do not.

Three rules decide everything here.

1. The scan reads the composed tree.  A component-based ATS keeps its buttons
   inside shadow roots exactly like its inputs, so a light-DOM scan can see the
   page furniture and miss the real CTA.

2. The page measures, Python judges.  The browser returns geometry and where a
   control sits in the document; every decision about what a label MEANS is
   made here, against :mod:`action_words`.  The old scan carried its own inline
   JavaScript vocabulary, which is how it came to be missing two things at
   once: it did not know SmartRecruiters writes "I'm interested" instead of
   "Apply", and its blocklist of vendor names had "indeed" and "linkedin" but
   not "seek".  On a live posting that combination found no way in at all, and
   on the application page it found "Apply with SEEK" and pressed it.

3. Nothing apply-shaped is clicked without passing the vetoes first.  A label
   that hands the applicant to a third party, returns to the job list, or
   reports an application that has already been sent is refused by name and the
   refusal is printed.
"""

from __future__ import annotations

import re
from typing import Any

from ..action_words import (
    APPLY_STEM_WORDS,
    is_apply_entry,
    is_completed_state,
    is_decoy,
    is_non_application,
    is_submit,
    is_third_party_apply,
)
from .deep_dom import eval_deep, live_scopes
from .selectors import ACTION_SELECTOR

#: How confident the score has to be before we click anything.
MIN_STARTER_SCORE = 80

#: A whole-label match is near-certain; a stem match only earns a look.
EXACT_SCORE = 220
STEM_SCORE = 120

_STEM_RE = re.compile(
    "|".join(re.escape(word) for word in sorted(set(APPLY_STEM_WORDS), key=len, reverse=True)),
    re.I,
)

#: Structural facts only.  No word list, no verdict.
_SCAN_JS = (
    r"""
    () => {
      const E = window.__EAA;
      for (const el of E.deepQueryAll('[data-eaa-starter]')) {
        el.removeAttribute('data-eaa-starter');
      }
      const out = [];
      // A CTA behind an open modal is not a way in: the click is
      // intercepted, and forcing it lands on the backdrop, which closes the
      // very dialog the previous click opened.
      const S = E.surface();
      for (const el of E.deepQueryAll(ACTIONS)) {
        if (out.length >= 120) break;
        if (!E.live(el, 40, 18, S) || !E.enabled(el)) continue;
        // A TOGGLE WHOSE MENU IS OPEN IS NOT THE WAY IN; ITS MENU ROW IS.
        // SuccessFactors (ADB SAFEGATE) draws "Apply now ▾" over a menu
        // holding "Apply Now"; the toggle was pressed again and again.
        const open = el.getAttribute('aria-expanded') === 'true'
          || (/dropdown-toggle/.test(String(el.className || ''))
              && el.parentElement && /\b(open|show)\b/.test(String(el.parentElement.className || '')));
        if (open) continue;
        const href = E.clean(el.getAttribute && el.getAttribute('href'));
        // Jobylon paints "I'm interested" as an unreadable placeholder over
        // /applications/jobs/<id>/create/: the address is the label (2026-12-28).
        const text = E.actionText(el)
          || (/\/applications?\/(?:[^\/?#]+\/){0,3}(?:create|new)\/?(?:[?#]|$)/i.test(href || '') ? 'Apply now' : '');
        if (!text || text.length > 90) continue;
        const rect = el.getBoundingClientRect();
        el.setAttribute('data-eaa-starter', String(out.length));
        out.push({
          text,
          href,
          index: out.length,
          // The page's own wrapper is not chrome: Thinkproject's <body
          // class="langid_eng menuid_0"> made every control "menu" and
          // "Apply now!" scored 73, so no job on that platform was opened.
          chrome: (() => {
            const hit = E.closestDeep(el, 'nav,header,footer,[role="navigation"],[class*="menu" i],[class*="nav" i]');
            if (!hit) return false;
            if (/^(BODY|HTML|MAIN)$/.test(hit.tagName)) return false;
            // A BUTTON BAR IS NOT THE SITE'S FOOTER. DMG MORI's job posting
            // puts "Online-Bewerbung" and "back to overview" in a sticky
            // <footer id="bite_button_control_footer">; a site footer or
            // header carries the site's many links.
            const links = hit.querySelectorAll('a[href],button,[role="button"]').length;
            if (links <= 4) return false;
            if (/^(nav|header|footer)$/i.test(hit.tagName) || hit.getAttribute('role') === 'navigation') return true;
            return /(^|[\s_-])(menu|nav|navbar|navigation|menubar|topnav|mainnav)($|[\s_-])/i.test(String(hit.className || ''))
              || /(^|[\s_-])(menu|nav)[a-z]*($|[\s])/i.test(String(hit.className || '')) && !/\d/.test(String(hit.className || ''));
          })(),
          content: Boolean(E.closestDeep(el, 'main,[role="main"],[class*="job" i],[class*="career" i],[class*="vacan" i]')),
          wide: rect.width > 120,
          onscreen: rect.top > 40 && rect.top < innerHeight * 1.4,
        });
      }
      return out;
    }
    """
).replace("ACTIONS", repr(ACTION_SELECTOR))

#: An href that leads somewhere an application cannot be.
_BAD_HREF = re.compile(
    # Siemens' footer "disability accommodation" form was taken for the job's
    # (required "Comments", 2026-11-03).
    r"privacy|terms|legal|cookie|policy|accommodation|/login|/signin|/sign-in|oauth|authorize"
    r"|datenschutz|dsgvo|impressum|gizlilik|kvkk|privacidad|confidentialite"
    # A sign-out link often carries no text of its own (an icon, a caret);
    # its href always says what it does.
    r"|/logout|/signout|/sign-out|/log-out|/logoff|logout=|signout=",
    re.I,
)


#: The ATS vendor's own credit ("Powered by Teamtailor", "Sistema de
#: monitoramento de candidatos da Teamtailor"): a link to the vendor's sales
#: site. Its text carries an apply stem ("candidat") and its tracking query a
#: "career" word, so it scored as the way in and the run filled the vendor's
#: demo-request form (axianstechtalent, 2026-10-14).
_VENDOR_CREDIT_TEXT = re.compile(
    r"powered by|applicant tracking|candidate tracking|tracking system|recruiting software"
    r"|recruitment software|career site by|karriereseite von|bewerbermanagement"
    r"|monitoramento de candidatos|seguimiento de candidatos|suivi des candidat|desenvolvido por"
    r"|bereitgestellt von|réalisé par|realizzato da",
    re.I,
)
_VENDOR_CREDIT_HREF = re.compile(r"utm_(?:campaign|content|medium)=(?:powered[-_]?by|referral)", re.I)


#: The employer's mailing list, not a job: CNH's header "JOIN US" leads to
#: SuccessFactors' lead form ("/lp/Data Capture/"), which was filled as the
#: application (2026-12-12). "/talentcommunity/apply/<id>" is a real one.
_TALENT_POOL_HREF = re.compile(
    # "...apply anyway through our spontaneous application form": the link's
    # words are only "application form", its address says whose (2026-12-26).
    r"/(?:[\w-]*-)?(?:spontaneous|unsolicited|speculative)-application|candidatur[ae]-spontane[ae]|initiativbewerbung|"
    r"/lp/data(?:%20|[ +_-])?capture|/(?:join[-_]?(?:our[-_]?|the[-_]?)?)?talent[-_]?(?:community|network|pool)(?=[/?#]|$)(?!/apply)|[?&]applytype=jtc\b", re.I,
)


_LEGAL_TEXT = re.compile(
    r"datenschutz|privacy|gdpr|dsgvo|impressum|imprint|gizlilik|kvkk|aydinlatma|aydınlatma"
    r"|privacidad|confidentialit|informativa|cookie|nutzungsbedingungen|terms of use"
    r"|terms and conditions|conditions g[eé]n[eé]rales",
    re.I,
)


def leads_to_another_posting(href: str) -> bool:
    """The link opens a talent pool or a spontaneous application, not this job."""
    return bool(href and _TALENT_POOL_HREF.search(str(href)))


_JOB_ID_PARAM = re.compile(r"[?&](gh_jid|ashby_jid|jobseqno|jobid|job_id|reqid|requisitionid|vacancyid|postingid)=([\w-]+)", re.I)
_ROLE_NOUN = re.compile(
    r"\b(?:engineer|ingenier[oa]|ing[eé]nieur|specialist|especialista|technician|t[eé]cnico|technicien|administrator|administrador|"
    r"analyst|analista|developer|desarrollador|consultant|consultor|manager|gerente|architect|arquitecto|coordinator|scientist|designer)\b", re.I)
_APPLY_VERB = re.compile(
    r"\b(?:apply|bewerb\w*|sollicit\w*|postul\w*|candidat\w*|aplic(?:a|ar|á)|aplikuj\w*|ba[sş]vur\w*|jelentkez\w*|s[oø]g|interested|"
    r"interess\w*|(?:application|application form) (?:for|to))\b", re.I)


def names_other_job(text: str, href: str = "", page_url: str = "") -> bool:
    """The control is another posting's card: its own job id, or a job title.

    Orion's closed posting showed the job list; "Aplications Support Engineer -
    Hibrido (CDMX)" was pressed as the way in and a Mexican job's form opened
    (2026-12-26).
    """
    here = {k.casefold(): v for k, v in _JOB_ID_PARAM.findall(str(page_url or ""))}
    if any(here.get(k.casefold(), v) != v for k, v in _JOB_ID_PARAM.findall(str(href or ""))):
        return True
    return bool(_ROLE_NOUN.search(text) and not _APPLY_VERB.search(text) and not is_apply_entry(text))


def refuse_reason(text: str, href: str = "", page_url: str = "") -> str:
    """Why this control must not be pressed to enter an application, or ""."""
    # A FORM'S OWN SUBMIT IS NOT A WAY IN.
    #
    # "Submit Application" carries the stem "application", so it scored as an
    # apply-shaped control and only `_starter_is_inside_active_form` stood
    # between the scan and pressing it. Observed on a live applytojob.com page
    # that IS the form: the entry scan's best candidate was the button that
    # sends it. One veto by name is cheaper than one guard that has to work.
    if is_submit(text) and not is_apply_entry(text):
        return "form_submit"
    # A NOTICE FOR APPLICANTS IS NOT THE APPLICATION. FERCHAU's footer link
    # "Datenschutzhinweisen für Bewerbende" carries the stem "bewerb" and was
    # pressed as the way in; the run then sat on the privacy page.
    if _LEGAL_TEXT.search(text):
        return "legal_document"
    # A JUMP LINK TO A SECTION IS NOT THE WAY IN. TÜV's "Application process"
    # (#applicationProcess) was pressed instead of "Direct application".
    if re.match(r"\s*#[\w-]{2,}", str(href or "")) and not is_apply_entry(text):
        return "in-page section link"
    if href and _TALENT_POOL_HREF.search(str(href)):
        return "talent pool sign-up"
    if _VENDOR_CREDIT_TEXT.search(text) or (href and _VENDOR_CREDIT_HREF.search(href)):
        return "vendor_credit"
    if is_third_party_apply(text):
        return "third_party_channel"
    if is_decoy(text):
        return "decoy"
    # A WHOLE APPLY LABEL IS NOT FURNITURE. Danish "Søg" is "search", but
    # "Søg Job" on Salling's posting is its only Apply; the word veto refused it.
    if is_non_application(text) and not is_apply_entry(text):
        return "site_furniture"
    if is_completed_state(text):
        return "already_done"
    # "APPLICATIONS" NAMES A LIST OR A THING, NOT THE WAY INTO ONE. K2's
    # SuccessFactors skill chip "Oracle (Applications) Informative entry" and
    # its read-only "View Applications" were pressed as Apply (2026-11-25).
    if re.search(r"(?i)\bapplications\b|\binformative entry\b", text) and not is_apply_entry(text):
        return "not_an_entry"
    # AN IT SUBJECT IS NOT THE WAY IN. CSC's saved skill tile "Application
    # Hosting" was pressed as Apply, 21 s lost (2026-12-22).
    subject = re.search(r"(?i)\bapplication (?:hosting|support|servers?|security|management|engineer\w*|develop\w*"
                 r"|deployment|monitoring|maintenance|performance|architect\w*|delivery|admin\w*|analyst|packaging)\b", text)
    if subject and not _STEM_RE.search(text[:subject.start()] + text[subject.end():]):
        return "not_an_entry"
    if names_other_job(text, href, page_url):
        return "other_posting"
    # AN APPLY THAT GOES THROUGH THE SITE'S LOGIN AND COMES BACK IS THE WAY
    # IN. ELMO's only "Apply" is /login/?redirectURL=<the form>; vetoed, the
    # nav link "Application Disclosure" was pressed three times instead.
    login_gate = bool(
        href and is_apply_entry(text)
        and re.search(r"/log-?in|/sign-?in", href, re.I)
        # Siemens Energy (Avature): the only "Apply" is /jobs/Login?folderId=296290
        # -- the posting id instead of a redirect (4 jobs stopped, 2026-10-30).
        and re.search(r"[?&](?:redirect\w*|return\w*|next|continue\w*|target"
                      r"|folderid|jobid|job_id|reqid|requisitionid|jobseqno|postingid|vacancyid)=", href, re.I)
        and not re.search(r"/logout|/signout|/sign-out|/log-out|logout=|signout=", href, re.I)
    ) or bool(
        # iCIMS names the posting in the path: /jobs/19804/<title>/job/login is
        # its ordinary Apply; refused, a job-alert box was filled (2026-12-27).
        href and is_apply_entry(text)
        and re.search(r"/jobs?/\d{3,}/(?:[^?#]*/)?(?:log-?in|sign-?in)(?:[/?#]|$)", href, re.I)
    )
    if href and _BAD_HREF.search(href) and not login_gate:
        return "leaves_application"
    # THE SITE'S HOME LINK IS NOT A WAY IN. HR4's logo is <a href="/"
    # aria-label="HR4 CanadaOne Auto - Apply Careers">: pressed from a filled
    # application, it left for the login page (CanadaOne).
    home_path = re.sub(r"^[a-z]+://[^/]+", "", str(href or "").strip(), flags=re.I).split("?")[0].split("#")[0]
    if href and not re.match(r"\s*#", str(href)) and re.fullmatch(r"(/?|\./|/[a-z]{2}(-[a-z]{2})?/?)", home_path, re.I):
        return "home_link"
    return ""


def _score(row: dict[str, Any]) -> int:
    """Structural confidence, once the label has already been accepted."""
    text = str(row.get("text") or "")
    if is_apply_entry(text) or re.search(
            r"/applications?/(?:[^/]+/){0,3}(?:create|new)/?$",
            re.split(r"[?#]", str(row.get("href") or ""), maxsplit=1)[0], re.I):
        score = EXACT_SCORE
    elif _STEM_RE.search(text):
        score = STEM_SCORE
    else:
        return -1
    if row.get("chrome"):
        score -= 180
    if row.get("content"):
        score += 28
    # The path, not the tracking query: "utm_source=career-site" is not a job.
    href_path = re.split(r"[?#]", str(row.get("href") or ""), 1)[0]
    if re.search(r"apply|application|career|job|interest", href_path, re.I):
        score += 20
    if row.get("wide"):
        score += 8
    if row.get("onscreen"):
        score += 5
    # Oracle's "Welcome Back" screen lies over the posting: its "USE PROFILE
    # FROM <date>" is the way on, the posting's APPLY NOW below it restarts
    # the same screen (Lapp, 2026-12-21).
    if re.match(r"(?i)\s*use (?:my )?profile\b", text):
        score += 40
    return score


def scan_application_starters(page: Any) -> list[dict[str, Any]]:
    """Every apply-shaped control on the page, ranked, with its verdict.

    Returned for logging as much as for clicking: when a run ends in
    ``application_entry_not_found`` the operator needs to see what WAS on the
    page and why each candidate was refused.
    """
    found: list[dict[str, Any]] = []
    for scope in live_scopes(page):
        rows = eval_deep(scope, _SCAN_JS, default=[]) or []
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            score = _score(row)
            if score < 0:
                continue
            text = str(row.get("text") or "")
            found.append({
                "text": text,
                "score": score,
                "index": int(row.get("index") or 0),
                "scope": scope,
                "refused": refuse_reason(text, str(row.get("href") or ""), str(getattr(page, "url", "") or "")),
            })
    found.sort(key=lambda row: -row["score"])
    return found


def find_application_starter(page: Any) -> tuple[Any, str, list[dict[str, Any]]]:
    """Best clickable application entry, its label, and the full scan.

    ``(None, "", scan)`` when nothing on the page is a trustworthy way in.  The
    scan is returned either way so the caller can say what it saw.
    """
    scan = scan_application_starters(page)
    for row in scan:
        if row["refused"] or row["score"] < MIN_STARTER_SCORE:
            continue
        locator = row["scope"].locator(
            f'[data-eaa-starter="{row["index"]}"]'
        ).first
        try:
            if locator.count() and locator.is_visible() and locator.is_enabled():
                return locator, row["text"], scan
        except Exception:  # noqa: BLE001 - the node may have re-rendered
            continue
    return None, "", scan


#: A listing page: several cards, each with its own Apply. The card that
#: carries THIS job's title owns the way in.
_LISTING_JS = r"""
(title) => {
  const E = window.__EAA;
  const norm = s => String(s || '').toLowerCase().normalize('NFKD')
    .replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
  for (const el of E.deepQueryAll('[data-eaa-listing-starter]')) el.removeAttribute('data-eaa-listing-starter');
  const want = norm(title);
  if (want.length < 4) return null;
  const S = E.surface();
  const actions = E.deepQueryAll(ACTIONS).filter(el => E.live(el, 20, 12, S) && E.enabled(el));
  const applies = actions.filter(el => APPLY_RX.test(String(E.actionText(el) || '').trim()));
  if (applies.length < 2) return null;
  const titles = E.deepQueryAll('h1,h2,h3,h4,h5,h6,a,[class*="title" i],[role="heading"]')
    .filter(el => E.live(el, 10, 8, S) && norm(el.innerText || el.textContent) === want);
  for (const t of titles) {
    for (let n = t.parentElement, d = 0; n && d < 8; n = n.parentElement, d++) {
      const inside = applies.filter(a => E.containsDeep(n, a));
      if (inside.length === 1) {
        inside[0].setAttribute('data-eaa-listing-starter', '1');
        return String(E.actionText(inside[0]) || 'Apply');
      }
      if (inside.length > 1) break;
    }
  }
  const link = titles.find(t => t.tagName === 'A' && t.getAttribute('href'));
  if (link) {
    link.setAttribute('data-eaa-listing-starter', '1');
    return String(link.innerText || title);
  }
  return null;
}
""".replace("ACTIONS", repr(ACTION_SELECTOR)).replace(
    "APPLY_RX",
    r"/^(apply|apply now|apply here|apply for this (?:job|position)|bewerben|jetzt bewerben"
    r"|postuler|solicitar|candidatar|candidati|solliciteer|solliciteren|aplikuj|ans[oö]k|ba[sş]vur)$/i",
)


def find_listing_card_starter(page: Any, title: str) -> tuple[Any, str]:
    """On a page listing several jobs, the Apply of the card titled ``title``.

    Right Fit's home page lists 17 jobs, each card with "Learn more" and
    "Apply now"; the first apply-shaped control on the page belongs to
    whichever job happens to be listed first.
    """
    if not str(title or "").strip():
        return None, ""
    for scope in live_scopes(page):
        label = eval_deep(scope, _LISTING_JS, str(title), default=None)
        if not label:
            continue
        locator = scope.locator('[data-eaa-listing-starter="1"]').first
        try:
            if locator.count() and locator.is_visible():
                return locator, str(label)
        except Exception:  # noqa: BLE001 - the node may have re-rendered
            continue
    return None, ""
