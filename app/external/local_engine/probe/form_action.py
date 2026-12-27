"""Which button belongs to the form that was just filled.

A label list cannot decide this, and it was the only thing deciding it. Every
site names its way forward differently -- measured in ten days of runs, the
page supervisor pointed at "Register" (Lenovo twice, BVI), "zum nächsten
Schritt" (softgarden), "Überprüfen & Abschicken" (sikora) and "VERIFY"
(Dayforce), and each one ended in "Güvenilir Apply/Continue/Next/Submit butonu
bulunamadı" and a human pressing the button. "Register" was worse than
unknown: it is a decoy on a job advert, so it was refused on the registration
form it finishes.

The question asked here is structural: the answered fields have a smallest
common container; walk out from it until a container holds a pressable control
that sits below the last field, and that control is the form's own way
forward -- whatever it says. A control that shares a closer container with
some OTHER form's input (the Login box beside a Register block, a header
search) belongs to that form and is dropped. Labels only veto (back, cancel,
sign out, add another, upload, legal links...) and break ties.

Same split as :mod:`starter`: the page measures, Python judges.
"""

from __future__ import annotations

import re
from typing import Any

from .. import action_words as aw
from .deep_dom import eval_deep, live_scopes
from .selectors import ACTION_SELECTOR, CONTROL_SELECTOR

