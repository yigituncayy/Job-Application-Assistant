"""Find the control that OPENS an application, and refuse the ones that do not.

Two rules decide everything here.

1. The scan reads the composed tree.  A component-based ATS keeps its buttons
   inside shadow roots exactly like its inputs, so a light-DOM scan can see the
   page furniture and miss the real CTA.

2. The vocabulary lives in :mod:`action_words`, on the Python side.  The old
   scan carried its own inline JavaScript blocklist -- ``indeed|linkedin|
   facebook`` -- which is a list of vendor names, and there is always one more
   vendor.  A live run met "Apply with SEEK", which was in no list, pressed it,
   and left the employer's site.  Ranking happens in the page; judgement
   happens here, against the one dictionary every other matcher uses.
"""

from __future__ import annotations

from typing import Any

from ..action_words import (
    is_completed_state,
    is_decoy,
    is_non_application,
    is_third_party_apply,
)
from .deep_dom import eval_deep, iter_scopes
from .selectors import ACTION_SELECTOR

#: How confident the structural score has to be before we click anything.
MIN_STARTER_SCORE = 80

_SCAN_JS = (
    r"""
    () => {
      const E = window.__EAA;
      for (const el of E.deepQueryAll('[data-eaa-starter]')) {
        el.removeAttribute('data-eaa-starter');
      }
      // "Apply" is the exact word; "apply for this role" is the phrase; the
      // broad pattern catches localized and decorated variants, which are then
      // judged by the caller.
      const exact = /^(?:apply(?: now)?|apply for (?:this |the )?(?:job|position|role)|apply to this job|start(?: your)? application|begin application|apply manually|apply as guest|jetzt bewerben|online bewerben|bewerben|solliciteren|solliciteer(?: direct)?|postuler(?: maintenant)?|candidati(?: ora)?|candidatar(?:-se)?|solicitar|aplikuj(?: teraz)?|ans[oö]k|s[oø]k|ans[oø]g|ba[sş]vur(?:u yap)?)$/i;
      const broad = /(?:^|\b)(apply|application|bewerb|sollicit|postul|candidat|aplikuj|ba[sş]vur)(?:\b|$)/i;
      // Only structural vetoes belong in the page: a legal document really is
      // reachable from the href, and nothing outside can see that.
      const badHref = /privacy|terms|legal|cookie|policy|\/login|\/signin|oauth|authorize/i;
      const out = [];
      for (const el of E.deepQueryAll(ACTIONS)) {
        if (!E.visible(el, 45, 22) || !E.enabled(el)) continue;
        const text = E.actionText(el);
        if (!text || text.length > 90) continue;
        const isExact = exact.test(text);
        if (!isExact && !broad.test(text)) continue;
        const href = E.clean(el.getAttribute && el.getAttribute('href'));
        if (badHref.test(href)) continue;
        let score = isExact ? 220 : 120;
        if (E.closestDeep(el, 'nav,header,footer,[role="navigation"],[class*="menu" i],[class*="nav" i]')) score -= 180;
        if (E.closestDeep(el, 'main,[role="main"],[class*="job" i],[class*="career" i],[class*="vacan" i]')) score += 28;
        if (/apply|application|career|job/i.test(href)) score += 20;
        const rect = el.getBoundingClientRect();
        if (rect.width > 120) score += 8;
        if (rect.top > 40 && rect.top < innerHeight * 1.4) score += 5;
        out.push({ text, score, index: out.length });
        el.setAttribute('data-eaa-starter', String(out.length - 1));
        if (out.length >= 40) break;
      }
      return out;
    }
    """
).replace("ACTIONS", repr(ACTION_SELECTOR))


def refuse_reason(text: str) -> str:
    """Why this label must not be pressed to enter an application, or ""."""
    if is_third_party_apply(text):
        return "third_party_channel"
    if is_decoy(text):
        return "decoy"
    if is_non_application(text):
        return "site_furniture"
    if is_completed_state(text):
        return "already_done"
    return ""


def scan_application_starters(page: Any) -> list[dict[str, Any]]:
    """Every apply-shaped control on the page, ranked, with its verdict.

    Returned for logging as much as for clicking: when a run ends in
    ``application_entry_not_found`` the operator needs to see what WAS on the
    page and why each candidate was refused.
    """
    found: list[dict[str, Any]] = []
    for scope in iter_scopes(page):
        rows = eval_deep(scope, _SCAN_JS, default=[]) or []
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            text = str(row.get("text") or "")
            found.append({
                "text": text,
                "score": int(row.get("score") or 0),
                "index": int(row.get("index") or 0),
                "scope": scope,
                "refused": refuse_reason(text),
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
