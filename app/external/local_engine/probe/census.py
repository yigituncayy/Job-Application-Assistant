"""How many real application controls does this surface have, and of what kind?

This is the single question the run loop asks before it decides whether to fill
a form or go looking for a way into one.  Getting it wrong in the "no controls"
direction is the expensive mistake: the engine then hunts for an Apply button
on a page that is already the application, and presses whatever apply-shaped
thing it finds.

The census is deliberately structural.  No AI, no page text classification -
just what is mounted, visible and semantically application-shaped, read across
the composed tree so a web-component ATS is counted like any other.
"""

from __future__ import annotations

import json
from typing import Any

from ..action_words import application_send_alternation
from .deep_dom import eval_deep, live_scopes
from .selectors import (
    ACTION_SELECTOR,
    CONTROL_SELECTOR,
    MARKER_RX,
    STRONG_MARKER_RX,
)

#: Every key a caller may read, with the value that means "found nothing".
EMPTY_CENSUS: dict[str, Any] = {
    "field_count": 0,
    "password_count": 0,
    "file_count": 0,
    "application_markers": 0,
    "strong_application_markers": 0,
    "transition_actions": 0,
    "account_gate": False,
    "account_words": False,
    "sso_actions": 0,
    #: Every action in the page body asks for an account (sign in / create /
    #: SSO): the page itself is the account step, whatever it is called.
    "auth_only": False,
    "shadow_fields": 0,
    #: How the open modal names itself; "" when no modal owns the page.
    "dialog": "",
}