#: Structural facts only. No vocabulary in the page.
_SCAN_JS = (
    r"""
    () => {
      const E = window.__EAA;
      for (const el of E.deepQueryAll('[data-eaa-form-action]')) {
        el.removeAttribute('data-eaa-form-action');
      }
      const S = E.surface();
      const parentOf = (node) => {
        if (!node) return null;
        if (node.parentElement) return node.parentElement;
        const root = node.getRootNode ? node.getRootNode() : null;
        return root && root.nodeType === 11 && root.host ? root.host : null;
      };
      const chainOf = (node) => {
        const out = [];
        for (let n = node, d = 0; n && d < 60; n = parentOf(n), d++) out.push(n);
        return out;
      };
      // A hidden native control (display:none checkbox, file input) is
      // rendered by its parent; that is where it sits on the page.
      const anchorOf = (el) => {
        for (let n = el, d = 0; n && d < 3; n = parentOf(n), d++) {
          if (E.visible(n)) return n;
        }
        return null;
      };
      const tagged = E.deepQueryAll('[data-eaa-field]')
        .filter((el) => !(S && E.inert(el, S)) && !E.closestDeep(el, '[data-eaa-other-card]'));
      let anchors = [...new Set(tagged.map(anchorOf).filter(Boolean))];
      // A help bar fixed under the page ("Need Help? Search ... Go") is no field
      // of the form in the page: it made the whole page the form (2026-12-27).
      const pinned = (el) => {
        for (let n = el, d = 0; n && n !== document.body && d < 12; n = parentOf(n), d++) {
          try { if (getComputedStyle(n).position === 'fixed') return true; } catch (_) { return false; }
        }
        return false;
      };
      const settled = anchors.filter((a) => !pinned(a));
      if (settled.length) anchors = settled;
      if (!anchors.length) return {fields: 0, rows: []};

      // Smallest container holding every answered field.
      let owner = null;
      for (const node of chainOf(anchors[0])) {
        if (anchors.every((a) => E.containsDeep(node, a))) { owner = node; break; }
      }
      if (!owner) return {fields: anchors.length, rows: []};
      let lastBottom = -Infinity;
      // A FOOTER OR FLOATING WIDGET IS NOT THE FORM'S LAST FIELD. bp's Review
      // step listed only footer links ("About us", "privacy policy") as the
      // controls below the form: a tagged control low on the page put the
      // line under "Submit application", which was never offered (x3).
      const floating = (el) => {
        for (let n = el, d = 0; n && n !== document.body && d < 10; n = parentOf(n), d++) {
          try { const p = getComputedStyle(n).position; if (p === 'fixed' || p === 'sticky') return true; } catch (_) { return false; }
        }
        return false;
      };
      // A FIELD SCROLLED OUT OF ITS OWN PANE ENDS WHERE THE PANE ENDS. GoHire's
      // form scrolls inside .form-container above a fixed row of buttons; the
      // questions below the fold put the line under "Submit" (Phaistos).
      const paneBottom = (el) => {
        let limit = Infinity;
        for (let n = parentOf(el), d = 0; n && n !== document.body && d < 25; n = parentOf(n), d++) {
          try {
            if (/(auto|scroll)/.test(getComputedStyle(n).overflowY) && n.scrollHeight > n.clientHeight + 4) {
              limit = Math.min(limit, n.getBoundingClientRect().bottom);
            }
          } catch (_) { break; }
        }
        return limit;
      };
      const formAnchors = anchors.filter((a) => !E.closestDeep(a, 'footer,[role="contentinfo"]') && !floating(a));
      for (const a of (formAnchors.length ? formAnchors : anchors)) {
        const r = a.getBoundingClientRect();
        // A GROUP'S BOX CAN HOLD THE WHOLE STEP. Lindner's consent radios
        // were keyed on a container that also held "Zum Datencheck", so the
        // button never sat "below the last field". Such a box ends where its
        // own choices end.
        const own = a.querySelectorAll ? [...a.querySelectorAll(
          'input:not([type="hidden"]),textarea,select,[role="radio"],[role="checkbox"],label'
        )].filter((x) => E.visible(x)) : [];
        if (own.length && a.querySelector && a.querySelector('button,[role="button"],input[type="submit"]')) {
          for (const x of own) lastBottom = Math.max(lastBottom, Math.min(x.getBoundingClientRect().bottom, paneBottom(x)));
          continue;
        }
        lastBottom = Math.max(lastBottom, Math.min(r.bottom, paneBottom(a)));
      }
      const ownerChain = chainOf(owner);
      const depthAbove = (node) => {
        // Steps from `owner` up to the lowest ancestor that also holds node.
        for (let i = 0; i < ownerChain.length; i++) {
          if (E.containsDeep(ownerChain[i], node)) return i;
        }
        return 99;
      };
      const lowestHolding = (node, other) => {
        for (const n of chainOf(node)) if (E.containsDeep(n, other)) return n;
        return null;
      };
      // Inputs that are not ours and not inside our container: another form.
      const foreign = E.deepQueryAll(CONTROLS).filter((el) =>
        (!el.hasAttribute('data-eaa-field') || E.closestDeep(el, '[data-eaa-other-card]'))
        && E.live(el, 0, 0, S)
        && !E.containsDeep(owner, el)
      ).slice(0, 60);
      const body = document.body;
      const positioned = (el) => {
        for (let n = el, d = 0; n && n !== body && d < 8; n = parentOf(n), d++) {
          try {
            const p = getComputedStyle(n).position;
            if (p === 'fixed' || p === 'sticky') return true;
          } catch (_) { return false; }
        }
        return false;
      };
      const rows = [];
      // A SUBMIT DRAWN AS A PLAIN BOX. Alibaba Cloud's is <div><img alt=submit>
      // <span>Submit</span></div>: no button, no role. Only a box that shows the
      // hand cursor and says exactly a sending/next word counts (2026-12-27).
      const drawn = [];
      const actions = E.deepQueryAll(ACTIONS + ',input[type="image"]');
      if (!actions.some((el) => E.live(el, 12, 12, S) && /^\s*(?:submit|send|apply|next|continue)(?: (?:application|now))?\s*$/i.test(E.actionText(el) || ''))) {
        for (const leaf of E.deepQueryAll('div,span')) {
          if (leaf.children.length > 3 || !/^\s*(?:submit|submit application|send application|next|continue)\s*$/i.test(leaf.textContent || '')) continue;
          if (!E.live(leaf, 12, 12, S) || E.closestDeep(leaf, 'a,button,[role="button"],label')) continue;
          let box = leaf;
          for (let up = leaf.parentElement; up && getComputedStyle(up).cursor === 'pointer' && (up.textContent || '').trim() === (leaf.textContent || '').trim(); up = up.parentElement) box = up;
          if (getComputedStyle(leaf).cursor === 'pointer' && !drawn.includes(box)) drawn.push(box);
        }
      }
      for (const el of [...actions, ...drawn]) {
        if (rows.length >= 60) break;
        if (!E.live(el, 12, 12, S) || !E.enabled(el)) continue;
        if (el.hasAttribute('data-eaa-field') || E.closestDeep(el, '[data-eaa-other-card]')) continue;
        // An open calendar's arrows ("next-btn") turn its month, never the form.
        const calendar = E.closestDeep(el, '[class*="calendar" i],[class*="datepicker" i],[class*="date-picker" i]');
        if (calendar && !E.containsDeep(calendar, owner)) continue;
        const text = E.actionText(el) || (drawn.includes(el) ? (el.textContent || '').trim() : '');
        const type = String(el.getAttribute('type') || '').toLowerCase();
        const tag = el.tagName.toLowerCase();
        const inForm = Boolean(E.closestDeep(el, 'form'));
        const typedSubmit = type === 'submit' || type === 'image'
          || (tag === 'button' && !type && inForm);
        if (!text && !typedSubmit) continue;
        // The button that OPENS the picker (Workday: "Calendar") is the date
        // box's own: pressed three times as Next (NCR, 2026-12-27).
        if (/^\s*(?:(?:open|show|choose|select|pick|toggle|view) )?(?:the )?(?:calendar|date ?picker|date|kalender|calendrier|calendario|takvim)\s*$/i.test(text)) continue;
        if (E.fileCardButton(el)) continue;
        const rect = el.getBoundingClientRect();
        const bar = positioned(el);
        const below = rect.top + rect.height / 2 >= lastBottom - 4;
        if (!below && !bar) continue;
        const distance = depthAbove(el);
        if (distance > 8) continue;
        // Closer to another form's input than to ours: that form's button.
        const mine = lowestHolding(el, owner);
        const theirs = foreign.some((f) => {
          const shared = lowestHolding(el, f);
          return shared && shared !== mine && mine && E.containsDeep(mine, shared);
        });
        if (theirs) continue;
        // A JOB-PAGE WIDGET'S BUTTON IS NOT THE FORM'S (ABB/Phenom: the
        // "Email this job to ... Submit" and "Create job alert ... Submit"
        // boxes won over "Apply now" and the run pressed Submit three times).
        {
          let widget = Boolean(E.friendForm && E.friendForm(el));
          for (let near = el.parentElement, d = 0; near && d < 4 && !widget; d += 1, near = near.parentElement) {
            const said = String(near.innerText || '').slice(0, 300);
            if (/^\s*(?:email this job|share this job|send this job|refer a friend|save (?:this )?job|job alerts?|create job alert|get notified|stay informed)\b/i.test(said)) widget = true;
            if (near.querySelector && near.querySelector('[id*="email-job" i],[name*="email-job" i],[id*="jobalert" i],[id*="job-alert" i]')) widget = true;
          }
          if (widget) continue;
        }
        const chrome = E.closestDeep(el, 'nav,header,footer,[role="navigation"],[role="banner"],[role="contentinfo"]');
        // A challenge widget draws its own button inside the form
        // (catch-talents: Friendly Captcha "Click to start verification").
        // ...but a region guarded BY a captcha is not the widget: Scripps
        // wraps its whole form in #xc-recaptcha-form-guarded-region and its
        // own "Continue to Application" was refused (a "Similar Jobs" Apply won).
        const guard = E.closestDeep(el,
          '[class*="captcha" i],[id*="captcha" i],[data-sitekey],.cf-turnstile,.h-captcha,.g-recaptcha');
        const security = Boolean(guard) && !E.containsDeep(guard, owner);
        const chromeOwnsForm = chrome && E.containsDeep(chrome, owner);
        el.setAttribute('data-eaa-form-action', String(rows.length));
        rows.push({
          index: rows.length,
          text,
          href: String((el.getAttribute && el.getAttribute('href')) || ''),
          tag,
          role: String((el.getAttribute && el.getAttribute('role')) || ''),
          typedSubmit,
          distance,
          bar,
          chrome: Boolean(chrome) && !chromeOwnsForm,
          security,
          width: Math.round(rect.width),
          top: Math.round(rect.top),
        });
      }
      return {fields: anchors.length, rows};
    }
    """
).replace("CONTROLS", repr(CONTROL_SELECTOR)).replace("ACTIONS", repr(ACTION_SELECTOR))


