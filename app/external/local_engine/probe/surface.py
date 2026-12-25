"""What KIND of surface is on screen: an open application, a mixed
registration page, or a landing page with a button on it.

Each answer is structural and cheap.  None of them may raise: a probe that
cannot tell must say "no", never stop a run.
"""

from __future__ import annotations

import json
from typing import Any

from ..action_words import application_send_alternation, final_alternation
from .deep_dom import eval_deep, live_scopes
from .selectors import ACTION_SELECTOR, CONTROL_SELECTOR

_FORM_OPEN_JS = (
    r"""
    (minControls) => {
      const E = window.__EAA;
      const S = E.surface();
      // The advert's own widgets (ABB: save to cart, e-mail this job, job
      // alert, chatbot) are not an open form: with them, "Apply now" was skipped.
      const widgetRx = /save[-_ ]?job|job[-_ ]?cart|email[-_ ]?(?:this[-_ ]?)?job|share[-_ ]?(?:this[-_ ]?)?job|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|job[-_ ]?alert|chatbot|talent[-_ ]?community|search/i;
      const controls = E.deepQueryAll(SELECTOR).filter(el => E.live(el, 0, 0, S)
        && !E.closestDeep(el, 'footer,[role="contentinfo"],nav,header,[role="search"]')
        && !widgetRx.test([el.id, el.name, el.getAttribute && el.getAttribute('aria-label'), el.getAttribute && el.getAttribute('placeholder')].join(' ')));
      if (controls.length < minControls) return false;
      const semantic = [E.deepText(12000, S || undefined)]
        .concat(controls.map(el => E.semantic(el)))
        .join(' ')
        .toLowerCase();
      return /(first.?name|last.?name|given.?name|fore.?name|family.?name|e.?mail|phone|resume|curriculum|cover.?letter|work authorization|work authorisation|sponsor|education|experience|ad[ıi]n[ıi]z|soyad|e.?posta|telefon|özgeçmiş)/
        .test(semantic);
    }
    """
).replace("SELECTOR", repr(CONTROL_SELECTOR))


def application_form_open(page: Any, min_controls: int = 3) -> bool:
    """Is a real application form already mounted and visible?

    Used by manual-tab mode, where the applicant has opened the form by hand
    and a fresh hunt for "Apply" would reset it or navigate away.
    """
    for scope in live_scopes(page):
        if bool(eval_deep(scope, _FORM_OPEN_JS, int(min_controls), default=False)):
            return True
    return False