_CENSUS_JS = (
    r"""
    () => {
      const E = window.__EAA;
      // AN OPEN MODAL IS THE SURFACE. What is behind it cannot be answered
      // or pressed, and counting it is how an upload dialog read as an
      // advert with zero controls (see js/deep_dom.js, surface()).
      const S = E.surface();
      // The job page's own widgets (save to cart, e-mail this job, job alert,
      // chatbot) are not an application: counted, ABB's advert read as an
      // open form and its "Apply now" was never pressed.
      const widgetRx = /save[-_ ]?job|job[-_ ]?cart|email[-_ ]?(?:this[-_ ]?)?job|share[-_ ]?(?:this[-_ ]?)?job|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|job[-_ ]?alert|chatbot|talent[-_ ]?community/i;
      // Arm: a "Get Job Alerts ... be notified as soon as new jobs" block and
      // its "AI-Powered Search" box read as an open form; Apply was never
      // pressed (2026-11-15). The block is named by its own heading.
      const alertBlockRx = /^\s*get job alerts\b|\bbe notified (?:as soon as|when) new jobs\b|\bjoin (?:our )?talent (?:community|network)\b|\bcreate (?:your|a) job alert\b/i;
      const inAlertBlock = el => {
        for (let up = el.parentElement, d = 0; up && d < 9; d += 1, up = up.parentElement) {
          const head = String(up.innerText || '').slice(0, 260);
          if (alertBlockRx.test(head)) return true;
          if (head.length >= 260 && d > 5) break;
        }
        return false;
      };
      const widget = el => widgetRx.test([el.id, el.name, el.getAttribute && el.getAttribute('aria-label'), el.getAttribute && el.getAttribute('placeholder')].join(' '))
        || /^search[-_ ]?query$|^(?:rai-)?chatbot[-_ ]?search$/i.test(String(el.id || ''))
        || inAlertBlock(el);
      const controls = E.deepQueryAll(SELECTOR).filter(el =>
        (E.live(el, 0, 0, S) || (S && E.fileControl(el, S))) && !widget(el));
      const typeOf = el => String(el.type || '').toLowerCase();
      const strongRx = STRONG_RX;
      const appRx = MARKER_RX;
      let passwords = 0, files = 0, markers = 0, strong = 0, shadow = 0;
      for (const el of controls) {
        const type = typeOf(el);
        if (type === 'password') passwords++;
        if (type === 'file') files++;
        const semantic = E.semantic(el);
        if (appRx.test(semantic)) markers++;
        if (strongRx.test(semantic)) strong++;
        if (E.hostChain(el).length) shadow++;
      }
      const body = E.deepText(9000, S || undefined).toLowerCase();
      const accountWords =
        /\b(sign in|sign up|signup|log in|login|create (?:an )?account|register account|account password|forgot password|have an account|anmelden|registrieren|konto erstellen|se connecter|inloggen|kay[iı]t ol|accedi|registrati|iscriviti|crea (?:un )?account|zaloguj|zarejestruj|logga in|log ind|opret konto|acceder|reg[ií]strate|registrarse|crear cuenta|cr[ée]er un compte)\b/
          .test(body);
      // A MODERN AUTH WALL HAS NO PASSWORD BOX ON IT.
      //
      // portal.emagine.org answered Apply with "Sign in to your profile":
      // Google / Microsoft SSO / LinkedIn buttons, an e-mail field and a Sign
      // up link. Zero password controls, so every account check in the engine
      // read the page as "not a gate", the supervisor's correct answer ("Sign
      // up") was refused as a decoy, and the run died on
      // application_entry_not_found with the way in on screen.
      //
      // The provider buttons are the signal these pages do have: an auth verb
      // plus somebody else's name, or the provider name standing alone.
      const ssoRx = /^(?:continue|proceed|sign ?in|sign ?up|log ?in|connect|weiter|anmelden|registrieren|doorgaan|continuar|continuer|accedi|devam)\b.{0,16}\b(?:with|mit|met|con|avec|using|via|ile)\b|^(?:google|microsoft(?: sso)?|linkedin|apple|facebook|okta|single sign[- ]?on|sso)$/i;
      // A footer's "Folgen Sie uns: Instagram / Facebook / LinkedIn" links are
      // not sign-in buttons: Norsk Hydro's logged-in history step read as an
      // account wall from them (2026-11-22).
      const ssoActions = E.deepQueryAll(ACTIONS)
        .filter(el => E.live(el, 0, 0, S))
        .filter(el => !E.closestDeep(el, 'footer,[role="contentinfo"]'))
        .filter(el => ssoRx.test(E.actionText(el)))
        .length;
      // THE PAGE ONLY OFFERS AN ACCOUNT. Dayforce's flowSelection step is
      // "Already Have an Account? [Sign In]  Don't have an account? [Create
      // one now.]": no password, no auth URL, no SSO -- read as no wall, the
      // run ended on application_entry_not_found. The shape is the signal:
      // every action in the page body is a way into an account.
      const authActRx = /^(?:sign ?in|log ?in|login|sign ?up|register|create\b.{0,24}|join\b.{0,16}|anmelden|registrieren|einloggen|se connecter|s'inscrire|inloggen|registreren|iniciar sesi[oó]n|reg[ií]strate|registrarse|acceder|giri[sş] yap|kay[iı]t ol|accedi|registrati|iscriviti|entrar|registar|zaloguj(?: si[eę])?|zarejestruj(?: si[eę])?|logga in|registrera|log ind|opret(?: konto)?|connexion|cr[ée]er un compte)\.?$/i;
      const bodyActs = E.deepQueryAll(ACTIONS)
        .filter(el => E.live(el, 0, 0, S) && E.actionText(el))
        .filter(el => !E.closestDeep(el, 'nav,header,footer,[role="navigation"],[role="banner"],[role="contentinfo"]'));
      const authActs = bodyActs.filter(el => authActRx.test(E.actionText(el)) || ssoRx.test(E.actionText(el)));
      // Closing the panel or going back to the list is not another way on:
      // Stema's "Accedi o registrati" drawer had Close and the page's own
      // "Tutte le opportunita" beside its two account buttons.
      const leaveRx = /^(?:close|\u00d7|x|chiudi|schlie(?:\u00df|ss)en|fermer|cerrar|sluiten|kapat|zamknij|back|zur\u00fcck|zuruck|indietro|volver|retour|terug|geri|tutte le opportunit|all (?:jobs|opportunities|openings)|alle (?:jobs|stellen)|toutes les offres|todas las ofertas)/i;
      const otherActs = bodyActs.filter(el => !authActs.includes(el) && !leaveRx.test(E.actionText(el)));
      const authOnly = authActs.length >= 1 && controls.length <= 3 && files === 0
        && otherActs.length <= 1;
      const transitionRx = /^(?:next(?:\s+step)?|continue|save\s*(?:and|&)\s*(?:continue|next)|proceed|review(?:\s+application)?|submit(?:\s+(?:application|answers?|responses?))?|submit\s+(?:my|your|this)\s+application|send(?:\s+(?:my|your|this))?\s+application|finish|confirm\s+and\s+submit|complete(?:\s+(?:application|profile))?|complete\s+and\s+submit|finali[sz]e\s+application|done)$/i;
      // "Create account and send application" carries the application
      // forward too; the anchored list above only knows bare labels.
      const plain = v => String(v || '').normalize('NFKD').replace(/[̀-ͯ]/g, '');
      const sendsRx = SENDS_ALT ? new RegExp('\\b(?:' + SENDS_ALT + ')\\b', 'i') : null;
      const transitions = E.deepQueryAll(ACTIONS)
        .filter(el => E.live(el, 0, 0, S) && E.enabled(el))
        .filter(el => {
          const text = E.actionText(el);
          return transitionRx.test(text) || (Boolean(sendsRx) && sendsRx.test(plain(text)));
        })
        .length;
      return {
        field_count: controls.length,
        password_count: passwords,
        file_count: files,
        application_markers: markers,
        strong_application_markers: strong,
        transition_actions: transitions,
        account_gate: passwords > 0 && accountWords,
        account_words: accountWords,
        sso_actions: ssoActions,
        auth_only: authOnly,
        shadow_fields: shadow,
        dialog: S ? E.surfaceLabel(S) : '',
      };
    }
    """
    .replace("SELECTOR", repr(CONTROL_SELECTOR))
    .replace("ACTIONS", repr(ACTION_SELECTOR))
    .replace("STRONG_RX", STRONG_MARKER_RX)
    .replace("MARKER_RX", MARKER_RX)
    .replace("SENDS_ALT", json.dumps(application_send_alternation()))
)


def _score(census: dict[str, Any]) -> int:
    """Rank competing frames.  Whichever surface looks most like the form wins."""
    return (
        int(census["field_count"])
        + int(census["application_markers"]) * 5
        + int(census["strong_application_markers"]) * 8
        + int(census["file_count"]) * 4
        + int(census["password_count"]) * 2
        + int(census["transition_actions"]) * 3
    )


def control_census(page: Any) -> dict[str, Any]:
    """Census of the richest application surface among page and child frames."""
    best = dict(EMPTY_CENSUS)
    best_score = -1
    for scope in live_scopes(page):
        value = eval_deep(scope, _CENSUS_JS)
        if not isinstance(value, dict):
            continue
        candidate: dict[str, Any] = {}
        for key, default in EMPTY_CENSUS.items():
            raw = value.get(key)
            if isinstance(default, bool):
                candidate[key] = bool(raw)
            elif isinstance(default, str):
                candidate[key] = str(raw or "")[:90]
            else:
                candidate[key] = int(raw or 0)
        score = _score(candidate)
        if score > best_score:
            best, best_score = candidate, score
    return best