def _rx(alternation: str) -> re.Pattern[str]:
    return re.compile(r"(?<![\w])(?:" + alternation + r")(?![\w])", re.I)


_BACK = _rx(aw.back_alternation())
_ADD = re.compile(r"^(?:" + aw.add_entry_alternation() + r")\b", re.I)
#: Pressing these never moves an application forward, whatever form they sit in.
_AUXILIARY = re.compile(
    r"\b(?:remove|delete|entfernen|löschen|loeschen|clear|reset|upload|browse|choose file"
    r"|select file|attach|hochladen|durchsuchen|datei|print|download|share|save (?:as )?draft"
    r"|save for later|save progress|entwurf|preview|vorschau|edit|bearbeiten|change|ändern"
    r"|common (?:job )?questions|show more|mehr anzeigen|read more|close|schließen|schliessen|dismiss|skip to|paste"
    # PeopleAdmin's section jumper ("Go to Section: [Demographics] [Go]") sat
    # under the last field and won over Save & Continue four times (CNC).
    r"|^\s*go\s*$"
    r"|exit|powered by|click here|learn more|job board|toggle|captcha|not a robot)\b",
    re.I,
)
#: Signing IN is the account flow's job; a registration form's own button
#: ("Register", "Sign up", "Create account") is this form's way forward.
_LOGIN_ONLY = re.compile(
    r"^(?:sign ?in|log ?in|einloggen|login|(?:i |i've |we )?already (?:have an account|registered|a member).*|(?:i )?have an account.*|forgot.*password.*)$", re.I
)
_LEGAL = re.compile(
    r"datenschutz|privacy|gdpr|dsgvo|impressum|imprint|gizlilik|kvkk|cookie|terms|nutzungsbedingungen",
    re.I,
)
_BAD_HREF = re.compile(r"privacy|terms|legal|cookie|/logout|/signout|/sign-out|mailto:|tel:", re.I)