_MIXED_SURFACE_JS = (
    r"""
    () => {
      const E = window.__EAA;
      const S = E.surface();
      const controls = E.deepQueryAll(SELECTOR).filter(el =>
        E.live(el, 0, 0, S)
        && !E.closestDeep(el, 'footer,[role="contentinfo"],[class*="newsletter" i],[class*="subscribe" i]')
        // Job-page widgets (save to cart, e-mail this job, job alert, chatbot).
        && !/save[-_ ]?job|job[-_ ]?cart|email[-_ ]?(?:this[-_ ]?)?job|share[-_ ]?(?:this[-_ ]?)?job|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|job[-_ ]?alert|chatbot|talent[-_ ]?community/i
          .test([el.id, el.name, el.getAttribute && el.getAttribute('aria-label'), el.getAttribute && el.getAttribute('placeholder')].join(' '))
      );
      const app = controls.filter(el => String(el.type || '').toLowerCase() !== 'password');
      // Accents are not meaning: "Résumé" is a resume field.
      const plain = v => String(v || '').normalize('NFKD').replace(/[̀-ͯ]/g, '');
      // Nobody registers an account with a portfolio link and a veteran status:
      // metacareers.com offers an optional password under the whole application
      // and hides its file input, so 13 jobs were read as a login page.
      const strong = /(linkedin|github|portfolio|veteran|resume|curriculum|\bcv\b|cover.?(?:letter|note)|motivation|address|city|country|postal|zip|salary|compensation|source|how did you|experience|education|degree|university|school|sponsor|work authorization|work authorisation)/i;
      const primary = /(linkedin|github|portfolio|veteran|resume|curriculum|\bcv\b|cover.?(?:letter|note)|motivation|salary|compensation|source|how did you|experience|education|degree|university|school|sponsor|work authorization|work authorisation)/i;
      let markers = 0, primaries = 0, files = 0;
      for (const el of app) {
        const semantic = plain(E.semantic(el));
        if (strong.test(semantic)) markers++;
        if (primary.test(semantic)) primaries++;
        if (String(el.type || '').toLowerCase() === 'file') files++;
      }
      // A BUTTON THAT SENDS THE APPLICATION IS APPLICATION PROOF, whatever
      // else it says. MailerMen: "Create account and send application" over
      // a resume link and a cover note -- no file input, so this read as a
      // registration wall and the form engine was withheld.
      const sendsRx = SENDS_ALT ? new RegExp('\\b(?:' + SENDS_ALT + ')\\b', 'i') : null;
      const actions = E.deepQueryAll(ACTIONS_CSS).filter(el => E.live(el, 0, 0, S));
      const sends = Boolean(sendsRx) && actions.some(el => sendsRx.test(plain(E.actionText(el))));
      // THE PAGE'S LAST BUTTON SAYS WHAT THE PAGE DOES. Capgemini's
      // SuccessFactors puts credentials, the employer's questions, a resume
      // card (a link, not a file input) and a privacy notice over one bare
      // "Apply" -- read as a registration wall, the account flow looked for
      // "Create Account" that the page does not have. A final/apply label that
      // CLOSES the controls (below the last one) is the application's own; a
      // header "Apply" CTA sits above them and does not count.
      const finalRx = FINAL_ALT ? new RegExp('^(?:' + FINAL_ALT + ')$', 'i') : null;
      let lastBottom = -Infinity;
      for (const el of app) lastBottom = Math.max(lastBottom, el.getBoundingClientRect().bottom);
      const closes = Boolean(finalRx) && actions.some(el =>
        el.getBoundingClientRect().top >= lastBottom - 4
        && finalRx.test(plain(E.actionText(el)).trim()));
      return app.length >= 4 && (files >= 1 || (primaries >= 1 && markers >= 2) || sends || (closes && markers >= 1));
    }
    """
).replace("SELECTOR", repr(CONTROL_SELECTOR)).replace(
    "ACTIONS_CSS", repr(ACTION_SELECTOR)
).replace("SENDS_ALT", json.dumps(application_send_alternation())).replace(
    "FINAL_ALT", json.dumps(final_alternation())
)


def mixed_application_surface(page: Any) -> bool:
    """Registration controls and application controls on one page.

    SuccessFactors and friends put a password box above the applicant form.  A
    password alone must not hand the whole page to AccountFlow when resume,
    address, salary or application questions are visible beside it.
    """
    for scope in live_scopes(page):
        if bool(eval_deep(scope, _MIXED_SURFACE_JS, default=False)):
            return True
    return False


_INSIDE_FORM_JS = (
    r"""
    (el) => {
      const E = window.__EAA;
      // A web-component ATS often has no <form> at all, so fall back to the
      // nearest container that actually holds the application's controls.
      const owner = E.closestDeep(el, 'form')
        || E.closestDeep(el, '[role="form"],[class*="application" i],[class*="form" i]');
      if (!owner) return false;
      const roots = [owner];
      for (const node of owner.querySelectorAll('*')) {
        if (node.shadowRoot) roots.push(node.shadowRoot);
      }
      const controls = E.deepQueryAll(SELECTOR, roots).filter(node => E.visible(node));
      if (!controls.length) return false;
      const semantic = controls.map(node => E.semantic(node)).join(' ');
      const evidence = /(first.?name|last.?name|e.?mail|phone|resume|curriculum|cover.?letter|linkedin|work authorization|work authorisation|sponsor|salary|education|experience)/
        .test(semantic);
      return evidence || controls.length >= 3;
    }
    """
).replace("SELECTOR", repr(CONTROL_SELECTOR))


def starter_inside_active_form(locator: Any) -> bool:
    """Does this apply-shaped control belong to a form that is already open?

    Such a control is the form's own submit, not a way in, and pressing it
    would send an empty application.
    """
    try:
        from .deep_dom import deep_script

        return bool(locator.evaluate(deep_script(_INSIDE_FORM_JS)))
    except Exception:  # noqa: BLE001 - advisory only
        return False