_REGISTER_CAPTION = re.compile(
    r"\s*(?:register|sign ?up|create (?:an |my )?account|registrieren|registreren|registre"
    r"|enregistrer|s'inscrire|s’inscrire|registrarse)\s*", re.I)


def _register_caption(label: str) -> bool:
    """A pure register caption, also written twice for a bilingual site
    (Compugen: "Register/Registre" was refused and the form never sent)."""
    parts = [part for part in re.split(r"[/|]", label) if part.strip()]
    return bool(parts) and all(_REGISTER_CAPTION.fullmatch(part) for part in parts)


def refuse_reason(text: str, href: str = "", *, tag: str = "", role: str = "", security: bool = False,
                  typed_submit: bool = False) -> str:
    """Why this control is not a form's way forward, or ""."""
    label = aw.unecho(str(text or "")).strip()
    if security:
        return "security_widget"
    worded = aw.is_next(label) or aw.is_submit(label) or aw.sends_application(label)
    # A real link goes somewhere else; a form's actions stay on the form.
    # Rippling (measured): "Exit to job board" was the only survivor under
    # the fields. Visualforce/ATS buttons drawn as <a href="#"> still count.
    target = str(href or "").strip().casefold()
    if (
        tag == "a" and role != "button" and target
        and not target.startswith(("#", "javascript:")) and not worded
    ):
        return "navigation_link"
    # A FILE'S NAME OPENS THE FILE. Oracle lists the uploaded CV as a link
    # "Candidate_CV.pdf"; pressed as Next it left for /downloader and the
    # application was lost (2026-11-14).
    if re.search(r"(?i)\.(?:pdf|docx?|odt|rtf|txt|jpe?g|png)\s*$", label):
        return "file_link"
    if aw.is_session_exit(label):
        return "session_exit"
    if aw.is_resend_code(label):
        return "resend_code"
    if aw.is_third_party_apply(label):
        return "third_party_channel"
    if aw.is_completed_state(label):
        return "already_done"
    # THE FORM'S OWN SUBMIT NAMED "Register" FINISHES THE FORM. Constellation
    # (Eploy): CV, questions and password in one form whose only submit is
    # "Register"; vetoed as a decoy, the filled form was never sent
    # (2026-11-10). A typed submit of a pure register caption stays.
    if aw.is_decoy(label) and not (
        (typed_submit or tag == "input") and _register_caption(label)) and not (
        # Creatio's CV form ends in <input type=submit value="Share">: a real
        # submit input of the filled form, not a social button (2026-12-12).
        typed_submit and tag == "input" and re.fullmatch(r"\s*share\s*", label, re.I)):
        return "decoy"
    if _BACK.search(label) and not (aw.is_next(label) or aw.is_submit(label)):
        return "back"
    # PeopleAdmin's upload page ends in "Add to my Application": that attaches
    # the file. Refused, "Return to your Application" was pressed instead and
    # the CV was never on it (2026-12-22).
    if _ADD.search(label) and not re.match(r"(?i)\s*add (?:it |file |document )?to (?:my|your|the|this) (?:job )?application\b", label):
        return "add_entry"
    if _AUXILIARY.search(label) and not (typed_submit and tag == "input" and label.casefold() == "share") and not (aw.is_next(label) or aw.is_submit(label)):
        return "auxiliary"
    if _LOGIN_ONLY.search(label):
        return "login"
    if _LEGAL.search(label) or (href and _BAD_HREF.search(href)):
        return "legal_or_leaves"
    if aw.is_non_application(label) and not aw.sends_application(label):
        return "site_furniture"
    if label and len(label) > 60:
        return "not_a_button_caption"
    return ""


def _score(row: dict[str, Any]) -> int:
    text = str(row.get("text") or "")
    score = 100
    if aw.is_submit(text) or aw.sends_application(text):
        score += 60
    elif aw.is_next(text):
        score += 50
    if row.get("typedSubmit"):
        score += 30
    if row.get("tag") == "a" and not row.get("role") and not row.get("typedSubmit"):
        # A plain link under a form is more often "privacy" or "jobs" than Next.
        score -= 35
    if row.get("chrome"):
        score -= 80
    score -= 6 * int(row.get("distance") or 0)
    if int(row.get("width") or 0) >= 100:
        score += 5
    return score


def scan_form_actions(page: Any) -> list[dict[str, Any]]:
    """Every control that could be the filled form's way forward, with verdicts."""
    found: list[dict[str, Any]] = []
    for scope in live_scopes(page):
        result = eval_deep(scope, _SCAN_JS, default={}) or {}
        rows = result.get("rows") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            text = str(row.get("text") or "")
            found.append({
                **row,
                "scope": scope,
                "score": _score(row),
                "refused": refuse_reason(
                    text, str(row.get("href") or ""),
                    tag=str(row.get("tag") or ""), role=str(row.get("role") or ""),
                    security=bool(row.get("security")),
                    typed_submit=bool(row.get("typedSubmit")),
                ),
            })
    found.sort(key=lambda row: -row["score"])
    return found


#: How far ahead the best candidate must be when more than one survives.
CLEAR_LEAD = 25

#: A labelled button in the form's own container scores 100 before distance.
MIN_SCORE = 60


def find_form_action(page: Any) -> tuple[Any, str, list[dict[str, Any]]]:
    """The filled form's own way forward: ``(locator, label, scan)``.

    ``(None, "", scan)`` when nothing survives or two candidates are too close
    to call -- a guess between "Save" and "Continue" is worse than asking.
    """
    scan = scan_form_actions(page)
    # Personio (measured): no Submit mounted yet, and the best "candidate" was
    # the footer's "Personio" link at -63. Site chrome and bare links are not a
    # form's way forward just because nothing better is on the page.
    usable = [row for row in scan if not row["refused"] and row["score"] >= MIN_SCORE]
    if not usable:
        return None, "", scan
    best = usable[0]
    # THE SAME CAPTION TWICE IS ONE BUTTON, DRAWN TWICE. Scripps repeats
    # "Continue to Application" under the advert; the tie left no owner and
    # a "Similar Jobs" card's "Apply" was pressed. The nearer copy is the form's.
    same = [r for r in usable if aw.unecho(str(r.get("text") or "")).strip().casefold()
            == aw.unecho(str(best.get("text") or "")).strip().casefold()]
    if len(same) > 1:
        best = min(same, key=lambda r: (int(r.get("distance") or 0), int(r.get("top") or 0)))
        usable = [best] + [r for r in usable if r not in same]
    # A SIDE-BAR LINK DOES NOT TIE WITH THE FORM'S BUTTON. W3Global floats
    # <a href="submit-resume">Submit</a> beside every page; 83 points against
    # 105 for the form's own "APPLY NOW" left no owner and the link was
    # pressed (2026-12-25). A button inside the form beats a link that is not.
    if str(best.get("tag") or "") != "a" and int(best.get("distance") or 0) <= 1:
        usable = [best] + [
            r for r in usable if r is not best and not (
                str(r.get("tag") or "") == "a" and int(r.get("distance") or 0) >= 4
                and not re.match(r"(?i)\s*(?:#|javascript:|$)", str(r.get("href") or ""))
            )
        ]
    if len(usable) > 1 and best["score"] - usable[1]["score"] < CLEAR_LEAD:
        return None, "", scan
    locator = best["scope"].locator(f'[data-eaa-form-action="{best["index"]}"]').first
    try:
        if not (locator.count() and locator.is_visible() and locator.is_enabled()):
            return None, "", scan
    except Exception:  # noqa: BLE001 - a detached node is not a way forward
        return None, "", scan
    return locator, str(best.get("text") or ""), scan
