from __future__ import annotations

from app import applicant

import re
from pathlib import Path
import threading
import time
from typing import Any, Callable

from playwright.sync_api import Page

from urllib.parse import urlsplit

from .country_names import home_country_js
from .account_registry import AccountRegistry
from .credential_vault import CredentialVault
from .email_code import fetch_verification_code, fetch_verification_link, remember_opened
from .dom_utils import (
    _active_captcha_dom, _captcha_solution_present, capture_png, find_clickable, has_security_challenge,
    page_text, safe_click,
)
from .probe import control_census, deep_script
from .exceptions import ManualCheckpoint
from .utils import find_option, normalize_text
from ... import obs


def normalize_text_keep_q(text: str) -> str:
    """normalize_text that keeps question marks (a phrase used as a question)."""
    parts = str(text or "").split("?")
    return " ? ".join(normalize_text(part) for part in parts)


class MailboxWatch:
    """A mailbox read running beside a human hold.

    ``fetch(stop)`` blocks on the network in a worker thread; ``apply(found)``
    touches the page and runs only inside ``poll()``, on the thread that owns
    Playwright. A found link that did not take is remembered as opened, and
    the watch reads again for a newer mail -- ``max_applies`` times at most:
    a portal whose verify page cannot finish in this browser bounces back to
    a login URL that mails a fresh link every minute, and following each one
    for an hour is a loop, not persistence (measured on Mercor).
    """

    max_applies = 2

    def __init__(self, fetch: Callable[[Callable[[], bool]], str], apply: Callable[[str], bool]):
        self._fetch = fetch
        self._apply = apply
        self._stop = threading.Event()
        self._done = threading.Event()
        self._found = ""
        self._tried: set[str] = set()
        self._start()

    def _start(self) -> None:
        self._done.clear()
        self._found = ""
        threading.Thread(target=self._run, name="mailbox-watch", daemon=True).start()

    def _run(self) -> None:
        try:
            self._found = self._fetch(self._stop.is_set) or ""
        except Exception as exc:  # noqa: BLE001 - a mailbox hiccup ends the watch, not the run
            obs.swallowed(exc, "MailboxWatch")
        finally:
            self._done.set()

    def poll(self) -> bool:
        """True once the mailed code/link has cleared the page. Cheap until then."""
        if self._stop.is_set() or not self._done.is_set() or not self._found:
            return False
        found, self._found = self._found, ""
        if found in self._tried:
            return False  # The same code again: nothing newer arrived; the watch ends.
        self._tried.add(found)
        print()
        if self._apply(found):
            return True
        if len(self._tried) < self.max_applies:
            self._start()
        else:
            self._stop.set()
            print("      ! mailden gelen doğrulama iki kez tutmadı; sayfa insana bırakıldı")
        return False

    def stop(self) -> None:
        self._stop.set()


#: "input-signup-with-email-first-name": the way in, not the box (Lonza).
_WITH_EMAIL_PREFIX_RX = re.compile(
    r"\b(?:sign[-_ ]?up|sign[-_ ]?in|log[-_ ]?in|register|registration|continue)[-_ ]with[-_ ]e-?mail[-_ ](?=\w)")


class AccountFlowManager:
    """Navigate mandatory login/account gates without blocking the whole run.

    Guest/manual application is preferred when available.  If an ATS truly
    requires an account, the manager first reuses the configured applicant
    credentials, then creates the account when login proves unavailable.  It
    never bypasses CAPTCHA/MFA/email verification.

    Important invariant: a click/filled auth form is NOT proof of progress.
    Login/registration state is re-read from the live DOM before the flow is
    considered handled.
    """

    GUEST_PATTERNS = (
        r"apply as guest", r"continue as guest", r"continue without (?:an )?account",
        # Dayforce's button; read as "create account" its guest form was held
        # as a CAPTCHA-guarded e-mail step (Viant, 2026-12-25).
        r"apply without (?:an )?account",
        r"apply manually", r"guest application",
        # PageUp: "Upload resume / Apply with SEEK / Continue with application"
        # -- the last one is the plain form, no account (ASC).
        r"^\s*continue with (?:the |your |my )?application\s*$", r"^\s*continue to (?:the )?application\s*$",
        r"als gast", r"ohne konto", r"ohne account", r"manuell bewerben",
        r"candidati come utente guest", r"continua come ospite",
        r"postuler sans compte", r"continuer sans compte",
        r"solliciteren zonder account", r"doorgaan als gast",
        r"continuar como invitado", r"sin crear cuenta",
    )

    #: WORD ORDER IS NOT PART OF THE MEANING. A live SuccessFactors tenant
    #: offers "Erstellen Sie ein Konto," -- verb first, article in the middle,
    #: trailing comma -- and the old list held only "konto erstellen". Login
    #: had already failed with "E-Mail-Adresse oder Kennwort ungültig", the
    #: create link was right there on screen, and the run reported
    #: account_create_action_not_found and stopped for a human.
    #:
    #: Every entry therefore allows the two halves in either order with a few
    #: words between them, which is how these phrases actually vary.
    CREATE_PATTERNS = (
        # NAGRA's login page names its registration link just "Create".
        r"^\s*create\s*$",
        r"create\b.{0,24}\baccount", r"account\b.{0,24}\bcreate",
        r"create\b.{0,24}\bprofile", r"\bregister\b", r"\bsign ?up\b",
        # ISG's tab says "Registration" (the noun) beside "Login".
        r"^\s*registration\s*$", r"^\s*registrierung\s*$",
        r"\bnew user\b", r"\bjoin now\b", r"\bget started\b",
        # SAP (Salling): "Not a user? Create here." after "User not found".
        r"\bnot an? (?:user|member|registered)\b", r"\bnot (?:yet )?registered\b", r"\bcreate here\b",
        r"\bdon'?t have an account\b", r"\bno account yet\b", r"\bnoch kein (?:konto|account|profil)\b",
        # Nordic
        r"\bopret\b.{0,24}\b(?:profil|bruger|konto)", r"\bny bruger\b", r"\btilmeld dig\b", r"\bregistrer dig\b", r"\bskapa\b.{0,24}\b(?:konto|profil)",
        r"\bopprett\b.{0,24}\b(?:profil|bruker|konto)", r"\bluo\b.{0,24}\b(?:tili|profiili)",
        # German
        r"konto\b.{0,24}\berstellen", r"erstellen\b.{0,24}\bkonto",
        r"konto\b.{0,24}\banlegen", r"anlegen\b.{0,24}\bkonto",
        r"account\b.{0,24}\berstellen", r"\bbenutzerkonto\b",
        r"\bregistrieren\b", r"\bneu registrieren\b", r"\bjetzt registrieren\b",
        # French
        r"cr[eé]er\b.{0,24}\bcompte", r"compte\b.{0,24}\bcr[eé]er",
        r"s'inscrire", r"\binscription\b",
        # Italian
        r"crea\b.{0,24}\baccount", r"account\b.{0,24}\bcrea",
        r"crea\b.{0,24}\bprofilo", r"\bregistrati\b",
        # Spanish / Portuguese
        r"crear\b.{0,24}\bcuenta", r"cuenta\b.{0,24}\bcrear",
        r"\bregistrarse\b", r"\breg[ií]strate\b",
        r"criar\b.{0,24}\bconta", r"conta\b.{0,24}\bcriar",
        r"\bregistar(?:-se)?\b", r"\bcadastre(?:-se)?\b",
        # Dutch
        r"account\b.{0,24}\baanmaken", r"maak\b.{0,24}\baccount",
        r"\bregistreren\b",
        # Polish / Czech / Turkish
        r"utw[oó]rz\b.{0,24}\bkonto", r"konto\b.{0,24}\butw[oó]rz",
        r"\bzarejestruj\b", r"vytvo[rř]it\b.{0,24}\b[uú][cč]et",
        r"hesap\b.{0,24}\bolu[sş]tur", r"olu[sş]tur\b.{0,24}\bhesap",
        r"\bkay[iı]t ol\b", r"\b[uü]ye ol\b",
    )

    #: The forward control of an e-mail-first wall, on the way in and on the
    #: way to registering. Measured on the live portal: its sign-in screen says
    #: "Continue with email" and its sign-up screen says "Sign up with email",
    #: so both shapes belong here. Deliberately anchored - a bare "Continue"
    #: elsewhere on the page is not this button.
    EMAIL_CONTINUE_PATTERNS = (
        r"^\s*(?:continue|proceed|sign ?up|sign ?in|log ?in|register)\s+with\s+e-?mail\s*$",
        r"^\s*e-?mail\s+ile\s+(?:devam|kay[iı]t)\s*$",
        r"^\s*continue\s*$", r"^\s*next\s*$", r"^\s*proceed\s*$",
        r"^\s*weiter\s*$", r"^\s*doorgaan\s*$", r"^\s*continuer\s*$",
        r"^\s*continuar\s*$", r"^\s*devam\s*$", r"^\s*devam et\s*$",
        r"^\s*mit e-?mail (?:fortfahren|registrieren)\s*$",
    )

    #: THE E-MAIL BOX IS BEHIND A BUTTON on a provider wall: Workday's first
    #: screen offers Google, LinkedIn and "Sign in with email", and nothing to
    #: type into until the third one is pressed. Only the anchored
    #: "<verb> with e-mail" shapes belong here -- a bare "Continue" is a
    #: different button and pressing one at random is how a form gets sent.
    EMAIL_REVEAL_PATTERNS = (
        r"^\s*(?:continue|proceed|sign ?up|sign ?in|log ?in|register)\s+with\s+e-?mail\s*$",
        r"^\s*(?:mit|per)\s+e-?mail\s+(?:fortfahren|anmelden|registrieren|weiter)\s*$",
        r"^\s*e-?mail\s+ile\s+(?:devam|kay[iı]t|giri[sş])\s*$",
        r"^\s*continuer\s+avec\s+(?:un\s+)?e-?mail\s*$",
        r"^\s*continuar\s+con\s+(?:el\s+)?(?:correo|e-?mail)\b.*$",
        r"^\s*doorgaan\s+met\s+e-?mail\s*$",
        r"^\s*continua\s+con\s+(?:l\x27)?e-?mail\s*$",
        r"^\s*e-?posta\s+ile\s+(?:devam|giri[sş]|kay[iı]t)\b.*$",
    )

    RETURNING_APPLICANT = (
        r"^\s*i(?: have|'ve) (?:already )?(?:registered|applied)(?: here)? before\s*$",
        r"^\s*i(?: have|'ve) already (?:registered|applied)\s*$",
        r"^\s*ik heb (?:me )?(?:al )?eerder (?:geregistreerd|gesolliciteerd)\s*$",
        r"^\s*ich (?:habe mich|bin) bereits (?:registriert|beworben)\s*$",
        r"^\s*je (?:me )?suis d[eé]j[aà] (?:inscrit|enregistr[eé])\S*\s*$",
    )

    LOGIN_PATTERNS = (
        r"^sign in$", r"^log in$", r"^login$", r"anmelden", r"einloggen",
        r"se connecter", r"accedi", r"iniciar sesion", r"iniciar sesión", r"inloggen",
        # emagine: "Sign in with email" under the password box; unmatched, the
        # stored password was never submitted and Sign up said "exists".
        r"^(?:sign|log) ?in with (?:e-?mail|password|email address)$", r"^sign in now$",
        r"^log p[aå]$", r"^logga in$", r"^logg inn$", r"^kirjaudu(?: sis[aä][aä]n)?$",
        r"^log ?in\s*/\s*se connecter$", r"^sign in\s*/\s*(?:se connecter|connexion)$",
        r"^zaloguj(?: si[eę])?$", r"^p[rř]ihl[aá]sit(?: se)?$", r"^bejelentkez[eé]s$", r"^giri[sş] yap$",
        # Workday in Canadian French, Dutch, Spanish, Portuguese (TMX: the open
        # sign-in form was not seen and the account "verified" by a mail that
        # never comes, 2026-12-25).
        r"^ouvrir (?:une |la )?session$", r"^(?:me |s')?connexion$", r"^aanmelden$", r"^acceder$",
        r"^(?:fazer login|entrar|iniciar sess[aã]o)$",
        # SuccessFactors register page (Fujitsu): "Have an account already?" --
        # unmatched, "Email already exists" was submitted three times (2026-11-17).
        r"^(?:already have an account|have an account already|already registered)\s*\??\s*(?:(?:sign|log) ?in)?\s*\??$",
        r"^(?:bereits registriert|sie haben bereits ein konto|vous avez d[eé]j[aà] un compte|ya tienes una cuenta)\s*\??",
    )

    #: The button that SUBMITS the registration form. Kept tighter than
    #: CREATE_PATTERNS -- this one is clicked with a filled form behind it --
    #: but it has the same word-order problem, so the same shape is used.
    SUBMIT_CREATE_PATTERNS = (
        r"^\s*create\b.{0,24}\baccount\s*$", r"^\s*register\s*$", r"^\s*create\s*$",
        # Compugen (Salesforce fRecruit): "Register/Registre" (2026-11-18).
        r"^\s*register\s*/\s*\w+\s*$",
        # "REGISTER NOW" (Lonza, 2026-12-27).
        r"^\s*(?:register|sign ?up|create (?:an |my )?account)(?: me)? now\s*$", r"^\s*jetzt (?:registrieren|konto erstellen)\s*$",
        # Welcome to the Jungle: "Agree and create profile".
        r"^\s*(?:agree (?:and|&) )?create (?:my |your )?(?:profile|account)\s*$",
        r"^\s*sign ?up\s*$", r"^\s*submit\b.{0,24}\bregistration\s*$",
        r"^\s*konto\b.{0,24}\berstellen\s*$", r"^\s*erstellen\b.{0,24}\bkonto\s*$",
        r"^\s*registrieren\s*$", r"^\s*konto\b.{0,24}\banlegen\s*$",
        r"^\s*cr[eé]er\b.{0,24}\bcompte\s*$", r"^\s*s'inscrire\s*$",
        r"^\s*crea\b.{0,24}\baccount\s*$", r"^\s*registrati\s*$",
        r"^\s*crear\b.{0,24}\bcuenta\s*$", r"^\s*registrarse\s*$",
        r"^\s*criar\b.{0,24}\bconta\s*$",
        r"^\s*maak\b.{0,24}\baccount\s*$", r"^\s*registreren\s*$",
        r"^\s*hesap\b.{0,24}\bolu[sş]tur\s*$", r"^\s*kay[iı]t ol\s*$",
        # Hungarian hrmaster (Scolia): registration and application are one
        # form ending in "Megismertem a tájékoztatót és jelentkezem".
        r"\bjelentkezem\s*$", r"^\s*regisztr[aá](?:ci[oó]|lok|l[aá]s)\s*$",
        # Nordic / Polish / Czech / Romanian
        r"^\s*opret(?: konto| profil| bruger)?\s*$", r"^\s*skapa konto\s*$", r"^\s*opprett(?: konto| bruker)?\s*$",
        r"^\s*zarejestruj(?: si[eę])?\s*$", r"^\s*zaregistrovat(?: se)?\s*$", r"^\s*[iî]nregistr(?:are|eaz[aă]-te)\s*$",
    )

    ACCEPT_PATTERNS = (
        r"^accept$", r"^i accept$", r"accept and continue", r"^agree$", r"^i agree$",
        r"akzeptieren", r"zustimmen", r"accepter", r"j'accepte", r"aceptar",
        r"acepto", r"accetta", r"acconsento",
        # SuccessFactors (HENSOLDT): the privacy statement dialog is accepted
        # with "Create Profile"; the engine looked for "Accept" and stalled.
        r"^create (?:my )?profile$", r"^profil (?:erstellen|anlegen)$",
        # EY's statement offers "Acknowledge/Consent" / Decline / Print: unread,
        # the window was closed and the registration never went on (2026-12-12).
        r"^(?:i )?(?:acknowledge|consent|agree|accept)(?:\s*(?:/|&|and|or)\s*(?:acknowledge|consent|agree|accept|continue))?$",
    )

    EMAIL_VERIFY_MARKERS = (
        "verification code", "check your email", "verify your email",
        "email verification", "bestatigen sie ihre e mail", "bestatigungscode",
        "verifica la tua email", "verifiez votre e mail", "verifique su correo",
        # join.com: "Wir haben Ihnen einen sicheren Anmeldelink gesendet".
        "anmeldelink", "prufen sie ihren posteingang", "check your inbox", "magic link",
        "sign in link", "login link", "we sent you a link", "we ve sent you a link",
        # Genmab (Phenom): "We've emailed a one-time link to <email>. Click on the link"
        "one time link", "one-time link", "emailed a one time link", "emailed a one-time link", "emailed you a link", "we ve emailed you",
        "sent a one time link", "sent you a one time", "click the link we sent", "click on the link in the email",
        # Stema (IT): "Tutto fatto! Controlla la tua email! Ti e stato inviato un
        # link per creare il tuo account"; the wall was left waiting with the
        # link in the inbox. Teamtailor (ES): "Verifica tu correo electronico".
        "controlla la tua email", "controlla la tua casella", "ti e stato inviato un link",
        "verifica tu correo", "revisa tu correo", "te hemos enviado un correo",
        "consultez votre boite", "verifique seu e mail", "sprawdz swoja skrzynke",
        # Peoplise (TR): "E-posta adresine bir link yolladık": the first form was sent again.
        "e posta adresine bir link", "e posta adresinize bir link", "e posta adresine bir baglanti", "e posta adresinize bir baglanti",
        "kontrollera din e post", "tjek din e mail",
    )

    AUTH_FAILURE_MARKERS = (
        "invalid email or password", "incorrect email or password",
        "invalid username or password", "incorrect username or password",
        "account not found", "user not found", "no account found",
        "wrong password", "credentials are invalid", "authentication failed",
        "ungultige anmeldedaten", "ungültige anmeldedaten",
        # Workday: "You may have entered the wrong email address or password or
        # your account might be locked." -- read as success, Sign In pressed 28x.
        "wrong email address or password", "wrong email or password",
        "account might be locked", "incorrect email address or password",
        "falsche e mail adresse oder", "e mail adresse oder passwort",
        # SCR (Danish): "Ugyldigt logonforsøg." -- no account yet.
        "ugyldigt logonforsog", "ugyldigt logonforsøg", "forkert adgangskode",
    )

    #: The SHAPE of a rejected sign-in, in any wording: a failure word near a
    #: credential word. A phrase list never ends -- SuccessFactors said
    #: "Invalid email address or password", no listed phrase matched, and the
    #: failed login was recorded as login_ok.
    AUTH_FAILURE_RX = re.compile(
        r"\b(?:invalid|incorrect|wrong|unknown|not recogni[sz]ed|did not match|does not match"
        r"|ungultig\w*|ungültig\w*|falsch\w*|invalide|incorrecte?s?|erron[eé]\w*|incorrect[oa]s?"
        r"|non valid[eio]|errat[eoai]|ongeldig\w*|onjuist\w*|nieprawidłow\w*|hatal[ıi]|yanl[ıi][sş])"
        r"\W+(?:\w+\W+){0,5}?(?:password|passwort|kennwort|mot de passe|contrase[nñ]a|senha|wachtwoord"
        r"|hasło|haslo|şifre|sifre|parola|credentials|anmeldedaten|zugangsdaten)\b"
        r"|\b(?:password|passwort|credentials|login|log in|sign in)\W+(?:\w+\W+){0,2}?"
        r"(?:invalid|incorrect|wrong|failed|ungültig|falsch)\b"
        # The adjective after the noun: "Correo o contraseña inválidos" (Altia).
        r"|\b(?:contrase[nñ]a|mot de passe|wachtwoord|şifre|sifre|senha|password)\W+(?:\w+\W+){0,2}?"
        r"(?:inv[aá]lid\w*|incorrect\w*|err[oó]ne\w*|ongeldig|onjuist|hatal\w*|yanl[ıi]\w*|errat\w*|non valid\w*)",
        re.I,
    )

    def _auth_failed(self, text: str | None = None) -> bool:
        text = self._text() if text is None else text
        return any(marker in text for marker in self.AUTH_FAILURE_MARKERS) or bool(
            self.AUTH_FAILURE_RX.search(text))

    ACCOUNT_EXISTS_MARKERS = (
        "account already exists", "already registered", "already have an account",
        # Doxis (SER Group): "You have registered already. Please log in with
        # your email address."
        "registered already", "have already registered",
        "email address already in use", "email is already in use",
        "email address is already registered", "user already exists",
        "konto existiert bereits", "bereits registriert",
        # Umantis (Diehl) on the e-mail box: "Der eingegebene Wert ist bereits
        # im System vorhanden."
        "bereits im system vorhanden", "wird bereits verwendet",
        "e mail adresse ist bereits",
        # Frequentis: "Es gibt Personen mit diesen Informationen im System."
        "es gibt personen mit diesen informationen",
        # ...and in English (Avature, UniCredit 2026-11-11).
        "there are people with this information",
        # SuccessFactors (Fujitsu, 2026-11-12): "Email already exists".
        "email already exists", "e mail already exists", "email address already exists",
        # Taleo (Agnico Eagle): "This user name cannot be used to create a new
        # candidate record. If you have already used our system as a candidate
        # or a referrer, please log in".
        "cannot be used to create a new candidate", "already used our system",
        # CVWarehouse (Antwerp Space): "You already have a CVWarehouse profile
        # with email address ... Please use the option 'I have applied
        # before' and login" -- read as an unticked consent three runs.
        "already have a profile", "profile with email address", "i have applied before",
        "have applied before and log", "existing record with that email", "existing record with this email",
        "existing account with the email", "existing account with this email",
    )

    def __init__(self, page: Page, profile, config, vault: CredentialVault) -> None:
        self.page = page
        self.profile = profile
        self.config = config
        self.vault = vault
        #: Portals (host + tenant) holding an account: external DB.
        self.registry = AccountRegistry(Path(vault.path).parent.parent / "external_apply.db")
        #: The adapter's pause/skip check (ats.base sets it). Called between
        #: mailbox polls: a pause blocks there, a resume or skip raises.
        self.cancel_check = None
        #: When this run pressed Create Account, so the activation mail is only
        #: ever read from after that moment.
        self._account_created_at = 0.0
        #: Pages already answered with a mailed link: a wall that stays up is
        #: not polled for three minutes again on every security check.
        self._verification_attempts: set[str] = set()
        #: Portals whose "Resend code" was pressed: never twice.
        self._codes_resent: set[str] = set()
        #: The form engine's answering pass, installed by the adapter. The
        #: account flow fills identity and credentials; an employer's own
        #: questions on the registration page (residence, work permit, prior
        #: employment, consents) are answered by the engine that owns the
        #: answering doctrine and the picklist writers.
        self.question_filler: Callable[[], Any] | None = None

    def _text(self) -> str:
        return normalize_text(page_text(self.page, limit=30_000))

    def says_account_exists(self) -> bool:
        """Does the page STATE that this e-mail already has an account?

        A phrase used as a link or question is not that statement: every
        Workday sign-up page carries "Already have an account? Sign In", and
        read as "account exists" it recorded FLIR as holding an account the
        portal never had -- the sign-in failed, the reset sent no mail, the
        job looped (2026-11-19). Questions ("...?"), conditions ("if you have
        already ...") and option labels do not count.
        """
        try:
            raw = str(page_text(self.page, limit=30_000) or "")
        except Exception:  # noqa: BLE001
            return False
        flat = re.sub(r"[^\w?]+", " ", raw.casefold())
        flat = normalize_text_keep_q(flat)
        for marker in self.ACCOUNT_EXISTS_MARKERS:
            for match in re.finditer(re.escape(marker), flat):
                after = flat[match.end(): match.end() + 3]
                before = flat[max(0, match.start() - 14): match.start()]
                if "?" in after or re.search(r"\bif (?:you )?(?:have )?$|\bif you\b", before):
                    continue
                return True
        return False

    def _form_shape(self) -> dict[str, int | bool]:
        """Cheap structural auth-state probe; labels/text are only secondary."""
        try:
            return dict(self.page.evaluate(
                deep_script(r"""
                () => {
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>0 && r.height>0
                      && s.display!=='none' && s.visibility!=='hidden';
                  };
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                  // The open modal owns the page: SuccessFactors lays its Sign In
                  // dialog over the registration form, and with that form's two
                  // "Choose/Retype Password" boxes counted the dialog read as a
                  // registration and the stored login was never tried.
                  const surface=__EAA.surface();
                  const controls=[...__EAA.deepQueryAll('input,select,textarea')]
                    .filter(el=>visible(el) && !__EAA.inert(el, surface));
                  // A mailed one-time code typed into a password box is not a login.
                  const passwords=controls.filter(el=>String(el.type||'').toLowerCase()==='password'
                    && el.getAttribute('autocomplete')!=='one-time-code'
                    && !/passcode|otp|one.?time|verification/i.test([el.name,el.id,el.getAttribute('aria-label'),
                      ...[...(el.labels||[])].map(x=>x.innerText)].join(' ')));
                  const emails=controls.filter(el=>{
                    const t=String(el.type||'').toLowerCase();
                    const hint=clean([
                      el.name,el.id,el.placeholder,el.getAttribute('autocomplete'),
                      el.getAttribute('aria-label')
                    ].filter(Boolean).join(' '));
                    return t==='email' || /email|e-mail|mail address/.test(hint);
                  });
                  // The visible caption names the box too: SuccessFactors'
                  // fbclc_fName and UltiPro's "First name" are captioned only
                  // by <label for>, and the "Almost there" name step read as
                  // no account form at all.
                  const hintOf=el=>clean([
                    el.name,el.id,el.placeholder,el.getAttribute('autocomplete'),
                    el.getAttribute('aria-label'),el.closest('label')?.innerText,
                    ...[...(el.labels||[])].map(x=>x.innerText)
                  ].filter(Boolean).join(' '));
                  const first=controls.some(el=>/first.?name|given.?name|fore.?names?|vorname|prenom|prénom/.test(hintOf(el)));
                  const last=controls.some(el=>/last.?name|family.?name|surname|nachname|nom de famille/.test(hintOf(el)));
                  const retype=controls.some(el=>/retype|repeat|confirm|again|verify/.test(hintOf(el)));
                  // autocomplete="new-password" is the page saying "choose a
                  // password": a sign-up, whatever else it shows.
                  // ...and so does a password box CAPTIONED "New Password" (ISG's
                  // registration tab: e-mail + "New Password:" + Send, no
                  // autocomplete, no names -- read as neither form).
                  const captionOf=el=>{
                    let row=el.parentElement;
                    for(let d=0;row&&d<4;d++,row=row.parentElement){
                      if(row.querySelectorAll('input:not([type=hidden])').length>1) break;
                    }
                    return clean([...(el.labels||[])].map(x=>x.innerText).join(' ')+' '+(row?.innerText||''));
                  };
                  const newCaption=/\bnew password\b|choose (?:a )?password|create (?:a )?password|neues passwort|nouveau mot de passe|nueva contrase|yeni (?:sifre|şifre|parola)/;
                  const newPasswords=passwords.filter(el=>String(el.getAttribute('autocomplete')||'').toLowerCase()==='new-password'
                    // ...or NAMED for a sign-up (NEOGOV: signUpPassword).
                    || /sign.?up|register|create.?(?:account.?)?password|new.?password/i.test(`${el.name} ${el.id}`)
                    || newCaption.test(captionOf(el)));
                  const currentPasswords=passwords.filter(el=>String(el.getAttribute('autocomplete')||'').toLowerCase()==='current-password');
                  return {
                    visible_controls:controls.length,
                    password_count:passwords.length,
                    new_password_count:newPasswords.length,
                    current_password_count:currentPasswords.length,
                    email_count:emails.length,
                    has_first:first,
                    has_last:last,
                    has_retype:retype,
                  };
                }
                """)
            ) or {})
        except Exception:
            return {
                "visible_controls": 0,
                "password_count": 0,
                "email_count": 0,
                "has_first": False,
                "has_last": False,
                "has_retype": False,
            }

    def _registration_form_visible(self) -> bool:
        shape = self._form_shape()
        passwords = int(shape.get("password_count") or 0)
        has_identity = bool(shape.get("has_first")) and bool(shape.get("has_last"))
        has_retype = bool(shape.get("has_retype"))
        if passwords >= 2 or (passwords >= 1 and has_identity and has_retype):
            return True
        # Auth0's sign-up is e-mail + ONE password marked new-password, no
        # names: it read as neither login nor registration, the engine walked
        # the "e-mail step" and stopped with account_create_action_not_found.
        text = self._text()
        # A LOGIN FORM CAN MISLABEL ITS BOX "new-password" (SCR, Danish): a
        # forgot-password link or a remember-me tick says it is a login.
        login_signs = passwords == 1 and any(marker in text for marker in (
            "forgot", "glemt", "vergessen", "oublie", "olvidad", "dimenticat", "esqueceu",
            "remember me", "husk mig", "angemeldet bleiben", "se souvenir", "recuerdame",
            "ricordami", "zapomnial", "sifremi unuttum", "beni hatirla",
        ))
        if (
            int(shape.get("new_password_count") or 0) >= 1
            and not int(shape.get("current_password_count") or 0)
            and int(shape.get("email_count") or 0) >= 1
            and not login_signs
        ):
            return True
        # "ALREADY REGISTERED" IS THE LOGIN, NOT A REGISTRATION. softgarden
        # (Vanderlande) answered a submit with "This email address is already
        # registered" and an inline Username + ONE Password + Sign in panel
        # inside the application: "register" plus the application's own name
        # boxes read as a registration, the stored password was never typed,
        # and Submit was pressed until the action-loop guard stopped it.
        # The account's name step (UltiPro "Almost there! Please provide your
        # name to set up your account" + "Create account"): names, no password.
        if passwords == 0 and has_identity and any(marker in text for marker in (
            "set up your account", "almost there", "complete your account", "finish setting up",
        )):
            return True
        # "Create your profile / Already have an account? Sign in": a name beside
        # ONE password is the sign-up (Welcome to the Jungle read as a login).
        if passwords == 1 and bool(shape.get("has_first")) and not login_signs and any(
            marker in text for marker in ("create your profile", "create profile", "create your account")
        ):
            return True
        if passwords == 1 and not has_retype and any(marker in text for marker in (
            "already registered", "already have an account", "already exists",
            "bereits registriert", "schon registriert", "déjà inscrit", "ya está registrad",
        )):
            return False
        return bool(
            passwords >= 1
            and has_identity
            and any(marker in text for marker in (
                "create an account", "create account", "register", "sign up",
                "konto erstellen", "registrieren",
            ))
        )

    def _login_form_visible(self) -> bool:
        shape = self._form_shape()
        passwords = int(shape.get("password_count") or 0)
        if passwords != 1 or self._registration_form_visible():
            return False
        if find_clickable(self.page, self.LOGIN_PATTERNS) is not None:
            return True
        text = self._text()
        return any(marker in text for marker in (
            "sign in", "log in", "login", "already have an account",
            "already a registered user", "anmelden",
            # The password step of a two-step sign-in names neither: Amazon's
            # "Enter your password / Forgot Password / Continue".
            "enter your password", "forgot password", "forgot your password",
        ))

    #: The button of a password STEP when it has no sign-in word (Amazon:
    #: "Continue"). Only taken on a page with one password box and no
    #: registration form.
    PASSWORD_STEP_SUBMIT = (r"^continue$", r"^next$", r"^weiter$", r"^submit$", r"^devam$", r"^verify$")

    def _page_is_auth_wall(self) -> bool:
        """Ask the shared owner of the rule what this surface is.

        `ats.flow.state.is_account_wall` already knows the modern shape:
        provider buttons, account words and no application on the page. It is
        imported here rather than copied -- the flow state and the supervisor
        veto read the same function.
        """
        from .ats.flow.state import is_account_wall
        from .probe.surface import mixed_application_surface

        try:
            census = control_census(self.page)
            mixed = mixed_application_surface(self.page)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_page_is_auth_wall")
            return False
        return is_account_wall(census, str(self.page.url or ""), bool(mixed))

    def _looks_like_account_gate(self) -> bool:
        if self._registration_form_visible() or self._login_form_visible():
            return True
        # A WALL CAN OFFER NEITHER GUEST NOR REGISTER AND STILL BE A WALL.
        # Workday's first screen is three buttons -- Sign in with Google,
        # with LinkedIn, with email -- and "Create Account" only exists one
        # step behind the third one. With no password box and no create link
        # to find, this returned False, the gate declined the page, and the
        # run died at "giriş aksiyonu bulunamadı" with the way in on screen.
        if self._page_is_auth_wall():
            return True
        guest = find_clickable(self.page, self.GUEST_PATTERNS)
        create = find_clickable(self.page, self.CREATE_PATTERNS)
        # A BARE SIGN-IN LINK IS NOT A GATE.
        #
        # Every careers site keeps one in its header, and a page can offer one
        # as a footnote for people who already applied. Lenovo's
        # ApplicationMethods says "Choose any option to apply" over From Device
        # / Copy & Paste / Without Resume, and then, underneath, "Already
        # registered? LOGIN". It has no password field and no registration
        # form, so the only thing that made it an account gate was that link
        # plus the page having few inputs -- and the run left a page that was
        # about to accept a CV in order to go and sign in.
        #
        # A gate offers a way IN: a guest route, or somewhere to register.
        # Without one of those, a sign-in link is an alternative for returning
        # users and the application carries on. If a real wall is behind it,
        # `_login_form_visible()` recognises it the moment a password field
        # appears, which is the honest signal.
        if guest is None and create is None:
            return False
        try:
            visible_inputs = self.page.locator(
                'input:not([type="hidden"]):visible, select:visible, textarea:visible'
            ).count()
        except Exception:
            visible_inputs = 0
        return visible_inputs <= 3 or guest is not None

    def _credentials(self) -> dict[str, str]:
        """Use the configured fixed ATS credential first; never log the password."""
        # A portal that demanded a longer password has its own (vault, host).
        try:
            own = self.vault.get(self.page.url)
            if own.get("status") in {"lengthened", "previous"} and own.get("password"):
                return own
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_credentials.lengthened")
        try:
            values = self.profile.credentials_for(self.page.url)
            if values.get("email") and values.get("password"):
                return {
                    "email": str(values["email"]),
                    "password": str(values["password"]),
                    "status": str(values.get("status") or "profile"),
                }
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_credentials")

        # NEVER AN ACCOUNT AT AN IDENTITY PROVIDER. A third-party login chain
        # (Oracle -> Indeed -> "Continue with Apple") reached appleid.apple.com
        # and a password was generated to register there. No credentials here
        # means the gate cannot proceed, which is the right outcome.
        idp_host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        if any(idp_host == idp or idp_host.endswith("." + idp) for idp in (
            "google.com", "linkedin.com", "microsoftonline.com", "live.com", "apple.com",
            "indeed.com", "facebook.com", "xing.com", "github.com",
        )):
            return {}

        existing = self.vault.get(self.page.url)
        if existing.get("email") and existing.get("password"):
            return existing

        email = str(self.profile.personal.get("email") or "").strip()
        require_fixed = bool(self.config.get("runtime", "require_fixed_account_password", False))
        return self.vault.get_or_create(
            self.page.url,
            email,
            require_default_password=require_fixed,
        )

    #: A password box that is NOT the account password. SuccessFactors asks for
    #: the mailed one-time code in <input type="password" name="passcode">, and
    #: the stored password went into it (cut at maxlength=10):
    #: the code was never read and the run stopped for a human.
    #: THE E-MAIL BOX, WHATEVER THE PAGE CALLS IT. Workday writes it as
    #: `<input type="text" data-automation-id="email" autocomplete="email">`:
    #: no name, no id with "email" in it, not type=email -- so every selector
    #: here missed it, Sign In was pressed with an empty box and the run read
    #: the refusal as "this applicant has no account".
    EMAIL_INPUTS = (
        'input[type="email"]',
        'input[autocomplete="email"]',
        'input[autocomplete="username"]',
        # SuccessFactors' Sign In dialog: "Valid Email" is <input id=username>.
        'input[id="username" i]:not([type="password"])',
        'input[name="username" i]:not([type="password"])',
        # Taleo: "User Name" is dialogTemplate-dialogForm-userName; left empty,
        # registration failed "You must enter a user name" (Scripps, Cognizant).
        'input[id$="username" i]:not([type="password"])',
        'input[name$="username" i]:not([type="password"])',
        # PeopleSoft (EIB): "*User Name" is HRS_APPL_WRK_HRS_OPRNAMEREG --
        # the operator name; left empty, registration stopped (x2).
        'input[id*="OPRNAME" i]:not([type="password"])',
        'input[id*="OPRID" i]:not([type="password"])',
        'input[id*="USERID" i]:not([type="password"])',
        # Taleo's SIGN-IN box is dialogTemplate-dialogForm-login-name1: unmatched,
        # Login was never tried and the registered user name was refused at
        # registration (City of Edmonton, 2026-11-19).
        'input[id$="login-name1" i]:not([type="password"])',
        'input[name$="login-name1" i]:not([type="password"])',
        'input[name*="email" i]',
        # "signup-with-email-first-name" is not the e-mail box: Lonza's names
        # were overwritten with the address after every fill (2026-12-27).
        'input[id*="email" i]:not([type="password"]):not([id*="with-email-" i]:not([id$="email" i]))',
        'input[data-automation-id*="email" i]',
        'input[aria-label*="email" i]',
        'input[aria-label*="e-mail" i]',
        'input[placeholder*="email" i]',
    )

    ACCOUNT_PASSWORD_INPUT = (
        'input[type="password"]:not([autocomplete="one-time-code"])'
        ':not([name*="passcode" i]):not([id*="passcode" i])'
        ':not([name*="otp" i]):not([id*="otp" i])'
        ':not([name*="one-time" i]):not([id*="one-time" i])'
        ':not([name*="verification" i]):not([id*="verification" i])'
    )

    @staticmethod
    def _is_real_box(loc) -> bool:
        """A control a human could actually type in.

        Workday hides a honeypot on both account forms -- `name="website"`,
        1px by 0.01px, labelled "This input is for robots only" -- and
        Playwright calls it visible because it has a box at all. Anything a
        person cannot hit is not a field here.
        """
        try:
            box = loc.bounding_box(timeout=1_500)
        except Exception:
            return False
        if not (bool(box) and float(box.get("width") or 0) >= 8 and float(box.get("height") or 0) >= 8):
            return False
        # Behind an open modal is not a field either: the registration form
        # under a Sign In dialog would take the stored password.
        try:
            return not loc.evaluate(deep_script("(el) => __EAA.inert(el)"))
        except Exception:
            return True

    @staticmethod
    def _write_secret(loc, value: str, *, timeout: float = 4_000) -> None:
        """Write into this very box, whoever holds the keyboard focus.

        ``fill()`` focuses the box and then inserts text into whatever has the
        focus: a support chat that opened by itself took it, and the e-mail
        and the portal password were typed into the chat (NEOGOV, 2026-12-25).
        """
        written = loc.evaluate(
            """(el, value) => {
              if (!('value' in el)) return false;
              const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
              const set = Object.getOwnPropertyDescriptor(proto, 'value').set;
              el.dispatchEvent(new FocusEvent('focus'));
              el.dispatchEvent(new FocusEvent('focusin', {bubbles: true}));
              set.call(el, value);
              el.dispatchEvent(new InputEvent('input', {bubbles: true, composed: true, inputType: 'insertText', data: value}));
              el.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, composed: true}));
              el.dispatchEvent(new Event('change', {bubbles: true}));
              el.dispatchEvent(new FocusEvent('blur'));
              el.dispatchEvent(new FocusEvent('focusout', {bubbles: true}));
              return el.value === value;
            }""",
            value, timeout=timeout,
        )
        if not written:
            raise ValueError("login box did not take the value")

    def _fill_first(self, selectors: tuple[str, ...], value: str) -> bool:
        if not value:
            return False
        # THE BOX CAN LIVE IN THE CAREER SITE'S FRAME. iCIMS draws its sign-in
        # "Enter Your Information / Home Email / Next" inside
        # icims_content_iframe; the page-only search found no box and eight
        # jobs looped on the e-mail step (2026-11-06). find_clickable already
        # looks into the same frames for the button.
        from .probe.vendor_frames import app_frames
        scopes = [self.page] + [f for f in app_frames(self.page) if f is not self.page.main_frame]
        for scope, selector in ((s, sel) for sel in selectors for s in scopes):
            try:
                matches = scope.locator(selector)
                # Gigya (SAP, Fujitsu) renders every screen's boxes at once:
                # the visible sign-in password was the 10th password input
                # and a cap of 8 never reached it (2026-11-17).
                count = min(matches.count(), 40)
            except Exception:
                continue
            # The first match in DOM order can sit behind a dialog that
            # holds the real box; take the first one a person could type in.
            for index in range(count):
                try:
                    loc = matches.nth(index)
                    if not loc.is_visible() or not loc.is_enabled():
                        continue
                    if not self._is_real_box(loc):
                        continue
                    current = ""
                    try:
                        current = loc.input_value()
                        # OTYS writes the hint into the value: i4m was sent
                        # "E-mail / Username:" as the e-mail (2026-12-27).
                        if current.strip() and current.strip() == str(
                                loc.get_attribute("data-placeholder") or "").strip():
                            current = ""
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_fill_first")
                    if not current.strip():
                        self._write_secret(loc, value)
                    return True
                except Exception:
                    continue
        return False

    def _fill_all(self, selector: str, value: str, *, max_items: int = 6) -> int:
        if not value:
            return 0
        total = 0
        try:
            locs = self.page.locator(selector)
            for index in range(min(locs.count(), max_items)):
                loc = locs.nth(index)
                try:
                    if not loc.is_visible() or not loc.is_enabled():
                        continue
                    if not self._is_real_box(loc):
                        continue
                    current = ""
                    try:
                        current = loc.input_value()
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_fill_all")
                    if current.strip() and "@" in value and re.search(
                            r"(?i)user.?name", f"{loc.get_attribute('name') or ''} {loc.get_attribute('id') or ''}"):
                        continue  # the semantic pass already chose this username
                    if current.strip() != value:
                        self._write_secret(loc, value)
                    total += 1
                except Exception:
                    continue
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_fill_all")
        return total

    def _foreign_painted_country(self) -> list[str]:
        """A drawn "Country of residence" list preset to another country.

        Lonza's sign-up opens with Germany chosen: nothing is empty, so nobody
        was asked and the account would have claimed it (2026-12-27).
        """
        try:
            return [str(x) for x in (self.page.evaluate(
                deep_script("() => {" + home_country_js() + r"""
                  const clean=v=>String(v||'').replace(/\s+/g,' ').replace(/\s*\*\s*$/,'').trim();
                  const out=[];
                  for(const chosen of __EAA.deepQueryAll('.v-autocomplete__selection-text,.v-select__selection-text,[class*="singleValue" i],[class*="single-value" i]')){
                    const box=chosen.closest('.v-input,[class*="select__control" i],[class*="-control" i]');
                    const input=box?.querySelector('input');
                    if(!box||!input||!box.getBoundingClientRect().width) continue;
                    const by=clean(input.getAttribute('aria-labelledby')).split(' ').filter(Boolean)
                      .map(id=>clean(document.getElementById(id)?.textContent)).filter(Boolean).join(' ');
                    const label=by||clean(input.labels?.[0]?.textContent)||clean(input.getAttribute('aria-label'));
                    if(!/^(?:country|land|pays|pa[ií]s|paese|residence|wohnsitz)\b/i.test(label)||/code|dial|phone/i.test(label)) continue;
                    if(clean(chosen.textContent) && !isHomeCountry(clean(chosen.textContent),'')) out.push(label);
                  }
                  return out;
                }
                """)) or [])]
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_foreign_painted_country")
            return []

    def _select_registration_countries(self) -> int:
        """Set registration country/dial/residence selects to Türkiye in one DOM pass."""
        try:
            return int(self.page.evaluate(
                deep_script("() => {" + home_country_js() + r"""
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>0 && r.height>0
                      && s.display!=='none' && s.visibility!=='hidden';
                  };
                  let changed=0;
                  for(const sel of [...__EAA.deepQueryAll('select')].filter(visible)){
                    const id=sel.id||'';
                    const explicit=id ? document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(id)}"]`) : null;
                    const wrapper=sel.closest('tr,fieldset,[class*="field" i],[class*="form" i],div');
                    const label=norm([
                      explicit?.innerText, sel.getAttribute('aria-label'),
                      sel.name, sel.id, wrapper?.querySelector('label')?.innerText,
                      wrapper?.innerText
                    ].filter(Boolean).join(' ')).slice(0,1000);
                    if(!/country|region|residence|calling|dial|phone code/.test(label)) continue;
                    const opts=[...(sel.options||[])];
                    let wanted=opts.find(o=>isHomeCountry(o.text,o.value));
                    if(!wanted && /calling|dial|phone code|country.?region code/.test(label)){
                      wanted=opts.find(o=>dialAnywhere(o.text));
                    }
                    if(!wanted) continue;
                    const current=sel.options?.[sel.selectedIndex];
                    if(current?.value===wanted.value) continue;
                    const setter=Object.getOwnPropertyDescriptor(
                      window.HTMLSelectElement.prototype,'value')?.set;
                    if(setter){ setter.call(sel, wanted.value); }
                    else { sel.value=wanted.value; }
                    wanted.selected=true;
                    sel.dispatchEvent(new Event('input',{bubbles:true}));
                    sel.dispatchEvent(new Event('change',{bubbles:true}));
                    changed++;
                  }
                  return changed;
                }
                """)
            ) or 0)
        except Exception:
            return 0

    def _accept_registration_privacy_action(self) -> bool:
        """Handle 'Read and accept privacy statement' style registration gates."""
        try:
            candidates = self.page.locator('a:visible, button:visible')
            for index in range(min(candidates.count(), 80)):
                node = candidates.nth(index)
                try:
                    text = normalize_text(
                        " ".join(filter(None, [
                            node.inner_text(timeout=300),
                            node.get_attribute("aria-label"),
                            node.get_attribute("title"),
                        ]))
                    )
                except Exception:
                    continue
                if not text:
                    continue
                if not (
                    "read and accept" in text
                    or ("privacy" in text and "accept" in text)
                    or ("data privacy statement" in text and "read" in text)
                    # SuccessFactors (adidas, HENSOLDT): "please open the data
                    # privacy agreement to accept the terms" -- the link is
                    # "Data Privacy Agreement" / "View Data Privacy Statement".
                    or ("privacy" in text and any(word in text for word in (
                        "agreement", "statement", "consent", "view", "open", "read",
                        "datenschutz", "einwilligung",
                    )))
                ):
                    continue
                href = str(node.get_attribute("href") or "").strip().casefold()
                role = str(node.get_attribute("role") or "").casefold()
                # Avoid navigating away to a plain policy document. Inline/
                # javascript/modal actions are safe to activate automatically.
                if href and not (
                    href.startswith("#") or href.startswith("javascript:")
                    or role == "button"
                ):
                    continue
                before_url = str(self.page.url or "")
                safe_click(node, timeout=4_000)
                # The SuccessFactors statement dialog draws ~1 s later; read at
                # 250 ms its Accept did not exist and the dialog stayed over the
                # CAPTCHA (TfNSW, Bendigo: "CAPTCHA pending" the person could
                # not even see).
                accept = None
                for _ in range(16):
                    self.page.wait_for_timeout(250)
                    accept = find_clickable(self.page, self.ACCEPT_PATTERNS, prefer_bottom=True)
                    if accept is not None:
                        break
                if accept is not None:
                    safe_click(accept, timeout=4_000)
                    self.page.wait_for_timeout(200)
                if str(self.page.url or "") != before_url and not self._registration_form_visible():
                    return True
                return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_accept_registration_privacy_action")
        return False

    @staticmethod
    def _registration_semantic_key(hint: str, *, kind: str = "") -> str:
        """Classify account-registration controls by meaning, not CSS names.

        Account pages are just another form surface.  The old implementation
        maintained a second, selector-specific mini form engine (type=email,
        name*=email, etc.), so Workday-style data-automation/label controls were
        invisible even though the main FormEngine could understand them.
        """
        text = _WITH_EMAIL_PREFIX_RX.sub("", normalize_text(hint))
        # A username that may hold only letters and digits is not the e-mail
        # (NEOGOV, 2026-12-25); any other username box keeps taking it.
        if re.match(r"\W*user ?names?\b", text) and re.search(r"special character|alphanumeric", text):
            return "username"
        # Siemens (Avature Register): "Current / Last position title *" is
        # required on the account form; left empty, the account was never
        # created and the run loops on the login page (2026-11-10).
        if re.search(
            r"(?:position|job)\s*title|organization-title|jobtitle|berufsbezeichnung", text):
            return "job_title"
        if re.search(r"preferred.{0,20}method|preferred contact|contact preference", text) and "language" not in text:
            return "contact_method"
        if re.search(r"\b(?:zip|postal|postcode|postleitzahl)\b", text):
            return "postal_code"
        if re.search(r"\b(?:street|address).{0,15}(?:line\s*2|2)\b|address2|street2", text):
            return "address_line2"
        if re.search(r"\bstreet\b|street1|address1|address line|street address", text):
            return "street_address"
        # "erneut eingeben" is how German SuccessFactors asks for a repeat, and
        # it was in none of these; the confirmation boxes on a live tenant went
        # unclassified.
        confirm = any(token in text for token in (
            "retype", "repeat", "confirm", "confirmation", "verify", "again",
            "re enter", "reenter", "re type",
            "wiederholen", "bestatigen", "bestätigen", "erneut", "nochmals",
            "opnieuw", "herhaal", "confirmar", "confirmez", "repetir",
            "conferma", "powtorz", "powtórz", "znovu", "tekrar", "yeniden",
        ))
        if any(token in text for token in ("email", "e mail", "e-mail", "mail address", "courriel", "e posta", "correo")):
            return "confirm_email" if confirm else "email"
        # A mailed one-time code is not the account password, whatever the box's
        # type says (SuccessFactors: type=password name=passcode).
        if re.search(r"passcode|\botp\b|one.?time.?(?:password|code|passcode)|verification.?code|einmal(?:passwort|kennwort|code)", text):
            return ""
        # German SAP tenants say KENNWORT, not Passwort. That one missing word
        # left both password boxes of a live registration form unclassified,
        # and the account was never created.
        if any(token in text for token in (
            "password", "passwort", "kennwort", "mot de passe", "wachtwoord",
            "contrasena", "contraseña", "senha", "hasło", "haslo", "heslo",
            "sifre", "şifre", "parola",
        )):
            return "confirm_password" if confirm else "password"
        # "First / Last Name:" labels TWO boxes; each box's own id says which one
        # it is (UCSD got the surname in both, 2026-12-24).
        if re.search(r"\bfirst\W+(?:and\W+|or\W+)?last name\b", text):
            own = re.sub(r"\bfirst\W+(?:and\W+|or\W+)?last name\b", " ", text).replace(" ", "")
            if ("firstname" in own) != ("lastname" in own):
                return "first_name" if "firstname" in own else "last_name"
        # "Full name" is one box for both halves. It matched neither below, so
        # MailerMen's required name stayed empty and the gate asked a human.
        if any(token in text for token in (
            "full name", "fullname", "complete name", "nom complet",
            "nome completo", "nombre completo", "vollstandiger name",
            "vollständiger name", "ad soyad", "adiniz soyadiniz", "isim soyisim",
            # wherewework.bg's registration: placeholder "Your name", name="name".
            "your name", "dein name", "ihr name", "votre nom", "su nombre", "uw naam",
        )) or re.fullmatch(r"(?:your |the )?name(?: name)?", text.strip()):
            return "full_name"
        if any(token in text for token in (
            "first name", "given name", "forename", "fore name", "vorname", "prenom", "prénom",
            "voornaam", "nombre", "primeiro nome", "imie", "imię",
            # Hungarian "Keresztnév" (Scolia), Czech/Slovak, Romanian, Nordic, Finnish, Baltic.
            "keresztnev", "utonev", "jmeno", "prenume",
            "fornavn", "fornamn", "etunimi", "eesnimi", "vardas", "vards",
        )) or text.strip() in {"ad", "adi", "adiniz", "nome", "meno"}:
            return "first_name"
        if any(token in text for token in (
            "last name", "family name", "surname", "nachname", "nom de famille",
            "achternaam", "apellido", "sobrenome", "cognome", "nazwisko",
            "prijmeni", "příjmení",
            # Hungarian "Vezetéknév", Slovak, Romanian, Nordic, Finnish, Baltic.
            "vezeteknev", "csaladnev", "priezvisko", "nume de familie",
            "efternavn", "efternamn", "etternavn", "sukunimi", "perekonnanimi", "pavarde", "uzvards",
        )) or text.strip() in {"soyad", "soyadi", "soyadiniz", "nume"}:
            return "last_name"
        if any(token in text for token in ("phone", "telephone", "mobile", "telefon", "telefono", "teléfono")):
            if any(token in text for token in ("country code", "region code", "calling code", "dial code", "prefix")):
                return "phone_country"
            return "phone"
        if any(token in text for token in ("country", "region", "residence", "land", "pays", "paese")):
            return "country"
        # A salutation list (Queensland SmartJob: "Title" Mr/Mrs/Ms/Mx; its
        # required Name block failed validation with the list left empty).
        if kind in {"select", "select-one"} and re.search(r"^\s*(?:title|salutation|anrede|civilit\w*|aanhef|tratamiento)\b", text):
            return "salutation"
        # EnBW's registration: "Gender* sex" select, required; left empty
        # the account could not be created (2026-11-10).
        if kind in {"select", "select-one"} and re.search(r"^\s*(?:gender|sex|geschlecht|genre|sexe|g[eé]nero|sexo|geslacht|cinsiyet)\b", text):
            return "gender"
        return ""

    def _latest_company(self) -> str:
        try:
            rows = list(dict(getattr(self.profile, "data", {}) or {}).get("work_experience") or [])
            return str((rows[0] if rows else {}).get("company") or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _latest_job_title(self) -> str:
        """The record's most recent job title (work_experience[0])."""
        try:
            data = dict(getattr(self.profile, "data", {}) or {})
            rows = list(data.get("work_experience") or [])
            title = str((rows[0] if rows else {}).get("job_title") or "").strip()
        except Exception:  # noqa: BLE001
            title = ""
        return title or str(self.profile.personal.get("current_position_title") or "")

    def _registration_control_inventory(self) -> list[dict]:
        """Return live registration controls with stable semantic labels.

        Each actionable node is tagged for a subsequent Playwright fill.  This
        is deliberately framework-neutral and understands Workday-style
        ``data-automation-id`` controls as well as ordinary HTML forms.
        """
        try:
            rows = self.page.evaluate(
                deep_script(r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const placeholderRx=/^\s*[-–—_:]*\s*(required|select|select one|choose one|please choose|select an option|choose an option|please select|selecteer een optie|kies een optie|selecionar opcao|selectionner une option|choisir une option|auswahlen|bitte auswahlen|auswahl treffen|bitte wahlen|seleziona un opzione|seleccione una opcion|bir secenek sec|seciniz)\s*[-–—_:]*\s*$/i;
                  const isPlaceholder=v=>placeholderRx.test(
                    String(v||'').normalize('NFKD').replace(/[̀-ͯ]/g,'')
                  );
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                    return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';
                  };
                  const labelFor=node=>{
                    const bits=[];
                    if(node.id){
                      const l=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(node.id)}"]`);
                      if(l) bits.push(l.innerText||l.textContent||'');
                    }
                    const ids=clean(node.getAttribute?.('aria-labelledby')).split(' ').filter(Boolean);
                    for(const id of ids){
                      const el=document.getElementById(id); if(el) bits.push(el.innerText||el.textContent||'');
                    }
                    bits.push(
                      node.getAttribute?.('aria-label')||'',
                      node.getAttribute?.('placeholder')||'',
                      node.getAttribute?.('data-automation-id')||'',
                      node.getAttribute?.('data-testid')||'',
                      node.getAttribute?.('name')||'',
                      node.getAttribute?.('autocomplete')||''
                    );
                    const own=node.closest?.('label');
                    if(own) bits.push(own.innerText||own.textContent||'');
                    const wrap=node.closest?.(
                      '[data-automation-id*=formField i],[data-automation-id*=field i],fieldset,'+
                      '[class*=field i],[class*=form i],div,li,tr'
                    );
                    const local=wrap?.querySelector?.(
                      'label,legend,[data-automation-id*=label i],[data-testid*=label i],[class*=label i]'
                    );
                    if(local) bits.push(local.innerText||local.textContent||'');
                    return clean(bits.filter(Boolean).join(' ')).slice(0,900);
                  };
                  const errorFor=node=>{
                    const ids=clean(node.getAttribute?.('aria-describedby')).split(' ').filter(Boolean);
                    // A node that names itself a description is the question's
                    // own text, not a complaint, while the control is not
                    // marked invalid (Avature: the privacy notice beside a
                    // ticked "I Acknowledge" stopped the account, 2026-12-25).
                    const flagged=node.getAttribute?.('aria-invalid')==='true';
                    const direct=ids.map(id=>document.getElementById(id)).filter(Boolean)
                      .filter(el=>{const own=`${el.id||''} ${el.getAttribute('class')||''}`;
                        return flagged||/error|invalid|alert|warn/i.test(own)||!/description|hint|help/i.test(own);})
                      .map(el=>clean(el.innerText||el.textContent||'')).filter(Boolean);
                    if(direct.length) return clean(direct.join(' '));
                    const wrap=node.closest?.('[data-automation-id*=field i],[class*=field i],fieldset,div,li,tr');
                    // A MESSAGE ABOUT THE CONTROL, NOT THE CONTROL OR A STATUS.
                    // SuccessFactors' picklist carries a polite live region
                    // ("One or more results available. Press Up or Down...")
                    // and its dial select sits inside an error-styled wrapper;
                    // both read as errors, so Country of Residence = Türkiye
                    // and Country/Region Code = Türkiye (+90) stayed "invalid"
                    // and the registration gate stopped a filled form.
                    const err=[...(wrap?.querySelectorAll?.(
                      '[role=alert],[aria-live=assertive],[class*=error i],[class*=invalid i]'
                    )||[])].find(el=>!el.contains(node) && visible(el)
                      && !/(^|\s)(hide|hidden|d-none|sr-only)(\s|$)/i.test(String(el.className||''))
                      && clean(el.innerText||el.textContent||''));
                    return clean(err?.innerText||err?.textContent||'');
                  };
                  const nodes=[...__EAA.deepQueryAll(
                    'input:not([type=hidden]):not([type=submit]):not([type=button]),textarea,select,'+
                    '[role=checkbox],[role=combobox],[aria-haspopup=listbox]'
                  )].filter(visible);
                  return nodes.map((node,index)=>{
                    node.setAttribute('data-eaa-auth-control',String(index));
                    const tag=String(node.tagName||'').toLowerCase();
                    const type=String(node.type||'').toLowerCase();
                    const role=String(node.getAttribute?.('role')||'').toLowerCase();
                    const label=labelFor(node);
                    let value='';
                    if(type==='checkbox'||role==='checkbox'){
                      value=(node.checked||node.getAttribute?.('aria-checked')==='true')?'Yes':'';
                    }else if(tag==='select'){
                      const opt=node.options?.[node.selectedIndex];
                      value=clean(opt?.text||opt?.value||'');
                      // "- Bitte auswählen -" is an empty selection, not an
                      // answer. Reported as a value it made a required country
                      // the engine had never touched look filled, so the
                      // caller never looked at the options and never learned
                      // that the applicant's own country was not among them.
                      if(!clean(opt?.value||'')||isPlaceholder(value)) value='';
                    }else{
                      value=clean(node.value||node.getAttribute?.('aria-valuetext')||node.getAttribute?.('data-value')||node.innerText||'');
                    }
                    let nativeValid=true; try{nativeValid=node.checkValidity();}catch(_){}
                    const error=errorFor(node);
                    const required=!!node.required||node.getAttribute?.('aria-required')==='true'||/\*/.test(label);
                    // A chooser's options travel with it: a required country
                    // whose only correct answer is not on the list cannot be
                    // answered by retrying, and the caller has to be able to
                    // see that rather than prompt a human every 20 seconds.
                    const options = tag==='select'
                      ? [...(node.options||[])].map(o=>clean(o.text||o.value)).filter(Boolean).slice(0,400)
                      : [];
                    return {index,tag,type,role,label,value,required,options,
                      valid:Boolean(nativeValid&&node.getAttribute?.('aria-invalid')!=='true'&&!error),
                      error};
                  });
                }
                """)
            ) or []
            return [dict(row) for row in rows]
        except Exception:
            return []

    def _fill_semantic_registration_fields(self, credentials: dict[str, str]) -> int:
        """Fill canonical registration fields without starving later controls.

        A framework may report a password control as temporarily ``invalid``
        until the rest of the form is complete.  Re-filling that already-correct
        password on every rescan used to starve First/Last Name forever on
        SuccessFactors.  V70 treats an exact live value match as completed for
        the *fill* phase, then lets the final validation gate decide whether a
        real constraint still remains.
        """
        personal = self.profile.personal
        email = str(credentials.get("email") or "").strip()
        password = str(credentials.get("password") or "")
        phone_digits = re.sub(r"\D", "", str(personal.get("phone") or ""))
        dial_digits = re.sub(r"\D", "", str(personal.get("phone_country_code") or applicant.dial()))
        local = applicant.strip_dial(phone_digits)
        full_phone = f"+{dial_digits}{local}" if local and dial_digits else local
        values = {
            "email": email,
            "username": re.sub(r"\W", "", email.split("@")[0]),
            "confirm_email": email,
            "password": password,
            "confirm_password": password,
            "first_name": str(personal.get("first_name") or ""),
            "last_name": str(personal.get("last_name") or ""),
            "full_name": " ".join(
                part for part in (
                    str(personal.get("first_name") or "").strip(),
                    str(personal.get("last_name") or "").strip(),
                ) if part
            ) or str(personal.get("full_name") or ""),
            "phone": full_phone,
            "street_address": str(personal.get("street_address") or ""),
            "address_line2": str(personal.get("address_line2") or ""),
            "postal_code": str(personal.get("postal_code") or ""),
            "contact_method": "Email",
            "job_title": self._latest_job_title(),
            "salutation": str(personal.get("title") or ""),
            "gender": str(personal.get("gender") or ""),
        }

        changed = 0
        attempts: dict[str, int] = {}
        for _ in range(20):
            inventory = self._registration_control_inventory()
            candidates: list[tuple[int, dict, str, str]] = []
            for info in inventory:
                key = self._registration_semantic_key(
                    f"{info.get('label','')} {info.get('type','')} {info.get('role','')}",
                    kind=str(info.get("type") or info.get("role") or ""),
                )
                wanted = values.get(key, "")
                if not wanted or key in {"country", "phone_country"}:
                    continue
                if str(info.get("type") or "") == "checkbox" or str(info.get("role") or "") == "checkbox":
                    continue
                # "Please don't use any special characters" (Siemens Energy,
                # Avature) refused "+905301234566": digits only there.
                if key == "phone" and re.search(
                    r"special characters|only digits|digits only|numbers only|nur ziffern|sonderzeichen",
                    f"{info.get('label','')} {info.get('error','')}", re.I,
                ):
                    wanted = re.sub(r"\D", "", wanted)
                current = str(info.get("value") or "")
                # An exact value match is complete for population purposes even
                # when React/browser validity is temporarily false. This is the
                # key anti-loop invariant for password/confirmation pairs.
                if current == wanted:
                    continue
                fingerprint = f"{key}:{int(info.get('index') or 0)}"
                if attempts.get(fingerprint, 0) >= 2:
                    continue
                # Blank fields first, then genuinely mismatched values. This
                # ensures First/Last Name are not starved by an earlier control.
                priority = 0 if not current.strip() else 1
                candidates.append((priority, info, wanted, fingerprint, key))

            if not candidates:
                break
            candidates.sort(key=lambda row: (row[0], int(row[1].get("index") or 0)))
            _, target_info, target_value, fingerprint, key = candidates[0]
            attempts[fingerprint] = attempts.get(fingerprint, 0) + 1
            try:
                loc = self.page.locator(
                    f'[data-eaa-auth-control="{int(target_info["index"])}"]'
                ).first
                if not loc.count() or not loc.is_visible() or not loc.is_enabled():
                    continue
                try:
                    if loc.evaluate("el => el.tagName === 'SELECT'"):
                        offered = loc.locator("option").all_text_contents()
                        if key == "salutation":
                            want = normalize_text(target_value).strip(" .")
                            choice = next((text for text in offered if normalize_text(text).strip(" .") == want), None)
                            if not choice:
                                continue
                        elif key == "job_title":
                            # Siemens: the list offers the experience rows
                            # entered above ("NORTHWIND IT and Software A.S. ...");
                            # the latest one is the current/last position.
                            title = normalize_text(target_value)
                            company = normalize_text(self._latest_company())
                            choice = next((text for text in offered if title and title in normalize_text(text)), None) \
                                or next((text for text in offered if company and company[:12] in normalize_text(text)), None)
                            if not choice:
                                continue
                        elif key == "gender":
                            male = normalize_text(target_value) in {"male", "man", "m"}
                            words = ({"male", "man", "mann", "mannlich", "männlich", "masculin", "masculino", "maschile", "erkek", "mr", "herr"}
                                     if male else {"female", "woman", "frau", "weiblich", "feminin", "féminin", "femenino", "kadin", "kadın", "ms", "mrs"})
                            choice = next((text for text in offered if normalize_text(text).strip(" .") in words), None)
                            if not choice:
                                continue
                        else:
                            choice = next((text for text in offered if normalize_text(text) in {"email", "e mail", "email only", "e mail only"}), None)
                            if target_value != "Email" or not choice:
                                continue
                        loc.select_option(label=choice, timeout=1_500)
                    else:
                        self._write_secret(loc, target_value, timeout=1_500)
                except Exception:
                    # Controlled React/legacy fallback: native setter + full
                    # input/change/blur event sequence, never keystroke spam.
                    loc.evaluate(
                        """(el,value)=>{
                          const proto=el instanceof HTMLTextAreaElement?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
                          const setter=Object.getOwnPropertyDescriptor(proto,'value')?.set;
                          setter?.call(el,value);
                          el.dispatchEvent(new Event('input',{bubbles:true}));
                          el.dispatchEvent(new Event('change',{bubbles:true}));
                          el.dispatchEvent(new Event('blur',{bubbles:true}));
                        }""",
                        target_value,
                    )
                try:
                    loc.press("Tab", timeout=400)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_fill_semantic_registration_fields")
                changed += 1
                self.page.wait_for_timeout(45)
            except Exception:
                continue
        return changed

    def _apply_registration_checkbox_policy(self) -> int:
        """Verified native/custom checkbox policy for account registration.

        Legal/privacy required YES; future-role retention YES; marketing/job
        notifications NO.  A click is never success unless live state changes.
        """
        try:
            return int(self.page.evaluate(
                deep_script(r"""
                async () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{if(!el)return false;const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
                  const legal=/(privacy|terms|data processing|personal data|consent|privacy statement|datenschutz|nutzungsbedingungen|applicable notice|privacy notice|i acknowledge|acknowledg\w* having read|creat\w*\s+(?:an?\s+|this\s+|my\s+)?account)/;  // Workday createAccountCheckbox: "I agree to creat(e|ing) this account"
                  const strongLegal=/(i\s+(?:have\s+)?(?:read|agree|accept|consent|acknowledge|understood)|i\s+confirm|have read and understood|privacy statement|privacy policy|terms of use|terms and conditions)/;
                  // E.S. Fox (SuccessFactors) "Hear more about career opportunities"
                  // (fbclc_campaignEmailEnabled) came ticked and stayed ticked.
                  const marketing=/(notification|job posting notification|newsletter|mailing list|marketing|promotional|job alerts|email updates|sms|hear (?:more )?(?:about|from)|keep me (?:informed|updated|posted)|stay (?:informed|in touch|up to date)|subscribe|campaign|news and|latest news)/;
                  const future=/(future job|future role|other suitable role|other suitable position|talent pool|talent community|contacted regarding other)/;
                  const stateOf=el=>!!(el?.checked||el?.getAttribute?.('aria-checked')==='true'||['checked','on','true','selected'].includes(norm(el?.getAttribute?.('data-state')||'')));
                  const textFor=el=>{
                    const bits=[]; const id=el.id||'';
                    if(id){const l=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(id)}"]`);if(l)bits.push(l.innerText||l.textContent||'');}
                    const ids=clean(el.getAttribute?.('aria-labelledby')).split(' ').filter(Boolean);
                    for(const x of ids){const n=document.getElementById(x);if(n)bits.push(n.innerText||n.textContent||'');}
                    bits.push(el.getAttribute?.('aria-label')||'',el.closest?.('label')?.innerText||'');
                    // The box's own words decide; its container is read only
                    // when it has none. CoreHR's terms box sits in a table
                    // whose text mentions "notification" elsewhere, and the
                    // required Terms & Conditions box was left as marketing.
                    const own=norm(bits.filter(Boolean).join(' '));
                    const row=el.closest?.('tr,li');
                    const rowText=row && row.querySelectorAll('input,select,textarea').length<=2 ? norm(row.innerText||'') : '';
                    if(own.length>=12) return own.slice(0,1800);
                    if(rowText.length>=12) return rowText.slice(0,1800);
                    const wrap=el.closest?.('[data-automation-id*=field i],[class*=field i],fieldset,div,li,tr');
                    const local=wrap?.querySelector?.('label,legend,[data-automation-id*=label i],[class*=label i]');
                    bits.push(local?.innerText||local?.textContent||'',wrap?.innerText||'');
                    // The drawn box stands alone and its sentence is the sibling:
                    // "[ ] I agree to the ... Privacy Statement" (Taleo Business,
                    // Milestone 2026-12-25). Read the box's own nearest text.
                    for(let n=el.parentElement,i=0;n&&i<4&&!norm(bits.filter(Boolean).join(' '));i++,n=n.parentElement){
                      if(n.querySelectorAll('input[type=checkbox],[role=checkbox]').length>1) break;
                      bits.push(n.innerText||'');
                    }
                    return norm(bits.filter(Boolean).join(' ')).slice(0,1800);
                  };
                  let changed=0;
                  const boxes=[...__EAA.deepQueryAll('input[type=checkbox],[role=checkbox]')].filter(b=>visible(b)||visible(b.closest?.('label'))||(/checkbox|ckbx/i.test(b.parentElement?.className||'')&&visible(b.parentElement)));  // a 0x0 box drawn by its <label> (wherewework.bg terms)
                  for(const box of boxes){
                    const text=textFor(box);
                    const required=!!box.required||box.getAttribute?.('aria-required')==='true'||/\*/.test(text)||strongLegal.test(text)||/\b(agree|consent|accept|confirm|einverstanden|zustimm|akkoord|acepto)\w*/.test(text);  // Workday: "I hereby provide my consent and agree to proceeding..."; Global Payments: "Check the box to confirm you wish to move forward with creating an account" (2026-11-25)
                    let want=null;
                    if(marketing.test(text)&&!future.test(text)) want=false;
                    if(want===null&&!box.required&&/campaign|marketing|newsletter|opt.?in|promo/i.test(`${box.id||''} ${box.name||''}`)) want=false;
                    if(future.test(text)) want=true;
                    if(required&&legal.test(text)&&!(want===false&&!box.required)) want=true;  // a newsletter that mentions personal data is still a newsletter
                    // A bare "I Agree" names its consent in its own id (Workday
                    // createAccountCheckbox, Accenture): the account consent.
                    if(want===null&&required&&/create.?account|accept.?terms|terms.?(and|&).?conditions|privacy/i.test(`${box.id||''} ${box.name||''} ${box.getAttribute?.('data-automation-id')||''}`)) want=true;
                    // Workday's createAccountCheckbox gates the Create Account
                    // button whatever it says: "Yes, I would like to create an
                    // account" (Centrica, Vantage) has no agree/confirm word.
                    if(want===null&&/^createAccountCheckbox$/i.test(box.getAttribute?.('data-automation-id')||'')) want=true;
                    if(want===null||stateOf(box)===want) continue;
                    const before=stateOf(box);
                    // Taleo Business hides the input and listens on the box it draws
                    // around it; the hidden one ticked "passed" and Next refused.
                    const drawn=box.matches?.('input')&&!visible(box)&&!visible(box.closest?.('label'))&&/checkbox|ckbx/i.test(box.parentElement?.className||'')&&visible(box.parentElement)?box.parentElement:null;
                    if(drawn){
                      try{drawn.click();}catch(_){}
                      await new Promise(r=>setTimeout(r,60));
                      if(stateOf(box)===want){changed++;continue;}
                    }
                    try{box.click();}catch(_){}
                    await new Promise(r=>setTimeout(r,40));
                    if(stateOf(box)===want){changed++;continue;}
                    if(box.matches?.('input[type=checkbox]')){
                      const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'checked')?.set;
                      setter?.call(box,want);
                      box.dispatchEvent(new Event('input',{bubbles:true}));
                      box.dispatchEvent(new Event('change',{bubbles:true}));
                      await new Promise(r=>setTimeout(r,20));
                    }else{
                      const id=box.id||'';
                      const label=id?document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(id)}"]`):box.closest?.('label');
                      try{label?.click();}catch(_){}
                      await new Promise(r=>setTimeout(r,30));
                    }
                    if(stateOf(box)===want) changed++;
                  }
                  return changed;
                }
                """)
            ) or 0)
        except Exception:
            return 0

    def _apply_registration_radio_policy(self) -> int:
        """Resolve deterministic account-registration radio groups.

        SuccessFactors exposes required profile-visibility choices during
        account creation.  These are not application questions and should not
        consume an LLM call.  Choose the least-broad recruiter visibility that
        still allows the current application: recruiters managing jobs applied
        to -> country/region -> worldwide.
        """
        try:
            result = self.page.evaluate(
                deep_script(r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{if(!el)return false;const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
                  const radios=[...__EAA.deepQueryAll('input[type=radio],[role=radio]')].filter(visible);
                  const groups=new Map();
                  const groupKey=(el,i)=>el.getAttribute('name')||el.getAttribute('data-automation-id')||`anon-${i}`;
                  radios.forEach((el,i)=>{const k=groupKey(el,i);if(!groups.has(k))groups.set(k,[]);groups.get(k).push(el);});
                  const textFor=el=>{
                    const bits=[];
                    if(el.id){const l=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);if(l)bits.push(l.innerText||l.textContent||'');}
                    bits.push(el.getAttribute('aria-label')||'',el.closest('label')?.innerText||'');
                    // No label at all (Ørsted SuccessFactors): the radio's own box, the
                    // nearest ancestor holding this radio alone, carries its text.
                    if(!clean(bits.join(''))){
                      let n=el.parentElement;
                      for(let i=0;n&&i<4;i++,n=n.parentElement){
                        if(n.querySelectorAll('input[type=radio]').length===1&&clean(n.innerText).length>10){bits.push(n.innerText);break;}
                      }
                    }
                    return clean(bits.filter(Boolean).join(' '));
                  };
                  let changed=0;
                  for(const els of groups.values()){
                    if(!els.length||els.some(x=>x.checked||x.getAttribute('aria-checked')==='true')) continue;
                    let root=els[0].parentElement;
                    for(let depth=0;root&&depth<7;depth++,root=root.parentElement){
                      const inside=els.every(x=>root.contains(x));
                      const t=norm(root.innerText||'');
                      if(inside&&t.length<2600&&/(make my profile visible|profile visib|visibility of my profile|visible to|considered for (?:similar|other) (?:positions|jobs|roles)|consider my (?:candidate )?profile for|make my data (?:only )?accessible|profile being made available|made available (?:only )?to relevant)/.test(t)) break;
                    }
                    const context=norm(root?.innerText||'');
                    if(!/(make my profile visible|profile visib|visibility of my profile|visible to|considered for (?:similar|other) (?:positions|jobs|roles)|consider my (?:candidate )?profile for|make my data (?:only )?accessible|profile being made available|made available (?:only )?to relevant)/.test(context)) continue;
                    // Siemens Energy (Avature): "Make my data accessible to all relevant
                    // group companies worldwide to consider me for open positions" is the
                    // future-opportunities consent the applicant gives (2026-11-22).
                    if(/make my data (?:only )?accessible/.test(context)){
                      const wide=els.find(el=>/all relevant|worldwide|consider me for open positions/.test(norm(textFor(el))));
                      if(wide){ try{wide.click();}catch(_){} if(wide.checked||wide.getAttribute('aria-checked')==='true') changed++; continue; }
                    }
                    const ranked=els.map(el=>({el,text:norm(textFor(el))})).sort((a,b)=>{
                      const narrow=x=>/only.*(?:recruiter.*)?(?:jobs?|positions?).*(?:apply|applied)/.test(x)||/only to relevant employees (?:handling|managing) my (?:job )?application/.test(x);
                      const score=x=>narrow(x)?0:
                        /(?:recruiter|companies).*(?:country|region)/.test(x)?1:
                        /worldwide|any company recruiter/.test(x)?2:9;
                      return score(a.text)-score(b.text);
                    });
                    const pick=ranked.find(x=>/only.*(?:recruiter.*)?(?:jobs?|positions?).*(?:apply|applied)/.test(x.text)||/only to relevant employees (?:handling|managing) my (?:job )?application/.test(x.text)) ||
                               ranked.find(x=>/(?:recruiter|companies).*(?:country|region)/.test(x.text)) ||
                               ranked.find(x=>/worldwide|any company recruiter/.test(x.text));
                    if(!pick) continue;
                    try{pick.el.click();}catch(_){
                      if(pick.el.matches('input[type=radio]')){
                        const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'checked')?.set;
                        setter?.call(pick.el,true);
                        pick.el.dispatchEvent(new Event('input',{bubbles:true}));
                        pick.el.dispatchEvent(new Event('change',{bubbles:true}));
                      }
                    }
                    if(pick.el.checked||pick.el.getAttribute('aria-checked')==='true') changed++;
                  }
                  return changed;
                }
                """)
            ) or 0
            if result:
                self.page.wait_for_timeout(60)
            return int(result)
        except Exception:
            return 0

    def _registration_required_radio_issues(self) -> list[str]:
        """Return required account radio groups that still have no selection."""
        try:
            rows = self.page.evaluate(
                deep_script(r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const visible=el=>{if(!el)return false;const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
                  const radios=[...__EAA.deepQueryAll('input[type=radio],[role=radio]')].filter(visible);
                  const groups=new Map();
                  radios.forEach((el,i)=>{const k=el.getAttribute('name')||`anon-${i}`;if(!groups.has(k))groups.set(k,[]);groups.get(k).push(el);});
                  const out=[];
                  for(const els of groups.values()){
                    if(!els.length||els.some(x=>x.checked||x.getAttribute('aria-checked')==='true')) continue;
                    let root=els[0].parentElement,best=null;
                    for(let depth=0;root&&depth<7;depth++,root=root.parentElement){
                      if(!els.every(x=>root.contains(x))) continue;
                      const text=clean(root.innerText||'');
                      if(text&&text.length<2600) best={root,text};
                      if(root.matches?.('fieldset,[role=radiogroup],[role=group]')) break;
                    }
                    const text=best?.text||'';
                    const required=els.some(x=>x.required||x.getAttribute('aria-required')==='true') ||
                      /\*/.test(text) || /required/i.test(text);
                    if(!required) continue;
                    const firstLine=clean(text.split(/\n/)[0]||'required choice');
                    out.push(firstLine.slice(0,220)||'required choice');
                  }
                  return out;
                }
                """)
            ) or []
            return [str(x) for x in rows if str(x).strip()][:8]
        except Exception:
            return []

    def _required_value_not_on_offer(self) -> tuple[str, str] | None:
        """A required chooser whose only correct answer is not among its options.

        Returns (label, wanted) for the first such control, or None. Only the
        profile's OWN answer counts: this never reports a control the engine
        simply failed to reach, and it never proposes a substitute.
        """
        personal = self.profile.personal
        wanted_by_key = {
            "country": str(
                personal.get("country_residence") or personal.get("country") or ""
            ).strip(),
        }
        for info in self._registration_control_inventory():
            label = str(info.get("label") or "").strip()
            if not bool(info.get("required")):
                continue
            if str(info.get("value") or "").strip():
                continue
            key = self._registration_semantic_key(
                label, kind=str(info.get("type") or info.get("role") or "")
            )
            wanted = wanted_by_key.get(key, "")
            if not wanted:
                continue
            options = [str(item) for item in (info.get("options") or []) if str(item).strip()]
            if not options:
                continue
            if find_option(wanted, options) is None:
                return self._display_label(label) or key, wanted
        return None

    @staticmethod
    def _display_label(label: str) -> str:
        """The human half of an inventory label.

        `labelFor` deliberately concatenates every naming attribute it can
        find, which is right for matching and wrong for the one line the
        operator reads: "Land/Region des Wohnorts:* Land/Region des Wohnorts
        fbclc_country off" says the same thing three times and then names a
        DOM id. The visible label ends at its colon or asterisk.
        """
        text = " ".join(str(label or "").split())
        head = re.split(r"[:*]", text, maxsplit=1)[0].strip(" -–—")
        return head or text

    def _registration_required_issues(self) -> list[str]:
        """Extractor-independent account pre-submit gate."""
        issues: list[str] = []
        for info in self._registration_control_inventory():
            label = str(info.get("label") or "required field").strip()
            key = self._registration_semantic_key(label, kind=str(info.get("type") or info.get("role") or ""))
            value = str(info.get("value") or "").strip()
            required = bool(info.get("required"))
            text = normalize_text(label)
            strong_legal = any(token in text for token in (
                "i have read", "i agree", "privacy statement", "privacy policy",
                "terms of use", "terms and conditions", "personal data",
            ))
            marketing = any(token in text for token in (
                "notification", "newsletter", "marketing", "job alert", "email update", "sms",
            ))
            future = any(token in text for token in (
                "future job", "future role", "other suitable", "talent pool", "talent community",
            ))
            is_checkbox = str(info.get("type") or "") == "checkbox" or str(info.get("role") or "") == "checkbox"
            if strong_legal and not marketing and not future:
                required = True
            if required:
                if is_checkbox and normalize_text(value) not in {"yes", "true", "1", "checked"}:
                    issues.append(label)
                    continue
                if not is_checkbox and not value:
                    issues.append(label)
                    continue
                if not bool(info.get("valid", True)):
                    # Wrapper-level error text on legacy/SuccessFactors pages
                    # often bleeds from the *next* empty field into an already
                    # correct email/password/name control.  Do not loop on a
                    # populated canonical identity/credential field here; the
                    # confirmation checks below and the site's own submit
                    # validation remain authoritative.
                    if key in {"email", "confirm_email", "password", "confirm_password", "first_name", "last_name", "full_name", "phone"} and value:
                        continue
                    # A chosen list row is an answer; a stale invalid flag on
                    # it is not (Deloitte SF "Country/Region Code" on Türkiye
                    # (+90) blocked the account four times, 37 s each).
                    if value and str(info.get("type") or "").startswith("select"):
                        continue
                    # "X is required" beside an X that holds a value is the
                    # site's blur check from before the value arrived
                    # (SuccessFactors' dial select: "Country/Region Code is
                    # required" under Türkiye (+90)). The submit re-validates.
                    # A HINT THE VALUE FITS IS NO COMPLAINT: "Postal Code Format
                    # = NNNNN" under five digits stopped MetLife's account (2026-12-25).
                    mask = re.search(r"(?i)\bformat\s*[=:]\s*([NA9#X -]{3,12})\s*$", str(info.get("error") or ""))
                    if value and mask and re.fullmatch("".join(
                        r"\d" if c in "N9#nx" else "[A-Za-z]" if c in "Aa" else r"\w" if c == "X" else re.escape(c)
                        for c in mask.group(1).strip()
                    ), value):
                        continue
                    if value and re.search(
                        r"\b(required|mandatory|erforderlich|pflichtfeld|obligatoire|obligatorio|obbligatorio|verplicht|zorunlu)\b",
                        normalize_text(str(info.get("error") or "")),
                    ):
                        continue
                    issues.append(label)
                    continue
        # Required radio groups are a separate semantic surface.  In
        # particular SuccessFactors profile-visibility controls are not present
        # in the ordinary input/select inventory.
        issues.extend(self._registration_required_radio_issues())

        issues.extend(self._foreign_painted_country())

        # Confirmation values must match, independent of native validity timing.
        try:
            vals = self.page.evaluate(
                deep_script(r"""
                () => [...__EAA.deepQueryAll('input:not([type=hidden])')]
                  .filter(el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';})
                  .map(el=>({type:String(el.type||'').toLowerCase(),value:String(el.value||''),hint:[el.name,el.id,el.getAttribute('data-automation-id'),el.getAttribute('aria-label'),el.placeholder].filter(Boolean).join(' ')}))
                """)
            ) or []
            emails=[]; passwords=[]
            # An address only ever lives in a typed field. SuccessFactors'
            # marketing checkbox is named fbclc_emailEnabled and carries the
            # value "on", so matching on the hint alone gave three "emails" --
            # two identical addresses and "on" -- and the run reported an email
            # confirmation mismatch on a form whose two addresses agreed.
            textual={"", "text", "email"}
            for row in vals:
                # "signup-with-email-first-name" is not an e-mail box (Lonza).
                hint=_WITH_EMAIL_PREFIX_RX.sub("", normalize_text(str(row.get("hint") or "")))
                typ=str(row.get("type") or "")
                val=str(row.get("value") or "")
                if typ in textual and (
                    typ=="email" or "email" in hint or "e mail" in hint
                ):
                    emails.append(val)
                if typ=="password":
                    passwords.append(val)
            if len([x for x in emails if x]) >= 2 and len(set(x for x in emails if x)) > 1:
                issues.append("Email confirmation")
            if len([x for x in passwords if x]) >= 2 and len(set(x for x in passwords if x)) > 1:
                issues.append("Password confirmation")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_registration_required_issues")
        out=[]; seen=set()
        for item in issues:
            key=normalize_text(item)
            if key and key not in seen:
                seen.add(key); out.append(item)
        return out[:12]

    _PASSWORD_MIN_RX = re.compile(
        r"(?:minimum(?: of)?|at least|min\.?|mindestens|minimal|au moins|al menos|minimaal|en az)\s*(\d{1,2})\s*"
        r"(?:characters?|chars?|zeichen|caract\w*|tekens|karakter)",
        re.I,
    )

    def _fit_password_policy(self, credentials: dict[str, str]) -> None:
        """Lengthen the stored password to the length this portal demands.

        Swift's Workday asks for at least 17 characters; the stored password
        was refused, no account was made, and every later sign-in failed. The
        stored password is repeated up to that length (its own complexity is
        kept), saved for this host, and used for both registration and login.
        """
        password = str(credentials.get("password") or "")
        try:
            text = str(self.page.evaluate("() => document.body ? document.body.innerText.slice(0, 20000) : ''") or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fit_password_policy")
            return
        wanted = max((int(m.group(1)) for m in self._PASSWORD_MIN_RX.finditer(text)), default=0)
        if not password or wanted <= len(password) or wanted > 64:
            return
        longer = (password * (wanted // len(password) + 1))[:wanted]
        credentials["password"] = longer
        try:
            self.vault.set(self.page.url, str(credentials.get("email") or ""), longer, status="lengthened")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fit_password_policy.vault")
        print(f"      [ACCOUNT] portal en az {wanted} karakter istiyor; kayıtlı parola tekrarlanarak uzatıldı ve bu site için kasaya yazıldı")
        obs.event("account.password_lengthened", host=str(self.page.url)[:80], length=wanted)

    #: A consent that counts the clicks on its own links. Dayforce: "I agree
    #: ... I clicked the links above and reviewed these documents" -- ticked
    #: without opening them, Next answered "You must click on the links to
    #: review the policy statement and the terms and conditions".
    _POLICY_LINKS_JS = r"""
    () => {
      const E = window.__EAA;
      // The box can live in a shadow root (Dayforce <evr-checkbox>).
      const up = n => n && (n.parentElement || (n.getRootNode && n.getRootNode().host) || null);
      for (const el of E.deepQueryAll('[data-eaa-policy-link],[data-eaa-policy-box]')) {
        el.removeAttribute('data-eaa-policy-link'); el.removeAttribute('data-eaa-policy-box');
      }
      const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
      const shown = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      const demands = /click(?:ed)?\s+(?:on\s+)?the\s+links?|(?:open|opened|read)\s+the\s+links?|reviewed\s+(?:these|the)\s+documents|links?\s+(?:above|below)\s+(?:and|to)\s+review/i;
      const policy = /privacy|terms|policy|conditions|datenschutz|nutzungsbedingungen|confidentialit|privacidad|t[eé]rminos/i;
      const boxes = E.deepQueryAll('input[type=checkbox],[role=checkbox]')
        .filter(b => shown(b) || shown(up(b) || b));
      let found = 0;
      for (const box of boxes) {
        let scope = up(box), text = '';
        for (let d = 0; scope && d < 7; d++, scope = up(scope)) {
          text = clean(scope.innerText);
          if (demands.test(text) || text.length > 1200) break;
        }
        if (!demands.test(text)) continue;
        let area = up(box), links = [];
        for (let d = 0; area && d < 9; d++, area = up(area)) {
          links = [...area.querySelectorAll('a[href]')].filter(a => shown(a) && policy.test(clean(a.innerText) + ' ' + a.getAttribute('href')));
          if (links.length) break;
        }
        if (!links.length) continue;
        box.setAttribute('data-eaa-policy-box', '1');
        for (const a of links) { a.setAttribute('data-eaa-policy-link', String(found)); found++; }
        break;
      }
      return found;
    }
    """

    def _review_required_policy_links(self) -> bool:
        """Open the policy links a consent demands, then let the policy tick it."""
        try:
            count = int(self.page.evaluate(deep_script(self._POLICY_LINKS_JS)) or 0)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "account.policy_links.scan")
            return False
        if not count or getattr(self, "_policy_links_reviewed", "") == str(self.page.url):
            return False
        self._policy_links_reviewed = str(self.page.url)
        context = self.page.context
        for index in range(min(count, 4)):
            link = self.page.locator(f'[data-eaa-policy-link="{index}"]').first
            before_pages = set(context.pages)
            before_url = str(self.page.url)
            try:
                link.click(timeout=4_000)
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "account.policy_links.click")
                continue
            self.page.wait_for_timeout(1_200)
            for extra in [p for p in context.pages if p not in before_pages]:
                try:
                    extra.close()
                except Exception as exc:  # noqa: BLE001
                    obs.swallowed(exc, "account.policy_links.close")
            if str(self.page.url) != before_url:
                try:
                    self.page.go_back(wait_until="domcontentloaded", timeout=15_000)
                    self.page.wait_for_timeout(800)
                except Exception as exc:  # noqa: BLE001
                    obs.swallowed(exc, "account.policy_links.back")
            try:
                self.page.bring_to_front()
            except Exception:  # noqa: BLE001
                pass
        # The tick has to come AFTER the links: clear it so the checkbox
        # policy sets it again.
        try:
            box = self.page.locator('[data-eaa-policy-box="1"]').first
            if box.count() and (box.is_checked() if box.evaluate("e => e.type === 'checkbox'") else
                                box.get_attribute("aria-checked") == "true"):
                box.click(timeout=3_000, force=True)
                self.page.wait_for_timeout(200)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "account.policy_links.untick")
        print(f"      [ACCOUNT-GATE] onay kutusu bağlantıların açılmasını istiyor; {count} politika bağlantısı açılıp kapatıldı")
        obs.event("account.policy_links_reviewed", count=count)
        return True

    def _fill_registration(self, credentials: dict[str, str]) -> None:
        self._fit_password_policy(credentials)
        self._review_required_policy_links()
        # One semantic account-form engine for every ATS. CSS/name selectors are
        # only fallbacks; labels/data-automation attributes are the primary truth.
        self._fill_semantic_registration_fields(credentials)

        # Native country/residence/dial selects are cheap to normalize in one
        # DOM pass. Custom variants are handled by semantic controls/validation.
        self._select_registration_countries()
        self._apply_registration_radio_policy()
        self._apply_registration_checkbox_policy()
        self._accept_registration_privacy_action()
        self._apply_registration_radio_policy()
        self._apply_registration_checkbox_policy()

        # Legacy structural fallbacks cover extremely old forms with no usable
        # label/automation metadata, but are no longer the primary mechanism.
        personal = self.profile.personal
        email = str(credentials.get("email") or "").strip()
        password = str(credentials.get("password") or "")
        self._fill_all(", ".join(self.EMAIL_INPUTS), email, max_items=6)
        self._fill_all(self.ACCOUNT_PASSWORD_INPUT, password, max_items=4)
        self._fill_first((
            'input[name*="first" i]', 'input[id*="first" i]', 'input[autocomplete="given-name"]'
        ), str(personal.get("first_name") or ""))
        self._fill_first((
            'input[name*="last" i]', 'input[id*="last" i]', 'input[autocomplete="family-name"]'
        ), str(personal.get("last_name") or ""))

    #: The "type the code we mailed you" step. Its inputs are usually one box
    #: per digit with no useful name, so the shape counts as much as the words.
    VERIFY_URL_RX = re.compile(
        r"/(?:verification|verify|confirm|otp|code)(?:[/?#]|$)", re.I
    )
    VERIFY_SUBMIT_PATTERNS = (
        r"^\s*verify\s*$", r"^\s*confirm\s*$", r"^\s*continue\s*$",
        r"^\s*submit\s*$", r"^\s*next\s*$", r"^\s*doğrula\s*$", r"^\s*dogrula\s*$",
        r"^\s*onayla\s*$", r"^\s*best[aä]tigen\s*$", r"^\s*bevestigen\s*$",
        # Bizneo speaks the browser's or the country's language: "Verificar"
        # (Noesis) stood beside the typed code and was never pressed.
        r"^\s*(?:verificar|comprobar|validar|confirmar|v[eé]rifier|valider|confirmer|verifica|conferma|verifi[eë]ren|controleren|bekr[aä]fta|verifiera|bekræft|verifiser|vahvista|zweryfikuj|potwierd[zź]|ov[eě][rř]it|potvrdit|meger[oő]s[ií]t[eé]s|verific[aă]|confirm[aă]|[uü]berpr[uü]fen|verifizieren)\s*$",
    )

    def _page_is_fillable_form(self, *, after_create: bool = False) -> bool:
        """The wall is behind us and what stands here is a form to fill.

        Measured on the live portal: after the mailed code, emagine shows
        Country / First name / Last name as Angular Material controls whose
        inputs carry no name, id or placeholder at all. No selector-based
        registration filler can answer that page - the form engine can, because
        it reads labels from the composed tree. So the gate's job ends here and
        it says so, instead of reporting that registration failed.
        """
        try:
            census = control_census(self.page)
        except Exception:
            return False
        if after_create:
            # A SIGN-UP PRE-STEP IS A FORM. Microsoft's "Create an account"
            # opens "Please review before continuing": Country/region, the
            # AI-insights choice and consents, then Submit -- no e-mail, no
            # password, and every word on it says "account". The form engine
            # answers it; the e-mail/password step that follows comes back here.
            return (
                int(census.get("field_count") or 0) >= 1
                and int(census.get("password_count") or 0) == 0
            )
        return (
            int(census.get("field_count") or 0) >= 2
            and int(census.get("password_count") or 0) == 0
            and not bool(census.get("account_words"))
        )

    def _verification_inputs(self) -> list:
        """The code boxes on this page, in order, or an empty list."""
        # A late Workday challenge keeps the application URL and can have a
        # single input. Never infer OTP from four ordinary profile inputs.
        # STRIPE EMBEDS GREENHOUSE IN A FRAME: its eight code boxes were
        # never seen, the run waited for a link and the application was
        # left unsent twice (2026-11-12/13). App frames are searched too.
        try:
            from .probe.vendor_frames import app_frames
            scopes = [self.page] + [f for f in app_frames(self.page) if f is not self.page.main_frame]
        except Exception:  # noqa: BLE001
            scopes = [self.page]
        for scope in scopes:
          try:
            inputs = scope.locator('input')
            indices = inputs.evaluate_all(r"""nodes => {
              const words=/verification code|security code|authentication code|one.time code|enter.{0,30}code|code.{0,60}(?:sent|email)|\*{2,}[^\s@]*@|doğrulama kodu|dogrulama kodu|bestätigungscode/i;
              const pageCode=words.test(document.body?.innerText||'')
                || /\/(?:verification|verify|confirm|otp|code)(?:[/?#]|$)/i.test(location.href);
              return nodes.flatMap((el,i)=>{
                const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                if(el.disabled||el.readOnly||r.width<2||r.height<2||s.visibility==='hidden'||s.display==='none') return [];
                if(!['text','tel','number','','password'].includes(el.type)) return [];
                const label=[el.name,el.id,el.getAttribute('aria-label'),el.placeholder,
                  ...[...(el.labels||[])].map(x=>x.innerText)].join(' ');
                if(/postal|postcode|zip|country|phone number/i.test(label)) return [];
                // Eightfold stamps autocomplete=one-time-code on EVERY box to
                // stop autofill; Eaton's Middle Name / City / LinkedIn read as
                // code boxes and the run waited for a code never sent
                // (2026-11-13). The attribute counts only on a box whose own
                // label names nothing else.
                const otherField=/name|address|city|linkedin|url|e-?mail|phone|number|street|company|title|salary|website/i.test(label);
                if(/\bsponsor|\bvisa\b|\bwork authori[sz]ation\b/i.test(label)) return [];  // "STEM OTP" (ECI)
                const explicit=(el.autocomplete==='one-time-code' && !otherField)||/otp|(?:verification|authentication|security).?code|passcode|one.?time.?(?:password|code)/i.test(label);
                // SuccessFactors masks its mailed passcode: type=password counts
                // only when the box names itself a code.
                if(el.type==='password' && !explicit) return [];
                // Bending Spoons: one nameless box, inputmode=numeric maxlength=8,
                // under "Enter the 8-digit code below" -- the box's shape names it.
                const shaped=el.inputMode==='numeric' && el.maxLength>=4 && el.maxLength<=12;
                return explicit || (pageCode && (/\bcode\b/i.test(label)||el.maxLength===1||shaped)) ? [i] : [];
              });
            }""")
            if indices:
                return [inputs.nth(i) for i in indices]
          except Exception:  # noqa: BLE001
            continue
        return []

    def _verification_step_visible(self) -> bool:
        return bool(self._verification_inputs())

    def _expected_code_length(self) -> int:
        """The length the page asks for: "enter the 8-character code"."""
        try:
            match = re.search(
                r"\b(\d{1,2})[- ]?(?:character|char|digit|stellig\w*|haneli|caract\w*|cifre|cijfer\w*)",
                self._text(),
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_expected_code_length")
            return 0
        n = int(match.group(1)) if match else 0
        return n if 4 <= n <= 12 else 0

    def _code_senders(self) -> list[str]:
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        parts = [piece for piece in host.split(".") if piece not in {"www", "portal", "com", "org", "net", "io"}]
        # A hosted portal mails from the employer's own domain: mybvi.my.
        # salesforce-sites.com wrote from mybviportal@bvimedical.com. The
        # brand without its "my"/"careers" prefix is what the sender carries.
        generic = r"(?:my|careers?|jobs?|apply|join|recruit(?:ing)?|karriere)"
        named = [piece for piece in parts if not re.fullmatch(generic, piece)]
        brand = re.sub(rf"^{generic}[-_]?", "", named[0]) if named else ""
        extra = [brand] if len(brand) >= 3 and brand not in parts[:1] else []
        # The registrable name itself: Amazon's identity host
        # (atozpublic.idprism-auth.amazon.com) mails from amazon.jobs.
        labels = host.split(".")
        if len(labels) >= 2 and len(labels[-2]) >= 4 and labels[-2] not in extra:
            extra.append(labels[-2])
        # A SHARED HOST NAMES ITS EMPLOYER IN THE ADDRESS: SuccessFactors'
        # career5.successfactors.eu/careers?company=Bombardier mails from
        # BTALENT@bombardier.com. The tenant the page (or the run) named.
        try:
            tenant_key = self.registry._key(str(self.page.url or ""))
            tenant = re.sub(r"[^a-z]", "", tenant_key.split("=", 1)[1]) if "?company=" in tenant_key else ""
            tenant = re.sub(r"(?:p\d*|prod|hcm\d*|careers?)$", "", tenant)
            if len(tenant) >= 4 and tenant not in extra:
                extra.append(tenant)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_code_senders.tenant")
        return [s for s in [host, ".".join(host.split(".")[-2:])] + parts[:1] + extra if s]

    def _agree_to_employer_policy(self) -> bool:
        """Press Agree on the privacy window that follows an accepted code.

        ADP myjobs covers the code page with "Employer Privacy Policy --
        Disagree / Agree" once the code is right; it was read as "code not
        accepted" and the application was dropped (2026-12-25). Only a window
        offering BOTH answers, naming a privacy policy, drawn on top.
        """
        try:
            marked = self.page.evaluate(deep_script(r"""() => {
              const name=el=>String(el.innerText||el.textContent||el.getAttribute('aria-label')||'').replace(/\s+/g,' ').trim();
              const up=el=>el.assignedSlot||el.parentElement||(el.getRootNode&&el.getRootNode().host)||null;
              const all=[...__EAA.deepQueryAll('button,[role=button],sdf-button')].filter(el=>{
                const b=el.getBoundingClientRect(); return b.width>2&&b.height>2&&__EAA.visible(el);});
              const no=all.find(el=>/^(?:disagree|decline|i do not agree)$/i.test(name(el)));
              if(!no) return false;
              for(const yes of all.filter(el=>/^(?:i )?agree$|^accept$/i.test(name(el)))){
                const b=yes.getBoundingClientRect(), hit=__EAA.hitAt(b.left+b.width/2,b.top+b.height/2);
                let on=false; for(let n=hit;n;n=up(n)) if(n===yes||yes.contains(n)){on=true;break;}
                if(!on) continue;
                // Aptiv: both buttons in the window's shadow root, the title outside it;
                // contains() stops at that border (2026-12-27).
                const owners=new Set(); for(let n=no;n;n=up(n)) owners.add(n);
                let box=yes; while(box&&!(owners.has(box)&&/privacy (?:policy|notice|statement)|datenschutz/i.test(box.textContent||''))) box=up(box);
                if(!box||box===document.body||box===document.documentElement) continue;
                // Some keep Agree dead until the text is read to its end.
                for(const n of [box,...__EAA.deepQueryWithin(box,'*')]) if(n.scrollHeight>n.clientHeight+40) n.scrollTop=n.scrollHeight;
                yes.setAttribute('data-eaa-policy-agree','1');
                return true;
              }
              return false;
            }"""))
            if not marked:
                return False
            self.page.wait_for_timeout(400)
            self.page.locator('[data-eaa-policy-agree="1"]').first.click(timeout=4_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_agree_to_employer_policy")
            return False
        print("      -> işverenin gizlilik politikası onaylandı")
        obs.event("account.employer_policy_agreed")
        return True

    def _photograph_code_step(self, tag: str) -> None:
        """What the site shows around the mailed code (password boxes draw dots)."""
        try:
            folder = Path(__file__).resolve().parents[3] / "data" / "external_debug" / "local"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{time.strftime('%Y%m%d_%H%M%S')}_account_code_{tag}.png"
            if capture_png(self.page, str(path)):
                print(f"      [SS] kod adımı ({tag}): {path.name}")
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_photograph_code_step")

    def _create_after_code(self) -> bool:
        """Press Create Account when the accepted code left its form open.

        SuccessFactors verifies the e-mail INSIDE the account form; the account
        exists only after the form's own button. Without it the next step
        signed in to an account that was never made (Volkswagen, 2026-12-25).
        """
        try:
            self.page.wait_for_timeout(800)
            self._photograph_code_step("accepted")
            if not self._registration_form_visible():
                return False
            if _active_captcha_dom(self.page) and not _captcha_solution_present(self.page):
                return False
            # The code round trip comes back with the password boxes, the profile
            # visibility and the terms empty again: fill them before the press.
            self._fill_registration(self._credentials())
            issues = self._registration_required_issues()
            if issues and self.question_filler is not None:
                print("      [ACCOUNT-GATE] kod sonrası boşalan alanlar: " + ", ".join(issues[:6]))
                self.question_filler()
            try:
                from .ats.flow.action import _close_notice_modal
                _close_notice_modal(self)
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "_create_after_code.policy_dialog")
            button = find_clickable(self.page, self.SUBMIT_CREATE_PATTERNS, prefer_bottom=True)
            if button is None:
                return False
            print("      -> kod kabul edildi; kayıt formunun kendi düğmesi basılıyor")
            obs.event("account.create_after_code", url=str(self.page.url)[:200])
            self._photograph_code_step("before_create")
            safe_click(button, timeout=6_000)
            for _ in range(25):
                self.page.wait_for_timeout(400)
                if not self._registration_form_visible():
                    self._photograph_code_step("after_create")
                    return True
            # Still open: say what the page complains about (never a value).
            state = self.page.evaluate(r"""() => {
              const vis = el => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
              const said = [...document.querySelectorAll('[role=alert],[class*=error i],[id*=error i],[aria-live]')]
                .filter(vis).map(e => (e.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean).slice(0, 8);
              const boxes = [...document.querySelectorAll('input:not([type=hidden]),select')].filter(vis)
                .map(e => `${e.type}:${e.id || e.name}:${e.type === 'checkbox' ? e.checked : (e.value ? 'filled' : 'EMPTY')}${e.disabled ? ':disabled' : ''}`).slice(0, 25);
              const buttons = [...document.querySelectorAll('button,input[type=submit],input[type=button],a[role=button]')].filter(vis)
                .map(e => `${(e.innerText || e.value || '').trim().slice(0, 30)}${e.disabled || e.getAttribute('aria-disabled') === 'true' ? ':disabled' : ''}`).slice(0, 15);
              return {said, boxes, buttons};
            }""")
            print(f"      ! kayıt formu açık kaldı: {str(state)[:900]}")
            obs.event("account.create_after_code_open", state=str(state)[:1500])
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_create_after_code")
        return False

    def _clear_verification_step(
        self, since: float, *, timeout_seconds: float = 90.0, code: str = "",
    ) -> bool:
        """Read the mailed code and type it. The mailbox is only ever read.

        This is the last step of creating an account by e-mail, not an extra
        feature: emagine answers "Sign up with email" with six empty boxes and
        nothing else, so a run that cannot type a code cannot finish the
        account it just started.
        """
        if not self._verification_step_visible():
            return False
        code = code or fetch_verification_code(
            self._code_senders(), since=since, timeout_seconds=timeout_seconds,
            length=self._expected_code_length(),
        )
        if not code:
            return False

        boxes = self._verification_inputs()
        if not boxes:
            return False
        try:
            boxes[0].click()
            if len(boxes) >= len(code):
                # One box per digit: type through the keyboard so the widget's
                # own focus-advance logic runs, exactly as a person's would.
                self.page.keyboard.type(code, delay=60)
                # Greenhouse's 8 boxes stopped advancing after the fourth: the
                # rest of the code went nowhere. Each box then gets its own
                # character.
                typed = "".join(str(box.input_value() or "")[:1] for box in boxes[: len(code)])
                if typed != code:
                    for box, char in zip(boxes, code):
                        box.click()
                        box.fill("")
                        box.type(char, delay=40)
            else:
                boxes[0].fill(code)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_clear_verification_step")
            return False
        self.page.wait_for_timeout(900)

        if not self._verification_step_visible():
            return True  # Auto-accepted: do not click the next application's Submit.

        # A late OTP dialog can sit above the final application Submit. Prefer
        # explicit verification actions; generic actions belong only to a
        # dedicated code container, never to the entire application page.
        submit = find_clickable(self.page, (
            r"^\s*(?:verify|confirm|validate)(?:\s+(?:email|code|e-mail))?(?:\s+(?:and|&)\s+(?:submit|continue|apply|send))?\s*$",
            r"^\s*(?:doğrula|dogrula|onayla|best[aä]tigen|bevestigen)\s*$",
            self.VERIFY_SUBMIT_PATTERNS[-1],
        ))
        if submit is None:
            try:
                owner = boxes[0].locator('xpath=ancestor::*[self::form or @role="dialog"][1]')
                if owner.count() and owner.locator('input:visible:not([type="hidden"]):not([type="submit"]):not([type="button"])').count() == len(boxes):
                    # Inside a container holding nothing but the code, the
                    # button that is not "Resend"/"Back" sends it, whatever it
                    # is called (BVI pinForm: input[type=button] "Log in").
                    from .action_words import back_alternation, is_resend_code

                    selector = 'button, input[type="submit"], input[type="button"], [role="button"], a'
                    controls = owner.locator(selector)
                    labels = controls.evaluate_all(r"""nodes => nodes.map(el => {
                      const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                      if(el.disabled||r.width<2||r.height<2||s.visibility==='hidden'||s.display==='none') return null;
                      return String(el.innerText||el.value||el.getAttribute('aria-label')||'').replace(/\s+/g,' ').trim();
                    })""")
                    back = re.compile(r"(?<![\w])(?:" + back_alternation() + r"|cancel|abbrechen|iptal)(?![\w])", re.I)
                    forward = [
                        index for index, label in enumerate(labels)
                        if label and not is_resend_code(label) and not back.search(label)
                    ]
                    if len(forward) == 1:
                        submit = controls.nth(forward[0])
            except Exception as exc:
                obs.swallowed(exc, "verification.submit_scope")
        if submit is None:
            # THE BUTTON BESIDE THE CODE BOX. SuccessFactors puts "Passcode"
            # and a "Continue" button in the account form (with the e-mail and
            # consent text around it): the code was typed and never sent, and
            # the run reported "kod kabul edilmedi" (Lincoln Electric, VW).
            # Only a forward button on the code's own line or just below it.
            try:
                marked = boxes[-1].evaluate(deep_script(r"""box => {
                  const r = box.getBoundingClientRect();
                  const fwd = /^(?:(?:verify|confirm) (?:and|&) (?:submit|continue|apply|send)|continue|next|submit(?: (?:my )?application)?|resubmit(?: application)?|send|verify|confirm|weiter|fortfahren|devam|ileri|g[oö]nder|doorgaan|volgende|continuer|suivant|continuar|siguiente|avanti)$/i;
                  const resend = /resend|again|new (?:code|passcode)|erneut|tekrar/i;
                  const hits = [...__EAA.deepQueryAll('button,input[type=submit],input[type=button],[role=button],a')]
                    .filter(el => {
                      const b = el.getBoundingClientRect();
                      const t = String(el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
                      return b.width > 2 && b.height > 2 && !el.disabled && fwd.test(t) && !resend.test(t)
                        && b.top >= r.top - 30 && b.top <= r.bottom + 140 && Math.abs(b.left - r.left) < 700;
                    });
                  if (hits.length !== 1) return false;
                  hits[0].setAttribute('data-eaa-code-submit', '1');
                  return true;
                }"""))
                if marked:
                    # In the code boxes' own frame (Stripe's Greenhouse embed).
                    try:
                        owner_frame = boxes[-1].element_handle().owner_frame() or self.page.main_frame
                    except Exception:  # noqa: BLE001
                        owner_frame = self.page.main_frame
                    submit = owner_frame.locator('[data-eaa-code-submit="1"]').first
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "verification.submit_near")
        if submit is None and self._registration_form_visible():
            # THE CODE IS ONE MORE BOX OF THE SIGN-UP FORM: Darwinbox draws OTP
            # above the passwords and only "Sign Up" sends it (2026-12-27).
            submit = find_clickable(self.page, self.SUBMIT_CREATE_PATTERNS, prefer_bottom=True)
        if submit is not None:
            safe_click(submit, timeout=5_000)
        for _ in range(15):
            self.page.wait_for_timeout(400)
            if self._agree_to_employer_policy():
                self.page.wait_for_timeout(2_500)
            if not self._verification_step_visible():
                print("      -> e-posta doğrulama adımı geçildi")
                obs.event("account.email_code_accepted")
                self._create_after_code()
                return True
        print("      ! doğrulama kodu kabul edilmedi")
        self._photograph_code_step("refused")
        return False

    #: Second-level suffixes: without these "bbc.co.uk" would reduce to
    #: "co.uk" and any .co.uk link in the inbox would count as this portal's.
    _PUBLIC_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "gouv"}

    def _portal_hosts(self) -> list[str]:
        """This page's own host plus the domain that owns it."""
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        labels = [piece for piece in host.split(".") if piece]
        if len(labels) < 2:
            return [host] if host else []
        take = 3 if len(labels) >= 3 and labels[-2] in self._PUBLIC_SECOND_LEVEL else 2
        registrable = ".".join(labels[-take:])
        # EVERY EMPLOYER IS A SUBDOMAIN HERE. teamtailor.com also holds the
        # vendor's site and every other employer's confirm link: EveryMatrix's
        # wait opened another job's mail two seconds after its own submit.
        if registrable == "teamtailor.com":
            return [host]
        return [host] if registrable == host else [host, registrable]

    #: How far back the activation mail may be when the page is FOUND on a
    #: verification wall (a restart, a resumed pause) rather than put there by
    #: this run's own Create Account click.
    VERIFICATION_LOOKBACK = 1_800.0

    def _mail_wait_stop(self) -> bool:
        """Stop callback for a blocking mailbox wait: P pauses it, resume/skip end it."""
        check = getattr(self, "cancel_check", None)
        if callable(check):
            check()
        # The page left the code step (the operator typed the code): nothing
        # to wait for any more.
        return bool(getattr(self, "_waiting_for_code", False)) and not self._verification_step_visible()

    _UNVERIFIED_RX = re.compile(
        r"verify your account before|account (?:is )?not (?:yet )?verified|request a verification email"
        r"|verifica(?:re)? (?:il tuo |tu |l['\u2019])(?:account|cuenta)|konto (?:noch )?nicht (?:best\u00e4tigt|verifiziert)"
        r"|confirmez votre compte|bevestig (?:je|uw) account",
        re.I,
    )
    _RESEND_RX = re.compile(
        r"resend (?:account )?verification|resend (?:the )?(?:email|link)|send (?:the )?verification (?:email|again)"
        r"|request a verification email|erneut senden|reinvia|rinvia (?:la )?verifica|reenviar|renvoyer|opnieuw verzenden",
        re.I,
    )

    def _verify_unverified_account(self, *, force: bool = False) -> bool:
        """A created but unverified account is finished from the inbox.

        Workday (Relativity, Accenture, Leonardo, Logicalis, F5) answered the
        stored sign-in with "Verify your account before you sign in or request
        a verification email": the account existed, the link was never
        opened, and every later job on the tenant stopped on
        account_wall_loop -- 18 jobs on 2026-10-16. The inbox is read for the
        tenant's link; when none is waiting, the page's own "Resend Account
        Verification" asks for a new one and the inbox is read again.
        """
        try:
            text = str(self.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 6000)") or "")
        except Exception:  # noqa: BLE001
            return False
        # A second creation on the same tenant is itself the sign: Leonardo
        # (Italian Workday) showed no message by the time the page was read.
        if not force and not self._UNVERIFIED_RX.search(text):
            return False
        print("      -> hesap doğrulanmamış; doğrulama bağlantısı gelen kutusunda aranıyor")
        obs.event("account.unverified", host=str(urlsplit(str(self.page.url or "")).hostname or ""))
        try:
            if self.resolve_email_verification(timeout_seconds=30.0):
                return True
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_verify_unverified_account.inbox")
        try:
            resend = self.page.locator("a, button, [role=button]").filter(has_text=self._RESEND_RX).first
            if not resend.count():
                return False
            resend.click(timeout=4000)
            self.page.wait_for_timeout(2500)
            print("      -> doğrulama e-postası yeniden istendi")
            # Workday asks for the address again in a small dialog.
            try:
                box = self.page.locator('input[type="email"]:visible, input[data-automation-id*="email" i]:visible').first
                if box.count() and not str(box.input_value(timeout=500) or "").strip():
                    box.fill(str(self.profile.personal.get("email") or ""), timeout=2000)
                send = self.page.locator("button:visible").filter(
                    has_text=re.compile(r"^\s*(submit|send|resend|ok|continue|senden|invia|enviar|envoyer)\s*$", re.I)
                ).first
                if send.count():
                    send.click(timeout=3000)
                    self.page.wait_for_timeout(2000)
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "_verify_unverified_account.resend_dialog")
            return bool(self.resolve_email_verification(timeout_seconds=150.0))
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_verify_unverified_account.resend")
            return False

    def resolve_email_verification(self, *, timeout_seconds: float = 90.0) -> bool:
        """Answer a "check your e-mail" page from the applicant's own mailbox.

        The security check calls this before it stops the run for a human: an
        e-mail verification is not a CAPTCHA, the link is readable, and every
        page this engine reaches on this portal is behind it.
        """
        url = str(self.page.url or "")
        # TALEO MAILS AN ACCESS CODE, NOT A LINK (NATO 2026-11-10): "User
        # Name / Access Code -- access the login page and follow the
        # instructions". The code is the account's first password.
        if "taleo.net" in url.casefold() and self._taleo_access_code_login():
            return True
        # WHERE SHOULD THE CODE GO? ADP Workforce Now: "Where would you like to
        # receive a verification code? +90-537... / <e-mail> / Send". Nothing
        # was chosen, nothing was sent, and the mailbox was read for 90 s in
        # vain (DCM, Userful, Beanfield). The e-mail row is picked and sent.
        self._choose_code_delivery_email()
        # A CODE NOT YET ASKED FOR. Roche (Phenom) opens with "verify your
        # email address": an e-mail box and "Get OTP". The mailbox was read
        # for a link nobody had sent; the box is filled and the code asked
        # for first, then the code step below answers it.
        if not self._verification_step_visible() and self._request_code_step():
            # The code box can take seconds to appear and the code lives one
            # minute: 90 s spent on a link first let it expire (Darwinbox).
            for _ in range(20):
                self.page.wait_for_timeout(500)
                if self._verification_step_visible():
                    break
        is_code = self._verification_step_visible()
        since = self._verification_since()
        if is_code:
            attempt_key = "code:" + url
            if attempt_key in self._verification_attempts:
                return False
            self._verification_attempts.add(attempt_key)
            self._code_step_at = time.time()
            print(f"      -> e-posta doğrulama kodu gelen kutusunda aranıyor (≤{int(timeout_seconds)}s)")
            self._waiting_for_code = True
            try:
                code = fetch_verification_code(
                    self._code_senders(), since=self._code_since(since), timeout_seconds=timeout_seconds,
                    stop=self._mail_wait_stop, length=self._expected_code_length(),
                )
                if not code and self._verification_step_visible() and self._resend_code_once():
                    code = fetch_verification_code(
                        self._code_senders(), since=time.time() - 30, timeout_seconds=timeout_seconds,
                        stop=self._mail_wait_stop, length=self._expected_code_length(),
                    )
            finally:
                self._waiting_for_code = False
            if code:
                self._code_found_at = time.time()
            resolved = bool(code) and self._clear_verification_step(since, code=code)
            if resolved:
                self._last_code_accepted_at = time.time()
                self._verification_attempts.discard(attempt_key)
            return resolved
        # A CODE PORTAL DOES NOT ALSO MAIL A LINK. The code was found (and maybe
        # typed by the operator during a pause); waiting 90 s for a link that
        # never comes held the run on "doğrulama linki aranıyor".
        # ...nor when the code step itself was here a moment ago: Oracle dropped
        # Akamai back to its e-mail page after 1 s, and 90 s went on a link.
        if time.time() - max(float(getattr(self, "_code_found_at", 0.0) or 0.0),
                             float(getattr(self, "_code_step_at", 0.0) or 0.0)) < 600:
            return False
        return self._open_mailed_verification_link(since, timeout_seconds=timeout_seconds)

    def _taleo_access_code_login(self) -> bool:
        """Sign in with Taleo's mailed access code, then set the stored password."""
        url = str(self.page.url or "")
        text = self._text()
        if not ("access code" in text or "registration confirmation" in text
                or re.search(r"(?i)validate your e-?mail", text) or self._login_form_visible()):
            return False
        key = "taleo_code:" + (urlsplit(url).hostname or "")
        if key in self._verification_attempts:
            return False
        self._verification_attempts.add(key)
        from .email_code import fetch_access_code

        print("      -> Taleo erişim kodu gelen kutusunda aranıyor")
        user, code = fetch_access_code(
            since=self._verification_since() - 120, timeout_seconds=45.0, stop=self._mail_wait_stop,
        )
        if not code:
            return False
        password = str(self.profile.personal.get("ats_password") or "").strip()
        login_url = re.sub(r"(?i)/register\.jsf", "/login.jsf", url.split("#")[0], count=1)
        try:
            if login_url != url:
                self.page.goto(login_url, wait_until="domcontentloaded", timeout=45_000)
                self.page.wait_for_timeout(2_000)
            if user:
                self._fill_first((
                    'input[id*="username" i]:not([type="password"])', 'input[name*="username" i]:not([type="password"])',
                    'input[id*="userName" i]', 'input[type="text"]',
                ), user)
            self._fill_first((self.ACCOUNT_PASSWORD_INPUT,), code)
            login = find_clickable(self.page, self.LOGIN_PATTERNS)
            if login is not None:
                safe_click(login, timeout=5_000)
            else:
                self.page.locator(self.ACCOUNT_PASSWORD_INPUT).first.press("Enter", timeout=3_000)
            self.page.wait_for_timeout(4_000)
            # The first sign-in asks for a new password: old/access-code box
            # takes the code, the new pair takes the stored password.
            boxes = self.page.locator(self.ACCOUNT_PASSWORD_INPUT)
            visible = [boxes.nth(i) for i in range(boxes.count()) if boxes.nth(i).is_visible()]
            if len(visible) >= 2 and password:
                for box in visible:
                    hint = normalize_text(" ".join(filter(None, [
                        str(box.get_attribute("id") or ""), str(box.get_attribute("name") or ""),
                        str(box.get_attribute("aria-label") or ""),
                    ])))
                    self._write_secret(
                        box, code if re.search(r"old|current|access|temporar", hint) else password, timeout=3_000)
                save = find_clickable(self.page, (
                    r"^\s*(?:save|submit|ok|continue|change password|confirm)\s*$",
                ), prefer_bottom=True)
                if save is not None:
                    safe_click(save, timeout=5_000)
                    self.page.wait_for_timeout(3_500)
                print("      -> Taleo: erişim koduyla girildi, parola kayıtlı parolaya ayarlandı")
            else:
                print("      -> Taleo: erişim koduyla giriş denendi")
            obs.event("account.taleo_access_code", host=(urlsplit(url).hostname or ""))
            return True
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_taleo_access_code_login")
            return False

    _SEND_CODE_RX = (
        # PwC: "Get verification code" (2026-11-17).
        r"get\s+(?:an?\s+|the\s+|my\s+)?(?:(?:verification|confirmation|access|security|login)\s+)?(?:otp|code|one[- ]time\s+(?:password|code))",
        r"(?:verifizierungs|best[äa]tigungs|sicherheits)?code\s+(?:erhalten|zusenden)",
        r"send\s+(?:me\s+)?(?:an?\s+|the\s+)?(?:otp|code|verification\s+code|one[- ]time)",
        r"request\s+(?:an?\s+)?(?:otp|code)",
        r"(?:code|otp)\s+(?:senden|anfordern|g[öo]nder)",
    )

    def _choose_code_delivery_email(self) -> bool:
        """A "send the code to: phone / e-mail" chooser: pick e-mail, press Send."""
        try:
            text = self._text()
        except Exception:  # noqa: BLE001
            return False
        if not re.search(
            r"where (?:would|do) you (?:like|want) to (?:receive|get) (?:a|the|your) (?:verification |security )?code"
            r"|how (?:would|do) you (?:like|want) to (?:receive|get) (?:a|the|your) (?:verification |security )?code"
            r"|choose (?:where|how) to (?:receive|send)|send (?:the )?code to",
            text,
        ):
            return False
        email = str(self.profile.personal.get("email") or "").strip().casefold()
        if not email:
            return False
        try:
            picked = bool(self.page.evaluate(
                deep_script(r"""
                (email) => {
                  const nodes = [...__EAA.deepQueryAll('label,[role=radio],[role=option],button,li,div,span')]
                    .filter(el => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; });
                  const own = nodes.filter(el => (el.innerText || '').trim().toLowerCase() === email
                    || ((el.innerText || '').toLowerCase().includes(email) && (el.innerText || '').length < email.length + 40));
                  const target = own.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
                  if (!target) return false;
                  const radio = target.querySelector?.('input[type=radio]') || target.closest?.('label')?.querySelector?.('input[type=radio]');
                  (radio || target).click();
                  return true;
                }
                """),
                email,
            ))
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "verification.delivery_choice")
            return False
        if not picked:
            return False
        self.page.wait_for_timeout(400)
        send = find_clickable(self.page, (r"^\s*send(?:\s+(?:code|otp))?\s*$", r"^\s*continue\s*$", r"^\s*next\s*$",
                                          r"^\s*senden\s*$", r"^\s*envoyer\s*$", r"^\s*enviar\s*$"))
        if send is None:
            return False
        self._code_requested_at = time.time()
        try:
            safe_click(send, timeout=5_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "verification.delivery_send")
            return False
        print("      -> doğrulama kodu e-postaya gönderilmesi seçildi (telefon değil)")
        obs.event("account.code_delivery_email", portal=(urlsplit(str(self.page.url or "")).hostname or ""))
        self.page.wait_for_timeout(1_500)
        return True

    def _verify_link_in_email_box(self):
        """The bare "Verify" drawn inside the e-mail box, when the page wants it.

        Darwinbox signs up only after it: "Please verify your email ID." stood
        under the filled box, nobody pressed Verify, and the mailbox was read
        for five minutes for a code never sent (Sonata, 2026-12-27)."""
        try:
            # Composed tree: Darwinbox draws the box in a shadow root, the link beside it.
            found = self.page.evaluate(deep_script(
                r"""() => {
                  const all = q => [...__EAA.deepQueryAll(q)];
                  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; };
                  const up = e => e.parentElement || (e.getRootNode() || {}).host || null;
                  const under = (e, top) => { for (let c = e; c; c = up(c)) if (c === top) return true; return false; };
                  all('[data-eaa-verify-email]').forEach(e => e.removeAttribute('data-eaa-verify-email'));
                  const boxes = all('input').filter(vis);
                  const links = all('button,a,span,div,[role=button]')
                    .filter(e => vis(e) && !e.children.length && /^verify(?: e-?mail)?$/i.test((e.innerText || '').trim()));
                  for (const link of links) {
                    for (let cur = up(link), d = 0; cur && d < 5; d++, cur = up(cur)) {
                      const inside = boxes.filter(b => under(b, cur));
                      if (!inside.length) continue;
                      if (inside.length === 1 && /^\S+@\S+\.\S+$/.test(inside[0].value || '')) {
                        link.setAttribute('data-eaa-verify-email', '1'); return true;
                      }
                      break;
                    }
                  }
                  return false;
                }"""
            ))
            return self.page.locator('[data-eaa-verify-email="1"]').first if found else None
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "verification.verify_link")
            return None

    def _request_code_step(self) -> bool:
        """Fill the applicant's e-mail and press "Get OTP", once per page."""
        url = str(self.page.url or "")
        key = "request:" + url.split("#")[0]
        if key in self._verification_attempts:
            return False
        email = str(self.profile.personal.get("email") or "").strip()
        if not email:
            return False
        try:
            button = find_clickable(self.page, self._SEND_CODE_RX)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "verification.send_code_scan")
            button = None
        beside_address = None
        if button is None:
            # The link sits beside the filled address: no box to look for.
            button = beside_address = self._verify_link_in_email_box()
        if button is None:
            return False
        box = None
        for selector in ('input[type="email"]', 'input[autocomplete="email"]', 'input[name*="mail" i]', 'input[id*="mail" i]'):
            try:
                candidate = self.page.locator(selector).first
                if candidate.count() and candidate.is_visible(timeout=300):
                    box = candidate
                    break
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "verification.email_box")
        if box is None and beside_address is None:
            # THE ADDRESS WAS GIVEN ON THE PAGE BEFORE. iSolved's "Almost
            # There!" holds only "Send verification code"; nobody pressed it and
            # the mailbox was read for 4 minutes (2026-12-26). A page with a
            # phone box would send the code to the phone instead.
            try:
                named = str(button.inner_text(timeout=800) or "").strip()
                phone = self.page.locator('input[type="tel"]:visible').count()
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "verification.send_code_only")
                return False
            if phone or not re.fullmatch(r"(?i)(?:send|get|request)\s+(?:me\s+)?(?:an?\s+|the\s+|my\s+)?(?:verification\s+|access\s+)?(?:code|otp)", named):
                return False
        self._verification_attempts.add(key)
        try:
            if box is not None and normalize_text(box.input_value(timeout=800)) != normalize_text(email):
                box.fill(email, timeout=2_000)
            self._code_requested_at = time.time()
            safe_click(button, timeout=5_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "verification.send_code_click")
            return False
        print("      -> doğrulama kodu e-postaya istendi")
        obs.event("account.email_code_requested", portal=(urlsplit(url).hostname or ""))
        return True

    def _resend_code_once(self) -> bool:
        """Ask the portal for another code -- once per portal, and only after
        the mailbox stayed empty for a full wait. A resend kills the code
        already on its way (BVI mailed two in nine seconds)."""
        portal = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        if not portal or portal in self._codes_resent:
            return False
        from .action_words import RESEND_CODE_WORDS

        try:
            control = find_clickable(self.page, tuple(
                re.escape(word).replace(r"\ ", r"\s+") for word in RESEND_CODE_WORDS
            ))
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "verification.resend_scan")
            control = None
        if control is None:
            return False
        self._codes_resent.add(portal)
        try:
            safe_click(control, timeout=5_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "verification.resend_click")
            return False
        print("      -> kod gelmedi; 'kodu yeniden gönder' bir kez basıldı")
        obs.event("account.email_code_resent", portal=portal)
        self.page.wait_for_timeout(1_200)
        return True

    def _verification_since(self) -> float:
        return self._account_created_at or (time.time() - self.VERIFICATION_LOOKBACK)

    def _code_since(self, since: float) -> float:
        return max(since, time.time() - 600, getattr(self, "_last_code_accepted_at", 0))

    def start_verification_watch(self) -> "MailboxWatch | None":
        """Keep reading the mailbox while a human hold is open on this page.

        The blocking attempt waits ~90 s; a portal's mail can take longer, and
        the hold that follows waits an hour for a person to click the very
        link this engine can read. The mailbox is read on a worker thread
        (network only); the page is touched only by ``MailboxWatch.poll`` on
        the caller's thread, which is the only thread Playwright allows.
        """
        since = self._verification_since()
        if self._verification_step_visible():
            senders = self._code_senders()
            length = self._expected_code_length()

            def fetch_code(stop: Callable[[], bool]) -> str:
                return fetch_verification_code(
                    senders, since=self._code_since(since), timeout_seconds=3_600, stop=stop,
                    length=length,
                )

            return MailboxWatch(fetch_code, lambda code: self._clear_verification_step(since, code=code))
        hosts = self._portal_hosts()
        if not hosts:
            return None

        def fetch_link(stop: Callable[[], bool]) -> str:
            return fetch_verification_link(hosts, since=since, timeout_seconds=3_600, stop=stop)

        return MailboxWatch(fetch_link, lambda link: self._follow_verification_link(link, hosts))

    def _open_mailed_verification_link(
        self, since: float, *, timeout_seconds: float = 180.0
    ) -> bool:
        """Open the activation link the portal mailed, in THIS tab.

        Workday answers Create Account with a page that says only "check your
        e-mail", and mails an /activate/<token> link whose ?redirect= is the
        application that was already open. Opening that link both activates the
        account and lands back on the form, so it is navigated here rather than
        handed to a human -- stopping at this page throws away a completed
        registration one click short of the application.

        Only a link pointing back at this very portal is followed
        (`fetch_verification_link`), so no other mail in the inbox can steer
        the browser somewhere else.
        """
        hosts = self._portal_hosts()
        if not hosts:
            return False
        # One blocking wait per portal: account creation, the security check
        # and the outer hold all reach this wall, and a failed link moves the
        # URL (Mercor: /login -> /verify-email -> /jobs/.../redirect), so a
        # per-URL key let each of them wait and open another mail.
        attempt_key = "link:" + hosts[0]
        if attempt_key in self._verification_attempts:
            return False
        self._verification_attempts.add(attempt_key)
        print(f"      -> e-posta doğrulama linki gelen kutusunda aranıyor (≤{int(timeout_seconds)}s)")
        link = fetch_verification_link(
            hosts, since=since, timeout_seconds=timeout_seconds, fresh_after=time.time(),
            stop=self._mail_wait_stop,
        )
        if not link:
            return False
        return self._follow_verification_link(link, hosts)

    def _settled_on_portal(self, hosts: list[str], *, timeout_seconds: float = 60.0) -> bool:
        """Wait until the tab is back on ``hosts``, still, and not a spinner."""
        deadline = time.monotonic() + timeout_seconds
        last_url, moved_at = "", time.monotonic()
        while time.monotonic() < deadline:
            current = str(self.page.url or "")
            if current != last_url:
                last_url, moved_at = current, time.monotonic()
            host = (urlsplit(current).hostname or "").casefold()
            if any(host == h or host.endswith("." + h) for h in hosts) and time.monotonic() - moved_at >= 3.0:
                try:
                    census = control_census(self.page)
                    actionable = any(
                        census.get(key) for key in (
                            "field_count", "transition_actions", "application_markers",
                            "sso_actions", "file_count",
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    obs.swallowed(exc, "_settled_on_portal.census")
                    actionable = False
                if actionable or len(self._text()) >= 200:
                    return True
            self.page.wait_for_timeout(500)
        return False

    def _follow_verification_link(self, link: str, hosts: list[str]) -> bool:
        """Open ``link`` in THIS tab and wait until the portal has taken it.

        A passwordless link leaves the portal first and comes back through
        spinners (Mercor: firebaseapp.com/__/auth/action ->
        work.mercor.com/verify-email -> /jobs/<id>/redirect -> the job). A
        spinner has no verification text either, so it is not success, and
        navigating away from it kills the sign-in it is still finishing
        (measured: the Firebase user was never stored). The page is judged
        only once it is back on the portal, its URL has stopped moving, and
        it shows something a person could act on. The same browser must
        open it: Firebase keeps the pending e-mail in this tab's storage.
        """
        remember_opened(link)
        print("      -> hesap doğrulama linki aynı sekmede açılıyor")
        obs.event("account.verification_link_opening", host=hosts[0])
        try:
            self.page.goto(link, wait_until="domcontentloaded", timeout=45_000)
        except Exception as exc:  # noqa: BLE001 - a slow redirect is not a failure
            obs.swallowed(exc, "_follow_verification_link")

        if not self._settled_on_portal(hosts):
            host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
            print(f"      ! doğrulama linki açıldı ama sayfa yerleşmedi ({host}; süresi dolmuş/kullanılmış olabilir)")
            obs.event("account.verification_link_unresolved", level="WARNING", reason="not_settled", host=host[:120])
            return False

        # The link lands where the portal's own ?redirect= says: back on the
        # application, or on its sign-in page with the account now active.
        # Both are progress; a page still asking for the mail is not.
        since = self._verification_since()
        tried_login = False
        for _ in range(12):
            if self._verification_step_visible():
                self._clear_verification_step(since)
            elif self._login_form_visible() and not tried_login:
                # Once only: a second wrong password writes a failed attempt
                # against a real account.
                tried_login = True
                self._login_with_stored(self._credentials())
            elif not any(marker in self._text() for marker in self.EMAIL_VERIFY_MARKERS):
                break
            self.page.wait_for_timeout(500)

        # An expired or spent link stays on the provider ("the link has already
        # been used") with no verification words at all -- that is not success.
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        if not any(host == h or host.endswith("." + h) for h in hosts):
            print("      ! doğrulama linki portala geri dönmedi (süresi dolmuş/kullanılmış olabilir)")
            obs.event("account.verification_link_unresolved", level="WARNING", reason="off_portal", host=host[:120])
            return False
        still_waiting = any(marker in self._text() for marker in self.EMAIL_VERIFY_MARKERS)
        try:
            # The outer hold asks this classifier; success must mean the same.
            still_waiting = still_waiting or has_security_challenge(self.page) == "email_verification"
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_follow_verification_link.probe")
        if still_waiting:
            print("      ! doğrulama linki açıldı ama sayfa hâlâ e-posta bekliyor")
            obs.event("account.verification_link_unresolved", level="WARNING", reason="still_waiting")
            return False
        self.vault.mark_status(self.page.url, "created")
        self.registry.record(self.page.url, str(self._credentials().get("email") or ""), "created")
        # A VERIFIED ACCOUNT EARNS ONE MORE SIGN-IN. The pre-verification
        # attempt used the host's one try, so the sign-in after the link was
        # skipped and HBF/SVHA/Raytheon (Workday) stopped as "login does not
        # hold" with a freshly verified account.
        tried = getattr(self, "_login_attempted_hosts", None)
        if isinstance(tried, set):
            tried.discard(host)
        print("      -> hesap doğrulandı; başvuruya link üzerinden devam ediliyor")
        obs.event("account.verified_by_link", url=str(self.page.url)[:200])
        # THE CONFIRMED E-MAIL STILL HAS TO SEND THE APPLICATION. Teamtailor's
        # confirm_email page: "Confirm your application for <role> -- If you
        # are not automatically redirected, please click the button below"
        # [Complete application]. Nothing redirected; five applications
        # (WLG x3, Froda, NestAI) ended UNCONFIRMED and were never completed.
        try:
            self.page.wait_for_timeout(2500)
            # The page speaks the site's language: Orbital's (es) reads
            # "Completa la solicitud".
            finish_rx = re.compile(
                r"^\s*(?:(?:complete|confirm|finish|finalize|finalise)\s+(?:your\s+|my\s+)?application"
                r"|complet[ae]r?\s+(?:la\s+|tu\s+|su\s+)?(?:solicitud|candidatura)"
                r"|(?:bewerbung\s+)?(?:abschlie(?:ß|ss)en|best(?:ä|ae)tigen)(?:\s+bewerbung)?"
                r"|(?:compl[ée]ter|confirmer|finaliser)\s+(?:la\s+|ma\s+|votre\s+)?candidature"
                r"|sollicitatie\s+(?:voltooien|afronden|bevestigen)"
                r"|ba[sş]vuruyu\s+tamamla)\s*$", re.I)
            # Teamtailor's own link, whatever the page's language (Lithuanian,
            # Finnish and Portuguese captions were never pressed).
            done = self.page.locator('a[href*="/applications/verify_email/"]')
            if not done.count():
                done = self.page.get_by_role("button", name=finish_rx)
            if not done.count():
                done = self.page.get_by_role("link", name=finish_rx)
            if done.count() and done.first.is_visible():
                done.first.click(timeout=5_000)
                self.page.wait_for_load_state("domcontentloaded", timeout=20_000)
                self.page.wait_for_timeout(1500)
                print("      -> doğrulama sayfasının 'Complete application' düğmesine basıldı")
                obs.event("account.verification_completed_application", url=str(self.page.url)[:200])
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_follow_verification_link.complete_application")
        return True

    def _advance_email_step(self, email: str) -> bool:
        """Fill the e-mail box and press the wall's own Continue, once.

        Both halves of the flow need this: logging in starts here, and on a
        portal whose sign-up is also e-mail-first, so does registering.
        """
        email = str(email or "").strip()
        if not email:
            return False
        if not self._fill_first(self.EMAIL_INPUTS, email):
            if not self._reveal_email_step():
                return False
            if not self._fill_first(self.EMAIL_INPUTS, email):
                return False
        # The step behind the button can BE the password form (Workday shows
        # e-mail + password + Sign In at once). There is nothing to press
        # here then: the caller answers the form that is now on screen.
        if self._login_form_visible() or self._registration_form_visible():
            return True
        proceed = find_clickable(self.page, self.EMAIL_CONTINUE_PATTERNS)
        if proceed is None:
            return False
        # AN E-MAIL STEP GUARDED BY A CAPTCHA WAITS FOR THE PERSON (user,
        # 2026-11-28). iCIMS' "Enter Your Information" carries an invisible
        # hCaptcha: the engine's Next started the challenge, the button spun
        # forever and the step looped. The e-mail is typed, nothing is pressed;
        # the tab is left open (CAPTCHA_PENDING) for the person to continue.
        from .ats.flow.submit import _captcha_widget_on_page

        if _captcha_widget_on_page(self.page):
            obs.event("account.email_step_captcha_left", url=str(self.page.url)[:200])
            print("      -> hesap kapısı: e-posta adımı CAPTCHA korumalı; basılmıyor, sende")
            raise ManualCheckpoint(
                "E-posta adımı CAPTCHA korumalı; e-posta yazıldı, devam düğmesi sende.",
                code="captcha", recoverable=False,
            )
        print("      -> hesap kapısı: e-posta adımı ilerletiliyor")
        pressed_at = time.time()
        safe_click(proceed, timeout=5_000)
        self.page.wait_for_timeout(1_200)
        for _ in range(10):
            if (
                self._login_form_visible()
                or self._registration_form_visible()
                or self._verification_step_visible()
            ):
                break
            self.page.wait_for_timeout(300)
        # A mailed code is part of this step, not a different kind of gate.
        if self._verification_step_visible():
            self._clear_verification_step(pressed_at)
        elif not (self._login_form_visible() or self._registration_form_visible()):
            # "Use password / one-time code" chooser behind the e-mail (BCG).
            if self._choose_password_path():
                for _ in range(8):
                    if self._login_form_visible() or self._registration_form_visible():
                        break
                    self.page.wait_for_timeout(300)
        return True

    def _reveal_email_step(self) -> bool:
        """Press the wall's own "... with e-mail" and wait for the box."""
        button = find_clickable(self.page, self.EMAIL_REVEAL_PATTERNS)
        if button is None:
            return False
        print("      -> hesap kapısı: e-posta ile devam düğmesi açılıyor")
        obs.event("account.email_step_revealed", url=str(self.page.url)[:200])
        safe_click(button, timeout=5_000)
        for _ in range(12):
            self.page.wait_for_timeout(250)
            for selector in self.EMAIL_INPUTS:
                try:
                    loc = self.page.locator(selector).first
                    if loc.count() and loc.is_visible() and self._is_real_box(loc):
                        return True
                except Exception:
                    continue
        return False

    def _open_registration_form(
        self, credentials: dict[str, str], click_and_wait: Callable | None = None
    ) -> bool:
        """Press Sign up / Register and reach the form behind it.

        The link is only the first half on portals whose registration is also
        e-mail-first: the fields appear one step later, so the same e-mail walk
        is taken once more before this reports failure.
        """
        # A CONTROL THAT ONLY REGISTERS BEATS ONE THAT ALSO LOGS IN. ISG's
        # header link "Login/Register" reloads the login page it sits on; the
        # "Registration" tab is the way in. The combined link stays a fallback.
        create_button = find_clickable(
            self.page, self.CREATE_PATTERNS,
            exclude=(r"log ?in", r"sign ?in", r"anmelden", r"connexion", r"iniciar", r"accedi", r"giri[sş]"),
        ) or find_clickable(self.page, self.CREATE_PATTERNS) or find_clickable(
            # A "Sign Up" that is only a styled div: Darwinbox draws
            # <div class="sign-up" data-testid="auth-login-signup-link-btn">,
            # no role, no href, so the button scan never saw it.
            self.page, self.CREATE_PATTERNS,
            exclude=(r"log ?in", r"sign ?in"),
            selector=(
                '[class*="sign-up" i],[class*="signup" i],[class*="register" i],'
                '[data-testid*="signup" i],[data-testid*="sign-up" i],[data-testid*="register" i],[onclick]'
            ),
        ) or self._create_by_context()
        if create_button is not None:
            try:
                said = (create_button.inner_text(timeout=1_000) or "").strip()
            except Exception:  # noqa: BLE001
                said = ""
            print(f"      -> hesap oluşturma bağlantısı: {said[:60] or '?'}")
            if click_and_wait is not None:
                click_and_wait(create_button, "create account")
            else:
                safe_click(create_button, timeout=5_000)
            if self._wait_for_registration_form(4.0):
                return True
            # A CONSENT PAGE STANDS IN FRONT OF THE FORM. BCG (Phenom) shows
            # "Please review before continuing" with one marketing box and
            # Submit before its e-mail sign-up; the run reported no
            # registration form twice (2026-11-14).
            if self._pass_consent_interstitial() and (
                self._wait_for_registration_form(5.0)
                or (self._advance_email_step(str(credentials.get("email") or "")) and self._wait_for_registration_form(5.0))
            ):
                return True
            # A LINK'S ADDRESS IS ITS DESTINATION. SuccessFactors (E.S. Fox,
            # Deloitte) swallows every click after a failed sign-in: the
            # "Create an account" anchor was pressed, no navigation, no
            # dialog, for 9 s -- twice -- and the job stopped with
            # account_create_action_not_found. Opening its href is the same
            # way in.
            if self._follow_link_target(create_button) and self._wait_for_registration_form(8.0):
                return True
            if self._advance_email_step(str(credentials.get("email") or "")):
                if self._wait_for_registration_form(5.0):
                    return True
            # "Create Password / OR Use a one-time code" (BCG, Phenom): the
            # password form is one press behind the e-mail step.
            if self._choose_password_path() and self._wait_for_registration_form(5.0):
                return True
            if self._registration_form_visible():
                return True
        # THE LINK THAT SAYS WHERE IT GOES. Vetropack (SuccessFactors) showed
        # "Create an account" twice after a failed sign-in and the run still
        # reported no registration form; the href naming the registration
        # namespace is the same way in, read from the address instead.
        try:
            by_href = self.page.locator(
                'a[href*="login_ns=register" i], a[href*="register" i], a[href*="signup" i], '
                'a[href*="sign-up" i], a[href*="create-account" i], a[href*="createaccount" i]'
            )
            for index in range(min(by_href.count(), 6)):
                link = by_href.nth(index)
                if not link.is_visible():
                    continue
                print("      -> hesap oluşturma: kayıt adresine giden bağlantı açılıyor")
                if not self._follow_link_target(link):
                    if click_and_wait is not None:
                        click_and_wait(link, "create account (href)")
                    else:
                        safe_click(link, timeout=5_000)
                if self._wait_for_registration_form(6.0):
                    return True
                break
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "account._open_registration_form.href")
        return self._registration_form_visible()

    def _choose_password_path(self) -> bool:
        """Press "Create Password" where a sign-up offers it beside a one-time code."""
        try:
            if self.page.locator('input[type="password"]').filter(visible=True).count():
                return False
            choice = self.page.get_by_role("button", name=re.compile(r"^\s*(?:create|set|use a|choose a|use|enter|use your|enter your|sign in with|log ?in with|continue with)\s+(?:a\s+)?password\s*$", re.I)).first
            if not choice.count():
                choice = self.page.get_by_text(re.compile(r"^\s*(?:create|set|use a|choose a|use|enter|use your|enter your|sign in with|log ?in with|continue with)\s+(?:a\s+)?password\s*$", re.I)).first
            if not choice.count() or not choice.is_visible():
                return False
            print("      -> hesap: parola yolu seçiliyor (Create Password)")
            safe_click(choice, timeout=5_000)
            self.page.wait_for_timeout(1_500)
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "account._choose_password_path")
            return False

    def _pass_consent_interstitial(self) -> bool:
        """Press the only button of a page that holds nothing but consent boxes.

        Optional marketing stays unticked (user rule); a box the page marks
        required is ticked by the consent pass that runs on every form.
        """
        try:
            state = self.page.evaluate(r"""() => {
              const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
                return r.width > 1 && r.height > 1 && s.display !== 'none' && s.visibility !== 'hidden'; };
              const typing = [...document.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]),textarea,select')].filter(vis);
              const boxes = [...document.querySelectorAll('input[type=checkbox]')].filter(e => vis(e) || vis(e.parentElement || e));
              const buttons = [...document.querySelectorAll('button,input[type=submit],[role=button]')].filter(vis)
                .filter(b => /^(submit|continue|next|proceed|confirm|weiter|continuer|continuar)$/i.test(String(b.innerText || b.value || '').trim()));
              const text = String(document.body && document.body.innerText || '');
              const says = /please review before continuing|review (?:and|&) (?:accept|confirm)|before you continue/i.test(text);
              if (typing.length || buttons.length !== 1 || !(boxes.length || says)) return '';
              buttons[0].setAttribute('data-eaa-consent-gate', '1');
              return String(buttons[0].innerText || buttons[0].value || '').trim();
            }""")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "account._pass_consent_interstitial")
            return False
        if not state:
            return False
        print(f"      -> hesap: onay ara sayfası geçiliyor ({state[:30]})")
        try:
            safe_click(self.page.locator('[data-eaa-consent-gate="1"]').first, timeout=5_000)
            self.page.wait_for_timeout(2_500)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "account._pass_consent_interstitial.click")
            return False
        return True

    #: The sentence AROUND a control that says it registers: "Don't have an
    #: account? [Create one now.]" (Dayforce), "New here? [Start]", "Not
    #: registered yet? [Click here]". The control's own words are free.
    _CREATE_CONTEXT_JS = r"""
    () => {
      const E = window.__EAA;
      for (const el of E.deepQueryAll('[data-eaa-create-ctx]')) el.removeAttribute('data-eaa-create-ctx');
      const S = E.surface();
      const clean = v => String(v || '').replace(/[\u2018\u2019\u02bc]/g, "'").replace(/\s+/g, ' ').trim();
      const asks = /(?:don'?t|do not|doesn'?t)\s+have\s+an?\s+(?:account|profile|login)|no\s+account|not\s+(?:yet\s+)?(?:a\s+)?(?:registered|member|user)|new\s+(?:here|user|candidate|applicant|to\s+\w+)|first\s+time\s+(?:here|applying|user)|noch\s+kein|pas\s+(?:encore\s+)?de\s+compte|no\s+tienes\s+(?:una\s+)?cuenta|hesab[iı]n[iı]z\s+yok/i;
      const login = /^(?:sign ?in|log ?in|login|anmelden|einloggen|se connecter|inloggen)\b/i;
      for (const el of E.deepQueryAll('a,button,[role="button"],[role="link"]')) {
        if (!E.live(el, 0, 0, S)) continue;
        const own = clean(E.actionText(el));
        if (!own || own.length > 40 || login.test(own)) continue;
        // NATEK: "Need help? Reach out to support@natek.eu" beside
        // "Not registered yet?" -- a mail link registers nothing.
        if (/^(?:mailto|tel):/i.test(el.getAttribute('href') || '')) continue;
        let box = el.parentElement;
        for (let d = 0; box && d < 3; d++, box = box.parentElement) {
          const text = clean(box.innerText);
          if (text.length > 220) break;
          if (asks.test(text.replace(own, ' '))) {
            el.setAttribute('data-eaa-create-ctx', '1');
            return own;
          }
        }
      }
      return '';
    }
    """

    def _create_by_context(self):
        """The control a "no account yet?" sentence points at, or None."""
        try:
            said = str(self.page.evaluate(deep_script(self._CREATE_CONTEXT_JS)) or "")
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "account._create_by_context")
            return None
        if not said:
            return None
        obs.event("account.create_by_context", label=said[:60])
        return self.page.locator('[data-eaa-create-ctx="1"]').first

    def _follow_link_target(self, locator) -> bool:
        """Open the page an anchor names, without clicking it. False if none."""
        try:
            href = str(locator.evaluate(
                "el => { const a = el.closest('a[href]'); return a ? a.href : ''; }"
            ) or "")
        except Exception:  # noqa: BLE001 - detached: nothing to follow
            return False
        if not href.casefold().startswith(("http://", "https://")):
            return False
        current = str(self.page.url or "").split("#", 1)[0]
        if href.split("#", 1)[0] == current:
            return False
        try:
            self.page.goto(href, wait_until="domcontentloaded", timeout=30_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "account._follow_link_target")
            return False
        obs.event("account.link_followed", url=href[:200])
        return True

    #: Providers whose session in this browser is the applicant's own; the
    #: first one the wall offers is used. No password is ever typed there.
    SSO_PROVIDERS = (
        ("linkedin", r"linkedin\.com"),
        ("google", r"accounts\.google\.com"),
    )

    def _tick_terms_for(self, button: Any) -> bool:
        """Tick the terms box that keeps this sign-in button greyed out.

        Pitch N Hire draws "Continue with Google" disabled until "I accept all
        the terms and conditions" is ticked; nothing ticked it and the sign-up
        page was read four times (2026-12-26). Offers and newsletters stay off.
        """
        boxes = self.page.locator('input[type="checkbox"], [role="checkbox"]')
        for index in range(min(boxes.count(), 8)):
            box = boxes.nth(index)
            said = str(box.evaluate(
                "e => { const l = (e.labels && e.labels[0]) || e.closest('label') || e.parentElement;"
                " return ((l && l.innerText) || '') + ' ' + (e.getAttribute('aria-label') || ''); }"
            ) or "")
            if not re.search(r"(?i)\b(?:terms|conditions|privacy|agb|datenschutz)\b", said) \
                    or re.search(r"(?i)\b(?:newsletter|marketing|offers|promotion\w*)\b", said) or box.is_checked():
                continue
            box.check(timeout=3_000)
            self.page.wait_for_timeout(500)
            print(f"      -> koşullar işaretlendi: {said.strip()[:60]}")
            if not button.is_disabled(timeout=1_000):
                return True
        return False

    def _sso_sign_in(self) -> bool:
        """Sign in with the browser's LinkedIn/Google session; True once back."""
        tried = getattr(self, "_sso_tried_hosts", None)
        if not isinstance(tried, set):
            tried = self._sso_tried_hosts = set()
        portal = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        if not portal:
            return False
        email = str(self.profile.personal.get("email") or "").strip().casefold()
        for name, idp_rx in self.SSO_PROVIDERS:
            button = None
            try:
                rows = self.page.locator("button:visible, a:visible, [role=button]:visible")
                for index in range(min(rows.count(), 80)):
                    row = rows.nth(index)
                    said = " ".join(str(x or "") for x in (
                        row.inner_text(timeout=500), row.get_attribute("aria-label"), row.get_attribute("title"),
                    ))
                    if re.search(rf"(?i)\b(?:sign ?in|log ?in|continue|sign ?up)\b.{{0,20}}\b{name}\b", said):
                        button = row
                        break
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "account.sso_find")
            if button is None or (portal, name) in tried:
                continue
            tried.add((portal, name))
            print(f"      -> hesap kapısı: {name} oturumuyla giriş deneniyor")
            obs.event("account.sso_start", provider=name, host=portal[:80])
            context = self.page.context
            before = set(context.pages)
            try:
                if button.is_disabled(timeout=1_000):
                    self._tick_terms_for(button)
                button.click(timeout=5_000)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "account.sso_click")
                continue
            deadline = time.monotonic() + 45
            aborted = False
            while time.monotonic() < deadline and not aborted:
                self.page.wait_for_timeout(800)
                pages = [pg for pg in context.pages if not pg.is_closed()]
                idp_pages = [pg for pg in pages if re.search(idp_rx, str(pg.url or ""))]
                for idp in idp_pages:
                    if idp.locator('input[type="password"]:visible').count():
                        print(f"      ! {name} parola istiyor; oturum kapalı, SSO bırakılıyor")
                        obs.event("account.sso_needs_password", level="WARNING", provider=name)
                        try:
                            if idp is not self.page:
                                idp.close()
                            else:
                                self.page.go_back()
                        except Exception:  # noqa: BLE001
                            pass
                        aborted = True
                        break
                    self._sso_answer_idp(idp, name, email)
                if aborted:
                    break
                here = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
                popup_open = any(pg not in before and re.search(idp_rx, str(pg.url or "")) for pg in pages)
                if here == portal and not popup_open and not re.search(idp_rx, str(self.page.url or "")):
                    self.page.wait_for_timeout(2_000)
                    if not self._login_form_visible() and not re.search(
                        r"(?i)sign in using (?:linkedin|google)", self._text()
                    ):
                        print(f"      -> {name} ile giriş tamam")
                        obs.event("account.sso_done", provider=name, host=portal[:80])
                        self.registry.record(self.page.url, email, "created")
                        self._leave_candidate_panel()
                        return True
            if aborted:
                self.page.wait_for_timeout(1_500)
                continue
            print(f"      ! {name} girişi portala dönmedi")
            obs.event("account.sso_timeout", level="WARNING", provider=name)
            return False
        return False

    def _sso_answer_idp(self, idp, name: str, email: str) -> None:
        """Choose the applicant's account and approve the consent screen."""
        try:
            if name == "google":
                chooser = idp.locator(f'[data-email="{email}" i], [data-identifier="{email}" i]')
                if chooser.count():
                    chooser.first.click(timeout=3_000)
                    idp.wait_for_timeout(1_500)
                    return
            approve = idp.locator(
                'button:visible, input[type="submit"]:visible, [role=button]:visible'
            ).filter(has_text=re.compile(r"^\s*(?:allow|continue|devam|izin ver|accept|agree)\b", re.I))
            if approve.count():
                approve.first.click(timeout=3_000)
                idp.wait_for_timeout(1_500)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "account.sso_idp")

    def _continue_with_email(self, credentials: dict[str, str]) -> bool:
        """STEP 1 on a passwordless wall: try to log in with the stored account.

        The e-mail box is filled, Continue is pressed, and whatever comes back
        is answered: a password step with the stored password, an "unknown
        e-mail" answer by giving up so the caller registers instead. Returning
        False here is not a failure - it is the wall saying the applicant has
        no account yet, which is exactly what step 2 is for.
        """
        if not self._advance_email_step(str(credentials.get("email") or "")):
            return False
        # The password step can arrive late (emagine's Angular step: ~4 s);
        # read too early, an existing account was taken for none and Sign up
        # answered "An account with this email already exists".
        # ...or on ANOTHER host: passport.amazon.jobs hands the e-mail to
        # its identity service, which loads the password step ~3-6 s later.
        for attempt in range(30):
            try:
                if self._login_form_visible() or self._registration_form_visible():
                    break
                if self._auth_failed():
                    break
                # THE E-MAIL STEP CAN BE THE APPLICATION'S OWN FIRST STEP.
                # EnBW (Phenom): "E-Mail (private)" + Next opens "Gender /
                # First Name / Mobile phone..." -- no account at all. Read as
                # a wall, the header's "Sign Up" was pressed and an account
                # was created that then held the run (2026-11-10).
                if attempt >= 4 and attempt % 2 == 0 and not self.page.locator(
                    'input[type="password"]:visible'
                ).count():
                    census = control_census(self.page)
                    if int(census.get("field_count") or 0) >= 4:
                        print("      -> e-posta adımı başvuru formunu açtı; hesap gerekmiyor")
                        obs.event("account.email_step_opened_form", url=str(self.page.url)[:200])
                        return True
            except Exception as _obs_exc:  # noqa: BLE001 - mid-navigation
                obs.swallowed(_obs_exc, "_continue_with_email.wait")
            self.page.wait_for_timeout(500)
        if self._login_form_visible():
            return self._login_with_stored(credentials)
        if self._auth_failed():
            print("      -> bu e-posta ile hesap yok; hesap oluşturmaya geçiliyor")
            return False
        # A registration step is handled by the caller's fill/submit loop.
        return False

    def _login_with_stored(self, credentials: dict[str, str]) -> bool:
        """Sign in with the stored password; once more with an older one.

        THE APPLICANT USED TWO PASSWORDS. An account opened before the change
        takes the old one (Hitachi Workday 2026-11-10: "wrong password",
        account_password_mismatch twice). Only after the site said the
        password was wrong, only once per host, never at an identity provider.
        """
        self._last_login_rejected = False
        if self._login_with_stored_once(credentials):
            return True
        if not getattr(self, "_last_login_rejected", False):
            return False
        try:
            older = self.profile.previous_passwords(self.page.url)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_login_with_stored.previous")
            older = []
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        retried = getattr(self, "_older_password_hosts", None)
        if not isinstance(retried, set):
            retried = self._older_password_hosts = set()
        # A Taleo account opened by this run has a MAILED access code as its
        # first password (NATO).
        if "taleo.net" in host and self._taleo_access_code_login():
            return True
        for password in older:
            if host in retried or password == str(credentials.get("password") or ""):
                continue
            retried.add(host)
            getattr(self, "_login_attempted_hosts", set()).discard(host)
            print("      -> kayitli parola gecmedi; onceki parola deneniyor")
            obs.event("account.login_previous_password", host=host)
            self._last_login_rejected = False
            if self._login_with_stored_once(dict(credentials, password=password)):
                try:
                    self.vault.set(self.page.url, str(credentials.get("email") or ""), password, status="previous")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_login_with_stored.remember")
                return True
        # BOTH PASSWORDS REFUSED ON AN EXISTING ACCOUNT: the portal's own
        # "Forgot password" mail resets it to the stored one (user, 2026-11-10).
        # DHL (Avature): "The username or password may be incorrect" -- the
        # reset was only reached on a second account-creation pass, which a
        # portal without a visible sign-up link never gets to (2026-11-15).
        if getattr(self, "_last_login_rejected", False) and self._page_says_wrong_password():
            # NO ACCOUNT KNOWN, NO RESET. brainhunter (PHSA x5), UltiPro (MDA,
            # Peoples) and GetHired answer an unknown e-mail with the same
            # "wrong password"; the reset mail never comes because there is
            # no account -- not one mail from those sites since 2026-11-10 --
            # and each job died waiting (2026-11-19). Where the account
            # database knows no account, the account is created instead.
            # ...UNLESS THE SITE ITSELF SAYS THE USER EXISTS (user, 2026-11-19:
            # "if the site says there is a user, reset"). Then the account
            # database learns it and the reset runs.
            try:
                says_exists = self.says_account_exists()
            except Exception:  # noqa: BLE001
                says_exists = False
            if says_exists and not self.registry.has_account(str(self.page.url or "")):
                self.registry.record(str(self.page.url or ""), str(credentials.get("email") or ""), "exists")
                print("      -> site bu e-postayla hesap olduğunu söylüyor; DB'ye yazıldı, parola sıfırlanıyor")
            if not self.registry.has_account(str(self.page.url or "")):
                print("      -> bu sitede kayıtlı hesap yok (DB); parola sıfırlama yerine hesap oluşturulacak")
                obs.event("account.reset_skipped_no_account", host=host)
                return False
            if self._reset_password(credentials):
                getattr(self, "_login_attempted_hosts", set()).discard(host)
                self._last_login_rejected = False
                if self._login_form_visible() and self._login_with_stored_once(credentials):
                    return True
        return False

    _WRONG_PASSWORD_RX = re.compile(
        r"wrong (?:email address or )?password|incorrect password|might be locked|password (?:is )?(?:incorrect|wrong)"
        r"|\bacces denied\b"  # OTYS (i4m), its own spelling
        r"|(?:username|user name|e-?mail|login) (?:and|or) password (?:may be|is|are|was|were) (?:incorrect|invalid|wrong)"
        r"|invalid (?:username|user name|e-?mail|login|credentials)(?: or password)?|incorrect (?:username|user name|e-?mail)(?: or password)?"
        r"|password errata|credenziali non valide|falsches passwort|benutzername oder passwort (?:ist )?(?:falsch|ung[üu]ltig)"
        r"|contraseña incorrecta|mot de passe incorrect"
        # "Correo o contraseña inválidos" (Altia, 2026-11-17) and its siblings.
        r"|(?:correo|usuario|e-?mail)\s+o\s+contraseña\s+(?:no\s+)?(?:inv[aá]lid|incorrect|err[oó]ne)"
        r"|(?:e-?mail|identifiant|adresse e-?mail)\s+ou\s+mot de passe\s+(?:invalide|incorrect)|identifiants? invalides?"
        r"|e-?mail(?:adresse)?\s+oder\s+passwort\s+(?:ist\s+)?(?:falsch|ung[üu]ltig)"
        r"|e-?mail(?:adres)?\s+of\s+wachtwoord\s+(?:is\s+)?(?:onjuist|ongeldig)|email\s+o\s+password\s+(?:non\s+)?(?:valid|errat)"
        r"|(?:kullan[ıi]c[ıi] ad[ıi]|e-?posta)\s+veya\s+[şs]ifre\s+(?:hatal|yanl[ıi][şs])",
        re.I,
    )

    def _page_says_wrong_password(self) -> bool:
        try:
            # The sign-in panel can sit under a long advert: Altia's "Correo o
            # contraseña inválidos" came after 5000 characters (2026-11-17).
            said = str(self.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 80000)") or "")
        except Exception:  # noqa: BLE001
            return False
        return bool(self._WRONG_PASSWORD_RX.search(said))

    _FORGOT_RX = (
        r"forgot(?:ten)?\s+(?:(?:your|my)\s+)?password", r"reset\s+(?:your\s+)?password", r"trouble\s+signing\s+in",
        r"passwort\s+vergessen", r"passwort\s+zur[üu]cksetzen", r"mot\s+de\s+passe\s+oubli",
        r"olvid\w*\s+(?:tu\s+|su\s+)?contrase", r"password\s+dimenticat", r"recuper\w*\s+(?:la\s+)?password", r"wachtwoord\s+vergeten",
        r"glemt\s+(?:dit\s+)?(?:adgangskode|passord|lösenord)", r"şifremi\s+unuttum",
    )

    def _press_workday_aware(self, control) -> None:
        """Press a button whose real target may be Workday's click_filter.

        Workday draws `<button aria-hidden="true">Reset Password</button>`
        under a `div[data-automation-id=click_filter][aria-label="Reset
        Password"]`; a click on the button lands on nothing and the reset
        mail was never sent (Vantage, Centrica 2026-11-10).
        """
        try:
            hidden = str(control.get_attribute("aria-hidden") or "") == "true"
            label = " ".join(str(control.inner_text(timeout=1_000) or "").split())
        except Exception:  # noqa: BLE001
            hidden, label = False, ""
        if hidden:
            # The overlay is the button's own sibling, and its label need not
            # match: Dedalus' "Sign In" sits under aria-label="Submit"; looked
            # up by label, the click timed out and the stored password read as
            # refused (2026-11-16).
            sibling = control.locator(
                'xpath=preceding-sibling::*[@data-automation-id="click_filter"]'
                ' | following-sibling::*[@data-automation-id="click_filter"]'
            ).first
            overlay = sibling
            try:
                if not sibling.count() and label:
                    overlay = self.page.locator(
                        f'[data-automation-id="click_filter"][aria-label="{label}"]'
                    ).first
                if overlay.count() and overlay.is_visible():
                    overlay.click(timeout=5_000)
                    return
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "_press_workday_aware.overlay")
        # A COVERED SUBMIT IS PRESSED ITSELF. i4m's cookie box lies over
        # "Login and apply": the forced click hit the box, nothing was posted
        # and the sign-in read as refused (2026-12-27).
        try:
            covered = bool(control.evaluate("""e => {
              if (!/^(submit|image)$/i.test(e.type || '') || !e.form) return false;
              e.scrollIntoView({block: 'center'});
              const r = e.getBoundingClientRect();
              const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
              return Boolean(top && top !== e && !e.contains(top));
            }"""))
            if covered:
                control.evaluate("e => e.click()")
                return
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_press_workday_aware.covered")
        safe_click(control, timeout=5_000)

    def _reset_password(self, credentials: dict[str, str]) -> bool:
        """Reset an employer portal's password to the stored one, from the mail.

        ONLY an employer portal (never an identity provider), only once per
        host per run, only after both the stored and the older password were
        refused. The portal mails a link to its own host; the link is opened
        in this tab, every new-password box gets ``ats_password`` and the
        stored credentials sign in afterwards.
        """
        url = str(self.page.url or "")
        host = (urlsplit(url).hostname or "").casefold()
        email = str(credentials.get("email") or "").strip()
        password = str(self.profile.personal.get("ats_password") or "").strip()
        if not host or not email or not password:
            return False
        if any(host == idp or host.endswith("." + idp)
               for idp in ("google.com", "linkedin.com", "microsoftonline.com", "live.com", "apple.com")):
            return False
        done = getattr(self, "_reset_hosts", None)
        if not isinstance(done, set):
            done = self._reset_hosts = set()
        if host in done:
            return False
        done.add(host)
        try:
            self._dismiss_auth_error_dialog(wait_seconds=1.0)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_reset_password.dialog")
        try:
            forgot = find_clickable(self.page, self._FORGOT_RX)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_reset_password.find")
            forgot = None
        if forgot is None:
            return False
        print("      -> iki parola da tutmadı; sitenin 'parolamı unuttum' akışıyla parola sıfırlanıyor")
        obs.event("account.password_reset_start", host=host)
        hosts = self._portal_hosts()
        requested_at = time.time()
        try:
            try:
                forgot_href = str(forgot.evaluate(
                    "e => { const a = e.closest('a[href]'); return a ? a.href : '' }"
                ) or "")
            except Exception:  # noqa: BLE001
                forgot_href = ""
            before = str(self.page.url or "")
            self._press_workday_aware(forgot)
            self.page.wait_for_timeout(2_500)
            # SuccessFactors' sign-in dialog swallows the click on its own
            # "Forgot your password?" link (KUKA, 2026-12-21): the page stays,
            # the e-mail went into the dialog and no Submit existed. The link's
            # address is the reset page.
            if (forgot_href.startswith("http") and str(self.page.url or "") == before
                    and forgot_href.split("#")[0] != before.split("#")[0]):
                try:
                    still = forgot.is_visible(timeout=500)
                except Exception:  # noqa: BLE001
                    still = False
                if still:
                    self.page.goto(forgot_href, wait_until="domcontentloaded", timeout=30_000)
                    self.page.wait_for_timeout(2_000)
            self._fill_first(self.EMAIL_INPUTS, email)
            send = find_clickable(self.page, (
                r"reset\s+password", r"send(?:\s+(?:reset|link|email|e-mail))?", r"submit", r"continue",
                r"zur[üu]cksetzen", r"senden", r"absenden", r"weiter", r"envoyer", r"enviar", r"invia",
                r"verstuur", r"gönder", r"next",
                # Altia: "Solicitar nueva contraseña" (2026-11-17).
                r"request(?:\s+(?:a\s+)?(?:new\s+)?(?:password|link|reset))?", r"solicitar", r"restablecer",
                r"r[ée]initialiser", r"demander", r"richiedi", r"reimposta", r"aanvragen", r"anfordern",
                r"new\s+password", r"nueva\s+contrase", r"talep",
            ), prefer_bottom=True)
            if send is None:
                return False
            requested_at = time.time()
            self._press_workday_aware(send)
            self.page.wait_for_timeout(2_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_reset_password.request")
            return False
        print("      -> sıfırlama maili bekleniyor")
        link = fetch_verification_link(
            # A reset mail that comes at all comes at once: all 7 of December's
            # were in the box within 4 s, 16 others never came and cost 100 s each.
            hosts, since=requested_at - 5, timeout_seconds=40.0, fresh_after=requested_at - 5,
            stop=self._mail_wait_stop,
        )
        if not link:
            obs.event("account.password_reset_no_mail", host=host)
            # A portal that sends no reset mail holds no account for this
            # e-mail (Workday Boeing/FLIR/AESO/Vantage, UltiPro, brainhunter:
            # not one reset mail in the box). The database stops claiming one,
            # so the next advert there registers instead of resetting again.
            self.registry.record(url, email, "reset_no_mail")
            # ...and it registers HERE too: "Password Help" has no way to a new
            # account, so the page goes back to the sign-in it came from (VW).
            try:
                if not self._login_form_visible():
                    self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
                    self.page.wait_for_timeout(2_000)
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "_reset_password.no_mail_back")
            return False
        try:
            remember_opened(link)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_reset_password.remember")
        try:
            self.page.goto(link, wait_until="domcontentloaded", timeout=45_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_reset_password.open")
        filled = 0
        for _ in range(20):
            self.page.wait_for_timeout(750)
            try:
                boxes = self.page.locator(self.ACCOUNT_PASSWORD_INPUT)
                count = boxes.count()
            except Exception:  # noqa: BLE001
                count = 0
            visible = []
            for index in range(count):
                box = boxes.nth(index)
                try:
                    if box.is_visible(timeout=300) and self._is_real_box(box):
                        visible.append(box)
                except Exception:  # noqa: BLE001
                    continue
            if visible:
                for box in visible:
                    try:
                        self._write_secret(box, password, timeout=3_000)
                        filled += 1
                    except Exception as exc:  # noqa: BLE001
                        obs.swallowed(exc, "_reset_password.fill")
                break
        if not filled:
            obs.event("account.password_reset_no_form", host=host)
            return False
        try:
            # The password form's own button first, whatever it is called: i4m's
            # had no known name, and a cookie box offered its "Save".
            own = self.page.locator(
                'form:has(input[type="password"]:visible) button[type="submit"]:visible, '
                'form:has(input[type="password"]:visible) input[type="submit"]:visible')
            save = own.first if own.count() == 1 else find_clickable(self.page, (
                r"reset\s+password", r"change\s+password", r"set\s+password", r"save", r"submit", r"confirm",
                r"update", r"continue", r"speichern", r"[äa]ndern", r"best[äa]tigen", r"enregistrer", r"guardar",
                r"opslaan", r"kaydet", r"salva", r"conferma", r"imposta", r"cambia", r"invia", r"next",
            ), prefer_bottom=True)
            if save is None:
                obs.event("account.password_reset_no_button", host=host)
                print("      -> yeni parola sayfasında kaydet düğmesi bulunamadı")
                return False
            self._press_workday_aware(save)
            self.page.wait_for_timeout(4_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_reset_password.save")
            return False
        # A CAPTCHA ON THE NEW-PASSWORD PAGE IS THE PERSON'S. i4m kept the page
        # and the old password; "reset" was printed and every run asked for
        # another mail (2026-12-27). Signed into from now on, never reset.
        try:
            unsaved = bool(self.page.locator(
                'iframe[src*="recaptcha"]:visible, iframe[src*="hcaptcha"]:visible').count()
                and self.page.locator(self.ACCOUNT_PASSWORD_INPUT + ":visible").count()
                and not _captcha_solution_present(self.page))
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_reset_password.captcha")
            unsaved = False
        if unsaved:
            print("      -> yeni parola sayfası CAPTCHA istiyor; parola DEĞİŞMEDİ (sıfırlamayı kullanıcı yapmalı)")
            obs.event("account.password_reset_captcha", host=host)
            self.registry.record(url, email, "reset_needs_person")
            return False
        print("      -> parola sıfırlandı (kayıtlı parola); yeniden giriş yapılıyor")
        obs.event("account.password_reset_done", host=host)
        try:
            self.vault.set(url, email, password, status="stored")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_reset_password.vault")
        # Back to the application: the login form signs in with the new password.
        try:
            if not self._login_form_visible():
                self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
                self.page.wait_for_timeout(2_500)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_reset_password.back")
        getattr(self, "_login_attempted_hosts", set()).discard(host)
        if self._login_form_visible():
            return self._login_with_stored_once(dict(credentials, password=password))
        return True

    def _login_with_stored_once(self, credentials: dict[str, str]) -> bool:
        if not credentials:
            return False
        email = str(credentials.get("email") or "").strip()
        password = str(credentials.get("password") or "")
        if not email or not password:
            return False

        # ONE SIGN-IN PER SITE PER JOB. Each press is a login attempt against
        # a real account; a wrong one repeated locks it.
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        tried = getattr(self, "_login_attempted_hosts", None)
        if not isinstance(tried, set):
            tried = self._login_attempted_hosts = set()
        if host in tried:
            return False
        tried.add(host)
        self._fill_first(self.EMAIL_INPUTS, email)
        self._fill_first((self.ACCOUNT_PASSWORD_INPUT,), password)
        # AN EMPTY SIGN-IN IS NOT AN ATTEMPT. Fujitsu's SuccessFactors boxes
        # loaded after the first look: Sign In was pressed over empty fields
        # ("This field is required"), the one attempt per site was spent, and
        # the real sign-in never ran (2026-11-17).
        try:
            # Gigya (SAP) keeps a dozen hidden password boxes on the page:
            # only the visible one is this sign-in's.
            boxes = self.page.locator(self.ACCOUNT_PASSWORD_INPUT + ":visible")
            typed = any((boxes.nth(i).input_value(timeout=800) or "").strip() for i in range(min(boxes.count(), 4)))
        except Exception:  # noqa: BLE001
            typed = False
        if not typed:
            tried.discard(host)
            return False
        # A KNOWN PORTAL'S CAPTCHA-GUARDED SIGN-IN IS THE PERSON'S TICK, NOT A
        # REASON TO REGISTER. SuccessFactors (Liebherr, Deutsche Boerse, BT,
        # Hexagon) drew a CAPTCHA on "Sign In": the press did nothing, the
        # gate took that as "no account", filled the registration again and
        # stopped on ITS CAPTCHA -- every day (user, 2026-12-15: "it should
        # login directly"). E-mail + password stay typed; the tab is left.
        self._captcha_guarded_sign_in(before_press=True)
        login = find_clickable(self.page, self.LOGIN_PATTERNS)
        if login is None and not self._registration_form_visible():
            login = find_clickable(self.page, self.PASSWORD_STEP_SUBMIT, prefer_bottom=True)
        # THE FORM'S OWN BUTTON, NOT THE MENU'S LINK. i4m's menu says "Login" and
        # its form "Login and apply": the link threw the typed sign-in away.
        try:
            if login is not None and login.evaluate(
                    "e => !!e.closest('a[href]') && !(e.closest('form') && e.closest('form').querySelector('input[type=password]'))"):
                own = self.page.locator(
                    'form:has(input[type="password"]:visible) button[type="submit"]:visible, '
                    'form:has(input[type="password"]:visible) input[type="submit"]:visible')
                if own.count() == 1:
                    login = own.first
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_login_with_stored.own_submit")
        password_box = None
        submitted_at = time.time()
        if login is None:
            # A WORDLESS ARROW IS THE SIGN-IN TOO. Employment Hero's password
            # step submits with an icon button inside the box ("->"); no label
            # matched and the stored password sat there unsent. The form's own
            # submit, else Enter in the password box, sends it.
            try:
                submit = self.page.locator(
                    'form:has(input[type="password"]:visible) button[type="submit"]:visible, '
                    'form:has(input[type="password"]:visible) input[type="submit"]:visible'
                )
                if submit.count() == 1:
                    login = submit.first
                else:
                    box = self.page.locator(self.ACCOUNT_PASSWORD_INPUT).first
                    if box.count() and box.is_visible():
                        password_box = box
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_login_with_stored.wordless_submit")
            if login is None and password_box is None:
                return False

        before_url = str(self.page.url or "")
        if login is not None:
            # Workday's "Sign In" is an aria-hidden button under a click_filter
            # overlay: the plain click timed out, the password was never sent,
            # and the run read it as refused (Dedalus, 2026-11-16).
            self._press_workday_aware(login)
        else:
            password_box.press("Enter", timeout=3_000)
        # A login is a server round trip: SuccessFactors took ~2 s, and the
        # fixed 750 ms read the still-open dialog as a failed sign-in.
        for _ in range(16):
            self.page.wait_for_timeout(500)
            try:
                if str(self.page.url or "") != before_url or not self._login_form_visible():
                    break
                if self._auth_failed():
                    break
            except Exception as _obs_exc:  # noqa: BLE001 - mid-navigation
                obs.swallowed(_obs_exc, "_login_with_stored.wait")
                break

        if str(self.page.url or "") != before_url:
            # The new page is not read before it exists: E.S. Fox's failed
            # sign-in navigated, the half-loaded page had no login form, and
            # "login_ok" was recorded over "Invalid email address or password".
            try:
                self.page.wait_for_load_state("domcontentloaded", timeout=8_000)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_login_with_stored.settle")
            for _ in range(6):
                self.page.wait_for_timeout(500)
                if self._login_form_visible() or self._auth_failed():
                    break
        # A MAILED CODE AFTER THE PASSWORD IS PART OF SIGNING IN (Amazon A to
        # Z: password, then "Enter the code we sent to your e-mail").
        for _ in range(8):
            if self._verification_step_visible():
                print("      -> giriş e-posta koduyla doğrulanıyor; kod gelen kutusundan okunuyor")
                if self._clear_verification_step(submitted_at, timeout_seconds=120.0):
                    try:
                        self.page.wait_for_load_state("domcontentloaded", timeout=10_000)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_login_with_stored.code_settle")
                    self.page.wait_for_timeout(1500)
                break
            if str(self.page.url or "") != before_url and not self._login_form_visible():
                break
            self.page.wait_for_timeout(500)
        # A "you will be redirected" page is the server's answer still on its
        # way. NATEK's failed sign-in passed through it to login.php?error=1;
        # read in between it had no login form and became "login_ok"
        # (2026-12-11).
        for _ in range(12):
            if not re.search(r"(?i)not redirected automatically|you will be redirected|redirecting", self._text()[:2000]):
                break
            self.page.wait_for_timeout(500)
        post = self._text()
        _query = urlsplit(str(self.page.url or "")).query
        # OTYS answers a wrong password with "Acces denied." over the same form.
        if self._auth_failed(post) or (
                re.search(r"(?i)\bacces+ denied\b", post) and self._login_form_visible()) or (
                str(self.page.url or "") != before_url and re.search(r"(?i)(?:^|&)(?:error|login_?error|failed)=(?!0\b)\w", _query)
                and self._login_form_visible()):
            self._last_login_rejected = True
            print("      -> kayıtlı parola bu sitede geçmedi; hesap oluşturmaya geçiliyor")
            return False
        # A password box still on screen is a login that did not happen.
        try:
            still_asking = bool(self.page.evaluate(deep_script(
                "() => { const s = __EAA.surface(); return [...__EAA.deepQueryAll('input[type=password]')]"
                ".some(el => __EAA.visible(el) && !__EAA.inert(el, s)); }")))
        except Exception:  # noqa: BLE001
            still_asking = False
        if still_asking and str(self.page.url or "") == before_url:
            self._captcha_guarded_sign_in(before_press=False)
            return False
        if not self._login_form_visible():
            self.registry.record(before_url, email, "login_ok")
            return True
        if str(self.page.url or "") != before_url and not self._login_form_visible():
            self.registry.record(before_url, email, "login_ok")
            return True
        return False

    def _captcha_guarded_sign_in(self, *, before_press: bool) -> None:
        """Stop on a CAPTCHA'd sign-in of a portal the registry knows."""
        try:
            if not self.registry.known(str(self.page.url or "")):
                return
            if not _active_captcha_dom(self.page) or _captcha_solution_present(self.page):
                return
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_captcha_guarded_sign_in")
            return
        obs.event("account.login_captcha_left", url=str(self.page.url)[:200], before_press=before_press)
        print("      -> bu portalda hesap kayıtlı; giriş CAPTCHA korumalı: e-posta+parola yazıldı, tik + Sign In sende (kayıt açılmıyor)")
        raise ManualCheckpoint(
            "Giriş CAPTCHA korumalı; e-posta ve parola yazıldı, tikleyip giriş yap -- başvuruyu program doldurur.",
            code="captcha", recoverable=False,
        )

    def _email_only_login(self, email: str) -> bool:
        """A login box that asks only for the e-mail: fill it and press its button.

        Doxis (SER Group) answers a second registration with "You have
        registered already. Please log in with your email address." under a
        "Login" block holding one empty Email box and "Log in" -- no password.
        The password-shaped login check never saw it and Register was pressed
        until the action-loop guard stopped the job.
        """
        if not email:
            return False
        try:
            found = bool(self.page.evaluate(r"""(mine) => {
              const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                return r.width > 2 && r.height > 2 && s.display !== 'none' && s.visibility !== 'hidden'; };
              for (const el of document.querySelectorAll('[data-eaa-email-login]')) el.removeAttribute('data-eaa-email-login');
              const loginRx = /^(log ?in|sign ?in|login|anmelden|einloggen|se connecter|inloggen|accedi|iniciar sesi[oó]n)$/i;
              const buttons = [...document.querySelectorAll('button,input[type=submit],input[type=button],a[role=button],[role=button]')]
                // Bilingual captions ("Login/Se connecter", Compugen) name one action.
                .filter(vis).filter(b => String(b.innerText || b.value || '').trim().split(/\s*\/\s*/).some(part => loginRx.test(part)));
              for (const button of buttons) {
                let box = button.parentElement;
                for (let depth = 0; box && depth < 5; depth++, box = box.parentElement) {
                  const inputs = [...box.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button])')].filter(vis);
                  if (!inputs.length) continue;
                  if (inputs.some(i => String(i.type).toLowerCase() === 'password')) break;
                  if (inputs.length !== 1) break;
                  const i = inputs[0];
                  const hint = [i.type, i.name, i.id, i.placeholder, i.getAttribute('aria-label'), box.innerText.slice(0, 200)].join(' ');
                  const typed = String(i.value || '').trim().toLowerCase();
                  if (!/mail/i.test(hint) || (typed && typed !== String(mine || '').toLowerCase())) break;
                  i.setAttribute('data-eaa-email-login', 'input');
                  button.setAttribute('data-eaa-email-login', 'button');
                  return true;
                }
              }
              return false;
            }""", email))
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_email_only_login.scan")
            return False
        if not found:
            return False
        print("      [ACCOUNT] yalnız e-posta isteyen giriş kutusu; e-posta yazılıp giriş yapılıyor")
        obs.event("account.email_only_login", url=str(self.page.url)[:200])
        try:
            before_url = str(self.page.url or "")
            self.page.locator('[data-eaa-email-login="input"]').first.fill(email, timeout=4_000)
            pressed_at = time.time()
            safe_click(self.page.locator('[data-eaa-email-login="button"]').first, timeout=5_000)
            for _ in range(12):
                self.page.wait_for_timeout(500)
                if str(self.page.url or "") != before_url or self._verification_step_visible():
                    break
            # THE E-MAIL LOGIN MAILS A CODE (Ikano, Salesforce: "Enter
            # authentication code"). It is read and typed here; returning at
            # the code page sent the run back to Register three times.
            if self._verification_step_visible():
                print("      [ACCOUNT] giriş e-posta koduyla doğrulanıyor; kod gelen kutusundan okunuyor")
                if not self._clear_verification_step(pressed_at - 5, timeout_seconds=150.0):
                    return False
                self.page.wait_for_timeout(2_000)
            self.registry.record(before_url, email, "login_ok")
            return True
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_email_only_login.act")
            return False

    def _dismiss_auth_error_dialog(self, wait_seconds: float = 0.0) -> bool:
        """Close a login-error dialog so the page behind it can be used.

        The dialog arrives after the login request answers (SAP: ~1-2 s after
        the login check already gave up), so a just-failed login waits for it.
        """
        import time as _time
        deadline = _time.monotonic() + max(0.0, wait_seconds)
        while True:
            closed = self._dismiss_auth_error_dialog_once() and self._press_marked_auth_close()
            if closed or _time.monotonic() >= deadline:
                break
            self.page.wait_for_timeout(400)
        if closed:
            print("      [ACCOUNT] giriş hatası penceresi kapatıldı; kayıt yolu aranıyor")
            self.page.wait_for_timeout(500)
        return closed

    def _dismiss_auth_error_dialog_once(self) -> bool:
        try:
            return bool(self.page.evaluate(r"""() => {
              const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                return r.width > 2 && r.height > 2 && s.display !== 'none' && s.visibility !== 'hidden'; };
              const boxes = [...document.querySelectorAll('[role=dialog],[role=alertdialog],[aria-modal=true],.modal,.sapMDialog')].filter(vis);
              const rx = /(not found|already (exists|registered|in use|taken)|existiert bereits|bereits registriert|create (a|an) (profile|account)|invalid|incorrect|wrong|error logging|login failed|nicht gefunden|ungültig|ungultig|fehler bei der anmeldung)/i;
              for (const box of boxes) {
                if (!rx.test(box.innerText || '')) continue;
                if (box.querySelector('input[type=password]')) continue;
                const btn = [...box.querySelectorAll('button,[role=button],a')].filter(vis)
                  .find(b => /^(close|ok|okay|schlie(ß|ss)en|fermer|cerrar|chiudi|luk|stäng|sulje|zamknij|kapat|×|x)$/i.test(String(b.innerText || b.getAttribute('aria-label') || '').trim()));
                if (btn) { btn.setAttribute('data-eaa-auth-error-close', '1'); return true; }
              }
              return false;
            }"""))
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_dismiss_auth_error_dialog")
            return False

    def _press_marked_auth_close(self) -> bool:
        # A real pointer click: SAP UI5 ignores a scripted .click().
        try:
            marked = self.page.locator('[data-eaa-auth-error-close="1"]').first
            if not marked.count():
                return False
            safe_click(marked, timeout=3_000)
            try:
                # Gone with its window is the good outcome, not an error
                # (PeopleSoft: three seconds of waiting, then "not closed").
                marked.evaluate("el => el.removeAttribute('data-eaa-auth-error-close')", timeout=300)
            except Exception:  # noqa: BLE001
                pass
            return True
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_dismiss_auth_error_dialog.click")
            return False

    def _login_dialog_frame(self):
        """The frame of an open dialog that is a sign-in form of this same site.

        PeopleSoft draws every window as an iframe over the page: "Sign In"
        (User Name, Password) lay over the registration form, whose two password
        boxes were the only ones the page itself showed (2026-12-25).
        """
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        try:
            for frame in self.page.frames:
                if frame is self.page.main_frame or not host \
                        or (urlsplit(str(frame.url or "")).hostname or "").casefold() != host:
                    continue
                holder = frame.frame_element()
                if not holder.is_visible() or not holder.evaluate(
                        "el => !!el.closest('[role=dialog],[role=alertdialog],[aria-modal=true]')"):
                    continue
                boxes = frame.locator("input[type=password]:visible")
                if boxes.count() == 1 and str(boxes.first.get_attribute("autocomplete") or "") != "new-password" \
                        and frame.locator("input[type=text]:visible,input[type=email]:visible").count() == 1:
                    return frame
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_login_dialog_frame")
        return None

    def _login_in_dialog_frame(self, frame, credentials: dict[str, str]) -> bool:
        """One sign-in with the stored password; True once the window is gone."""
        email = str((credentials or {}).get("email") or "").strip()
        password = str((credentials or {}).get("password") or "")
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        tried = getattr(self, "_login_attempted_hosts", None)
        if not isinstance(tried, set):
            tried = self._login_attempted_hosts = set()
        if not email or not password or host in tried:
            return False
        tried.add(host)
        try:
            self._write_secret(
                frame.locator("input[type=text]:visible,input[type=email]:visible").first, email, timeout=4_000)
            box = frame.locator("input[type=password]:visible").first
            self._write_secret(box, password, timeout=4_000)
            name = re.compile(r"^\s*(?:sign ?in|log ?in|login|anmelden)\s*$", re.I)
            for role in ("button", "link"):
                button = frame.get_by_role(role, name=name)
                if button.count():
                    button.first.click(timeout=4_000)
                    break
            else:
                box.press("Enter", timeout=3_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_login_in_dialog_frame")
            return False
        for _ in range(30):
            self.page.wait_for_timeout(400)
            if self._login_dialog_frame() is None:
                self.page.wait_for_timeout(800)
                return self._login_dialog_frame() is None
        return False

    def sign_in_via_page_link(self, reason: str) -> bool:
        """Open the page's own sign-in link and log in with the stored password.

        Shared by "Account Already Exists" after a submit and by a portal the
        registry already knows, before its registration form is filled.
        """
        url = str(getattr(self.page, "url", "") or "").split("#")[0]
        done = getattr(self, "_page_link_signin", None)
        if not isinstance(done, set):
            done = self._page_link_signin = set()
        if url in done:
            return False
        done.add(url)
        print(f"      [ACCOUNT] {reason}; sayfanın giriş bağlantısıyla kayıtlı parola deneniyor")
        obs.event("account.page_link_sign_in", url=url[:200], reason=reason[:80])
        try:
            # The sign-in form may already be on screen (an inline panel):
            # pressing its button first sends an empty password.
            if self._email_only_login(str(self._credentials().get("email") or "")):
                self._back_to_application(url)
                return True
            if self._login_form_visible():
                print("      [ACCOUNT] giriş formu zaten açık; kayıtlı parola yazılıyor")
                signed_in = self._login_with_stored(self._credentials())
                print(f"      [ACCOUNT] giriş {'başarılı' if signed_in else 'olmadı'}")
                return bool(signed_in)
            # PeopleSoft's "User Name already exists [OK]" lies over the page and
            # took the click on its own "Sign In Now" (2026-12-25).
            self._dismiss_auth_error_dialog()
            # The sentence beside the form first: SuccessFactors' header "Log in"
            # opens another tab, "Already a registered user? Please sign in"
            # the login window over this form (Alstom, 2026-12-12).
            # The form's own "I have registered before" names this very job; a
            # menu's "Login" may sit in a closed submenu (i4m).
            link = find_clickable(self.page, self.RETURNING_APPLICANT) or find_clickable(self.page, (
                r"^\s*please sign in", r"^\s*please log ?in", r"^\s*sign in here", r"^\s*log ?in here",
            )) or find_clickable(self.page, (
                r"please sign in", r"please log ?in", r"sign in here", r"log ?in here",
                r"^\s*(?:log ?in|sign ?in)\s+to\s+apply\s*$",
                # CVWarehouse: "Log in to save time" / "I have applied before".
                r"^\s*(?:log ?in|sign ?in)\s+to\s+(?:save\s+time|your\s+(?:account|profile))\s*$", r"^\s*i have applied before\s*$",
                r"hier ein(?:loggen)?$", *self.LOGIN_PATTERNS,
            ))
            if link is None:
                # Taleo's register.jsf has no way back to its login.jsf on the
                # page (Cognizant: "this user name cannot be used to create a new
                # candidate record" and the run looped on registration).
                login_url = re.sub(r"(?i)/register(\.jsf|\.html?|\b)", r"/login\1", url, count=1)
                if login_url != url:
                    print(f"      [ACCOUNT] giriş bağlantısı yok; giriş sayfası açılıyor: {login_url[:90]}")
                    self.page.goto(login_url, wait_until="domcontentloaded", timeout=30_000)
                    self.page.wait_for_timeout(1500)
                    if self._login_form_visible():
                        signed_in = self._login_with_stored(self._credentials())
                        print(f"      [ACCOUNT] giriş {'başarılı' if signed_in else 'olmadı'}")
                        return bool(signed_in)
                print("      [ACCOUNT] giriş bağlantısı bulunamadı")
                return False
            try:
                label = (link.inner_text(timeout=800) or "").strip()[:40]
            except Exception:  # noqa: BLE001
                label = ""
            print(f"      [ACCOUNT] giriş bağlantısı: {label or '?'}")
            try:
                safe_click(link, timeout=5_000)
            except Exception as _obs_exc:  # noqa: BLE001
                # A cookie layer or the sticky header takes the click (i4m);
                # a plain link has its address.
                obs.swallowed(_obs_exc, "sign_in_via_page_link.click")
                if not self._follow_link_target(link):
                    return False
            # Only a page that IS a login form gets the password: typed into
            # the registration form still on screen, it would set a new one.
            for _ in range(20):
                self.page.wait_for_timeout(400)
                if self._login_form_visible():
                    break
                frame = self._login_dialog_frame()
                if frame is not None:
                    signed_in = self._login_in_dialog_frame(frame, self._credentials())
                    print(f"      [ACCOUNT] pencere içi giriş {'başarılı' if signed_in else 'olmadı'}")
                    return signed_in
            else:
                print("      [ACCOUNT] giriş formu açılmadı")
                return False
            signed_in = self._login_with_stored(self._credentials())
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "sign_in_via_page_link")
            return False
        print(f"      [ACCOUNT] giriş {'başarılı' if signed_in else 'olmadı'}")
        # BACK TO THE APPLICATION. Deutsche Bahn (Avature) signs in onto the
        # candidate's dashboard (ProfileApplications); the job's own apply page
        # is where the application continues (2026-11-10).
        if signed_in:
            self._back_to_application(url)
        return bool(signed_in)

    def _leave_candidate_panel(self) -> None:
        """Signed in onto the portal's own menu: reopen the posting."""
        posting = str(getattr(self, "job_url", "") or "")
        now = str(self.page.url or "")
        # The site's bare front page is no application either: Pitch N Hire
        # signs in with Google onto "/" and the job was lost (2026-12-26).
        front = urlsplit(now).path.strip("/") == "" and urlsplit(posting).path.strip("/") != "" and not urlsplit(now).fragment
        if not posting or not (front or re.search(
                r"(?i)candidateuser|opmode=candidate|dashboard|myaccount|my-account|candidatehome", now)):
            return
        if urlsplit(posting).hostname != urlsplit(now).hostname:
            return
        print("      [ACCOUNT] giriş panele indi; ilanın kendi sayfası açılıyor")
        try:
            self.page.goto(posting, wait_until="domcontentloaded", timeout=45_000)
            self.page.wait_for_timeout(2_500)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "leave_candidate_panel")

    def _back_to_application(self, url: str) -> None:
        """Signed in onto a dashboard: reopen the job's own apply page."""
        try:
            from urllib.parse import unquote, urljoin
            # A login page that carries its way back (Salesforce: startURL=
            # /apex/fRecruit__Apply?...vacancyNo=VN10345) is followed there.
            back = re.search(r"(?i)[?&](?:starturl|returnurl|redirect(?:_?url)?|next)=([^&#]+)", url)
            if back:
                target = unquote(back.group(1))
                # Salesforce Sites: "/apex/Page" lives under the site prefix ("/recruit/Page").
                prefix = re.match(r"https?://[^/]+/([^/?#]+)/", url)
                if target.startswith("/apex/") and prefix and prefix.group(1).lower() != "apex":
                    target = f"/{prefix.group(1)}/" + target[len("/apex/"):]
                url = urljoin(url, target)
            now = str(self.page.url or "")
            job = re.search(r"(?i)[?&](?:jobid|job_id|reqid|requisitionid|folderid|postingid|jobreqid|req_id|vacancyid|vacancyno)=([\w-]+)", url) \
                or re.search(r"(?i)/(?:jobs?|offers?|ofertas?|vacanc\w*|positions?|jobdetail|job-detail|requisitions?|postings?)/([\w-]{5,})", url)
            # Altia (Bizneo) signs in onto /cv/<name>/candidacies (2026-11-17).
            if (job and job.group(1) not in now
                    and re.search(r"(?i)profile|dashboard|myaccount|my-account|home|applications?\b|myapplication|/cv/|candidac|perfil", now)):
                print("      [ACCOUNT] giriş panele indi; başvuru sayfasına dönülüyor")
                self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
                self.page.wait_for_timeout(2_500)
                # The register/login URL itself sends a signed-in user to the
                # dashboard again (Siemens Avature: Register?folderId= ->
                # Profile, 2026-12-21): the job's own posting continues it.
                posting = str(getattr(self, "job_url", "") or "")
                again = str(self.page.url or "")
                if (posting and job.group(1) not in again and posting.split("#")[0] != url.split("#")[0]
                        and re.search(r"(?i)profile|dashboard|myaccount|my-account|home|applications?\b|myapplication|/cv/|candidac|perfil", again)):
                    print("      [ACCOUNT] panel yine açıldı; ilanın kendi sayfası açılıyor")
                    self.page.goto(posting, wait_until="domcontentloaded", timeout=45_000)
                    self.page.wait_for_timeout(2_500)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "sign_in_via_page_link.back")

    def _accept_agreement_page(self, click_and_wait: Callable | None = None) -> bool:
        """Press "I Accept" on a page that is only an Accept/Decline agreement."""
        try:
            if self.page.locator('input[type="password"]:visible, input[type="email"]:visible').count():
                return False
            accept = self.page.locator(
                'button:visible, input[type="button"]:visible, input[type="submit"]:visible, a[role="button"]:visible'
            ).filter(has_text=re.compile(r"^\s*(?:i\s+)?(?:accept|agree|confirm)\s*$", re.I))
            if not accept.count():
                accept = self.page.locator(
                    'input[type="button"]:visible, input[type="submit"]:visible'
                ).and_(self.page.locator('[value="I Accept" i], [value="Accept" i], [value="I Agree" i], [value="Agree" i], [value="I Confirm" i]'))
            decline = self.page.locator(
                'button:visible, input[type="button"]:visible, input[type="submit"]:visible, a:visible'
            ).filter(has_text=re.compile(r"^\s*(?:(?:i\s+)?(?:decline|disagree|do not accept)|back to home)\s*$", re.I))
            if not decline.count():
                # Taleo (Cognizant): "I Confirm" beside "Back to Home".
                decline = self.page.locator(
                    '[value="I Decline" i], [value="Decline" i], [value="I Disagree" i], [value="Back to Home" i]'
                )
            # ADP's notice ("Certain jurisdictions require notice of how we use
            # and process your data") holds one button, "Consent & Continue",
            # and no Decline; unknown, every ADP job lost 25 s and two model
            # calls before the page agent pressed it (2026-12-20).
            consent = self.page.locator('button:visible, sdf-button:visible, [role="button"]:visible').filter(
                has_text=re.compile(r"^\s*(?:i\s+)?consent\s*(?:&|and)\s*continue\s*$", re.I))
            if not accept.count() and consent.count():
                accept = consent
            elif accept.count() != 1 or not decline.count():
                return False
            body = str(self.page.evaluate(
                "() => (document.body && document.body.innerText || '').slice(0, 3000)") or "")
            if accept is not consent and not re.search(r"(?i)privacy|agreement|terms|consent|datenschutz|confidential", body):
                return False
            target = accept.first
            if click_and_wait is not None:
                click_and_wait(target, "privacy agreement accept")
            else:
                target.click(timeout=5_000)
                self.page.wait_for_timeout(1_500)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_accept_agreement_page")
            return False
        print("      [ACCOUNT] gizlilik sözleşmesi sayfası kabul edildi")
        return True

    def pick_google_account(self) -> bool:
        """On Google's account chooser, click the applicant's own account row.

        Google Careers (and Primetag's Google sign-in) send Apply through
        accounts.google.com/.../accountchooser; the browser is already signed
        in, so the row is the whole step -- no password is typed here. Any
        other account, or a row that is not there, leaves the page alone.
        """
        url = str(self.page.url or "")
        host = (urlsplit(url).hostname or "").casefold()
        if host != "accounts.google.com" or "accountchooser" not in url.casefold():
            return False
        email = str(self.profile.personal.get("email") or "").strip().casefold()
        if not email or '"' in email:
            return False
        try:
            row = self.page.locator(
                f'[data-identifier="{email}" i], [data-email="{email}" i]'
            ).first
            if not row.count() or not row.is_visible():
                return False
            row.click(timeout=5_000)
            self.page.wait_for_load_state("domcontentloaded", timeout=20_000)
            self.page.wait_for_timeout(2_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "pick_google_account")
            return False
        print("      [ACCOUNT] Google hesap seçicisinde başvuranın hesabı seçildi")
        # The browser's Google session has expired: Google wants the account
        # password, which is never typed here. Say so once instead of
        # "filling" the sign-in page (it ticked "Show password").
        if "/challenge/" in str(self.page.url or ""):
            raise ManualCheckpoint(
                "Google oturumu parola istiyor; tarayıcıda Google hesabına bir kez giriş yapılmalı.",
                code="sso_password_required", recoverable=False,
            )
        return True

    def _person_passed_captcha_here(self) -> bool:
        """The registration form in front of us holds a CAPTCHA the person solved.

        The portal is "known" from the moment its registration CAPTCHA was
        left for the person (captcha_pending), and a known portal is signed
        into: the engine would walk away from the solved form to a sign-in
        that cannot succeed -- the account is this very form, unsent.
        """
        try:
            return bool(self._registration_form_visible() and _captcha_solution_present(self.page))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "person_passed_captcha_here")
            return False

    def sign_in_if_known(self) -> bool:
        """A portal that already holds an account is signed into, not joined.

        Only where the page itself asks for a NEW password (a registration
        form, alone or inside the application) and offers a sign-in link.
        """
        here = str(self.page.url or "")
        # THE FORM'S OWN "I HAVE REGISTERED BEFORE" (OTYS: In4Matic; user,
        # 2026-12-27: "it should login first"). The first application there
        # makes the account, so the site is remembered and signed into from
        # the next one on; a refused sign-in comes back to the form.
        returning = find_clickable(self.page, self.RETURNING_APPLICANT)
        if not self.registry.known(here):
            if returning is not None and not self.registry.cannot_register(here) and self.registry.unseen(here):
                self.registry.record(here, str(self._credentials().get("email") or ""), "returning_form")
            return False
        if self._person_passed_captcha_here():
            return False
        if returning is not None and not self._login_form_visible():
            if self.sign_in_via_page_link("bu sitede daha önce kayıt olundu"):
                return True
            if str(self.page.url or "") != here:
                print("      [ACCOUNT] giriş olmadı; başvuru formuna dönülüyor")
                self.page.goto(here, wait_until="domcontentloaded", timeout=45_000)
                self.page.wait_for_timeout(1_500)
            return False
        shape = self._form_shape()
        # ...or where the form itself offers the member's way in: GetHired
        # (Dawson) "Already a GetHired.com member? Login to Apply" under a
        # guest form that answers a known e-mail with an image CAPTCHA.
        member_way = find_clickable(self.page, (
            r"^\s*(?:log ?in|sign ?in)\s+to\s+apply\s*$", r"^\s*apply\s+as\s+(?:a\s+)?member\s*$",
        ))
        if member_way is not None and not int(shape.get("password_count") or 0):
            return self.sign_in_via_page_link("bu portalda hesap kayıtlı (üye girişi)")
        # Ikano (Salesforce): Register form beside "Login -- Welcome back!
        # Please enter your email address." No password anywhere, so neither
        # rule above fired and Register was pressed into "You have registered
        # already" three times (2026-11-10).
        if re.search(r"welcome back|already registered|returning (?:user|candidate)", self._text()):
            return self.sign_in_via_page_link("bu portalda hesap kayıtlı (e-posta girişi)")
        if not int(shape.get("new_password_count") or 0) and not self._registration_form_visible():
            return False
        return self.sign_in_via_page_link("bu portalda hesap kayıtlı")

    def _registration_form_submit(self):
        try:
            candidates = self.page.locator(
                'form:has(input[autocomplete="new-password"]) button[type="submit"]:visible, '
                'form:has(input[autocomplete="new-password"]) input[type="submit"]:visible'
            )
            if candidates.count() == 1:
                return candidates.first
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_registration_form_submit")
        return None

    def _wait_for_registration_form(self, seconds: float = 5.0) -> bool:
        loops = max(1, int(seconds / 0.2))
        for _ in range(loops):
            if self._registration_form_visible():
                return True
            self.page.wait_for_timeout(200)
        return self._registration_form_visible()

    def handle_if_needed(self, click_and_wait: Callable | None = None) -> bool:
        self.registry.observe(str(self.page.url or ""))
        # No account is ever opened, or signed into, at a government identity
        # service: that is the person's own identity, not an employer's portal.
        from ..job_filters import federal_site
        if federal_site(str(self.page.url or "")):
            raise ManualCheckpoint("ABD devlet kimlik sitesi; hesap açılmaz", code="vendor_site", recoverable=False)
        if not self._looks_like_account_gate():
            return False
        # A PAGE THAT SENDS THE APPLICATION IS NOT AN ACCOUNT WALL. BNP's
        # Avature keeps its last step on the same Register URL; with no field
        # left to fill the gate looked for a registration form and stopped on
        # account_create_action_not_found beside "SUBMIT APPLICATION".
        try:
            from .action_words import application_send_alternation

            sends = application_send_alternation()
            final_page = bool(sends) and bool(self.page.evaluate(
                r"""(alt) => {
                  const rx = new RegExp('\\b(?:' + alt + ')\\b', 'i');
                  const plain = v => String(v || '').normalize('NFKD').replace(/[̀-ͯ]/g, '');
                  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
                  if ([...document.querySelectorAll('input[type=password]')].some(vis)) return false;
                  return [...document.querySelectorAll('button,input[type=submit],a,[role=button]')]
                    .some(e => vis(e) && rx.test(plain(e.innerText || e.value || e.getAttribute('aria-label'))));
                }""",
                sends,
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "account.final_page_probe")
            final_page = False
        if final_page:
            print("      -> sayfada başvuru gönderme düğmesi var; hesap kapısı değil")
            return False

        guest = find_clickable(self.page, self.GUEST_PATTERNS)
        if guest is not None:
            if click_and_wait is not None:
                click_and_wait(guest, "guest/manual application")
            else:
                safe_click(guest)
                self.page.wait_for_timeout(500)
            return True

        # AN AGREEMENT PAGE IS NOT A LOGIN. Taleo serves its Privacy Agreement
        # ("I Accept" / "I Decline") at accessmanagement/login.jsf; with no
        # login or registration box the gate gave up (Scripps).
        if self._accept_agreement_page(click_and_wait):
            return True

        auto_create = bool(self.config.get("runtime", "auto_create_mandatory_accounts", True))
        credentials = self._credentials()
        if not credentials.get("email") or not credentials.get("password"):
            raise ManualCheckpoint(
                "External ATS hesap bilgileri kullanılamıyor.",
                code="credentials_unavailable",
                recoverable=False,
            )

        # THE WHOLE GATE IS TWO STEPS.
        #
        # STEP 1 - LOG IN with the stored account. A visible login form is
        # answered directly; a passwordless wall is one step longer (e-mail,
        # Continue, then the password step behind it) and ends in the same
        # stored credential.
        tried_login = False
        # A PORTAL THAT ALREADY HOLDS THE ACCOUNT IS SIGNED INTO, NOT JOINED
        # (user, 2026-10-20: "hala register olmaya çalışıyor"). Workday's
        # "Apply Manually" lands on Create Account: DXC, Astreya, ArianeGroup
        # and HR Hub were registered again on every advert.
        if (self._registration_form_visible() and self.registry.known(str(self.page.url or ""))
                and not self._person_passed_captcha_here()):
            if self.sign_in_via_page_link("bu portalda hesap kayıtlı; kayıt yerine giriş"):
                return True
        # "I AM A NEW USER / I ALREADY HAVE A USER PROFILE -> LOG IN." Deutsche
        # Bahn (Avature) offers both doors; the new-user door registered again
        # and ended on "account already exists" (2026-11-10). The applicant
        # holds accounts on most portals with the stored password, so the
        # returning-user door is tried first, once per host.
        try:
            choice_text = self._text()
        except Exception:  # noqa: BLE001
            choice_text = ""
        host_now = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        tried_doors = getattr(self, "_returning_door_hosts", None)
        if not isinstance(tried_doors, set):
            tried_doors = self._returning_door_hosts = set()
        if (
            host_now not in tried_doors
            and not self._login_form_visible() and not self._registration_form_visible()
            and re.search(r"already have an? (?:user )?(?:profile|account)|returning (?:user|candidate)"
                          r"|bereits ein (?:benutzer)?(?:profil|konto)|existing (?:user|candidate)", choice_text)
            and re.search(r"new user|new candidate|first time|neuer? (?:benutzer|bewerber)", choice_text)
        ):
            tried_doors.add(host_now)
            if self.sign_in_via_page_link("mevcut kullanıcı kapısı; önce kayıtlı hesapla giriş"):
                return True
        # A SIGN-IN FORM THAT IS STILL LOADING IS NOT "NO FORM". Fujitsu's
        # SuccessFactors drew its email/password boxes a moment late; the gate
        # took "Don't have an account yet?", registered an existing e-mail and
        # stopped as an account loop (2026-11-17).
        for _ in range(8):
            if self._login_form_visible() or self._registration_form_visible():
                break
            self.page.wait_for_timeout(400)
        print(f"      [ACCOUNT] kapı: giriş formu={self._login_form_visible()} kayıt formu={self._registration_form_visible()}")
        if not self._registration_form_visible():
            if self._login_form_visible():
                tried_login = True
                if self._login_with_stored(credentials):
                    return True
                if self._verify_unverified_account() and self._login_with_stored(credentials):
                    return True
            elif self._continue_with_email(credentials):
                return True

        # STEP 1b - AN SSO-ONLY WALL IS SIGNED INTO WITH THE APPLICANT'S OWN
        # LinkedIn / Google session (user, 2026-10-20: "google hesabı açık onla
        # da girebilirsin"). Microsoft careers offers nothing else.
        if not self._registration_form_visible() and not self._login_form_visible():
            if self._sso_sign_in():
                return True

        # STEP 2 - NO ACCOUNT HERE, SO MAKE ONE.
        # ONE NEW ACCOUNT PER SITE PER JOB. Swift (Workday) was "created" five
        # times in a row: the sign-in never took (unverified, or an older
        # password), so every pass registered again. A second creation on the
        # same host is a wall, not progress.
        _host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        _created = getattr(self, "_created_hosts", None)
        if not isinstance(_created, set):
            _created = self._created_hosts = set()
        # The account's SECOND step is not a second account. UltiPro (Sherweb)
        # follows the e-mail + password page with "Almost there! Please
        # provide your name" and its own "Create account": no password box.
        try:
            _completion_step = not self.page.locator('input[type="password"]:visible').count()
        except Exception:  # noqa: BLE001
            _completion_step = False
        if _host and _host in _created and not _completion_step:
            # The second pass is where Workday shows why the first sign-in
            # failed: "Verify your account before you sign in".
            if self._verify_unverified_account(force=True):
                if self._login_form_visible() and self._login_with_stored(credentials):
                    return True
                if self._continue_with_email(credentials):
                    return True
            obs.event("account.create_loop", host=_host)
            # An older account with another password is the person's to reset
            # (F5, Vantage: "You may have entered the wrong email address or
            # password"); say so instead of a generic loop.
            try:
                said = str(self.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 5000)") or "")
            except Exception:  # noqa: BLE001
                said = ""
            if re.search(r"wrong (?:email address or )?password|incorrect password|might be locked|password (?:is )?(?:incorrect|wrong)"
                         r"|password errata|credenziali non valide|falsches passwort|contrase\u00f1a incorrecta|mot de passe incorrect", said, re.I):
                # Both of the applicant's passwords failed: the portal's own
                # "Forgot password" mail resets it to the stored one (the
                # applicant's instruction, 2026-11-10), then the applicant signs in.
                # Registration said the account exists: the database knows it.
                self.registry.record(str(self.page.url or ""), str(credentials.get("email") or ""), "exists")
                if self._reset_password(credentials):
                    return True
                raise ManualCheckpoint(
                    f"{_host}: bu e-postayla eski bir hesap var ve kayıtlı parola tutmuyor; parolayı sitede sen sıfırla.",
                    code="account_password_mismatch", recoverable=False,
                )
            # AN ACCOUNT NEVER ACTIVATED HAS NO PASSWORD YET. Zucchetti
            # (intervieweb) answers the sign-in with "the activation link has
            # expired", and its new link is a "choose your new password" mail:
            # the site's own reset finishes the account.
            if self._login_form_visible() and self._reset_password(credentials):
                self._leave_candidate_panel()
                return True
            raise ManualCheckpoint(
                "Hesap bu ilanda zaten açıldı ama giriş tutmuyor (e-posta doğrulaması ya da eski parola); döngü durduruldu.",
                code="account_wall_loop", recoverable=False,
            )
        # The failed login's own error dialog ("User not found. Please create
        # a profile", Salling/SAP) owns the page: the "Create here" link
        # behind it is inert until the dialog is closed.
        self._dismiss_auth_error_dialog(wait_seconds=4.0 if tried_login else 0.0)
        if not self._registration_form_visible():
            if not auto_create:
                raise ManualCheckpoint(
                    "Bu site hesap oluşturmayı zorunlu tutuyor.",
                    code="account_required",
                    recoverable=False,
                )
            # THE PRE-STEP ALREADY OPEN IS NOT OPENED AGAIN. Pressing "Create
            # an account" a second time reset Microsoft's pre-step and cleared
            # the Country the form engine had just chosen, every round.
            try:
                prestep_open = bool(self.page.evaluate("() => window.__eaaSignupPrestep === location.href"))
            except Exception:  # noqa: BLE001
                prestep_open = False
            if prestep_open and self._page_is_fillable_form(after_create=True):
                # HANDING OVER IS "NOT HANDLED". True made the gate restart the
                # step, so the form engine never ran: BNP's Avature keeps every
                # step on one Register URL and the salary page looped unanswered.
                print("      -> kayıt ön adımı zaten açık; form motoruna devrediliyor")
                return False
            if not self._open_registration_form(credentials, click_and_wait):
                if self._page_is_fillable_form(after_create=True):
                    try:
                        self.page.evaluate("() => { window.__eaaSignupPrestep = location.href; }")
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "account.prestep_mark")
                    print("      -> hesap adımı bitti; sayfa form motoruna devrediliyor")
                    obs.event("account.handed_to_form_engine", url=str(self.page.url)[:200])
                    return True
                raise ManualCheckpoint(
                    "Giriş yapılamadı ve kayıt formu açılamadı.",
                    code="account_create_action_not_found",
                    recoverable=True,
                )

        if not self._registration_form_visible():
            return False

        # Bounded registration repair: fill -> submit -> if validation keeps the
        # same form open, fill/consent once more and submit one final time.
        questions_answered = False
        for attempt in range(3):
            self._fill_registration(credentials)

            # Never press Create Account while live required controls are still
            # blank/invalid. This catches Workday Email/Privacy before server
            # validation and repairs the actual semantic field instead of blindly
            # repeating the same selectors.
            issues = self._registration_required_issues()
            # THE EMPLOYER'S QUESTIONS ARE NOT ACCOUNT FIELDS.
            #
            # Capgemini's SuccessFactors registration asks Country of
            # Residence, legal right to work, prior employment and two
            # consents through its own picklists, below the credentials.
            # Refilling identity fields cannot answer them: every run since
            # 2026-09-11 repaired "Country of Residence, Are you legally
            # entitled..." twice and stopped for a human. Once identity is in,
            # the form engine answers what is left, then the gate re-reads.
            if issues and self.question_filler is not None and not questions_answered:
                questions_answered = True
                print(
                    "      [ACCOUNT-GATE] kayıt formundaki sorular form motoruna "
                    "cevaplatılıyor: " + ", ".join(issues[:6])
                )
                obs.event("account.questions_to_form_engine", issues=[str(x)[:80] for x in issues[:8]])
                self.question_filler()
                issues = self._registration_required_issues()
            if issues:
                if attempt < 2:
                    print("      [ACCOUNT-GATE] repairing required registration fields: " + ", ".join(issues[:6]))
                    self.page.wait_for_timeout(120)
                    continue
                unofferable = self._required_value_not_on_offer()
                if unofferable:
                    # The applicant's own answer is not among the options: a
                    # German SuccessFactors tenant's residence list held 246
                    # countries and no Türkiye at all. No amount of retrying
                    # or asking produces one, and the engine correctly refuses
                    # to pick Turkmenistan for it -- so the honest outcome is
                    # that this employer's account cannot be created, not a
                    # manual prompt that returns every twenty seconds.
                    obs.event(
                        "account.value_not_offered",
                        level="WARNING",
                        field=str(unofferable[0])[:120],
                        wanted=str(unofferable[1])[:120],
                    )
                    # Every advert of this employer would fill the same form
                    # into the same refusal: the portal is recorded.
                    self.registry.record(self.page.url, str(credentials.get("email") or ""), "no_account_possible")
                    raise ManualCheckpoint(
                        f"Kayıt formu profil değerini sunmuyor: {unofferable[0]} "
                        f"= {unofferable[1]}; bu işveren için hesap açılamaz.",
                        code="account_value_not_offered",
                        recoverable=False,
                    )
                raise ManualCheckpoint(
                    "Hesap kayıt formunda doldurulamayan zorunlu alanlar: "
                    + ", ".join(issues[:8]),
                    code="account_registration_required_fields",
                    recoverable=True,
                )

            # ACCOUNT-RECOVERY QUESTIONS ARE SECRETS, NOT PROFILE FACTS.
            # Dayforce follows "Create Your Account" with "Security Questions"
            # (pick three, answer each). No record holds those answers and an
            # invented one is a credential nobody can recall later.
            if re.search(r"\bsecurity questions?\b|\bsicherheitsfragen?\b|\bquestions? de s[eé]curit[eé]\b",
                         self._text()) and not int(self._form_shape().get("password_count") or 0):
                obs.event("account.security_questions", url=str(self.page.url)[:200])
                raise ManualCheckpoint(
                    "Hesap kurtarma güvenlik soruları istiyor; cevaplar kayıtlı değil, uydurulmaz.",
                    code="account_security_questions",
                    recoverable=False,
                )
            # A POLICY DIALOG OVER THE ACCOUNT FORM owns the page: Ørsted's
            # SuccessFactors opens "Please confirm that you have read the
            # policy" there, and Create Account behind it was never found
            # (account_create_action_not_found, 2026-11-28). Answered first.
            try:
                from .ats.flow.action import _close_notice_modal

                _close_notice_modal(self)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "account.policy_dialog")
            submit = find_clickable(self.page, self.SUBMIT_CREATE_PATTERNS, prefer_bottom=True)
            if submit is None:
                # The form's own submit, whatever it says ("Continue" on
                # Auth0): the button that posts the form holding new-password.
                submit = self._registration_form_submit()
            if submit is None:
                # AN ICON IS A BUTTON TOO. Taleo's registration step goes on
                # with a bare arrow (aria-label "next"); no create word, no
                # visible form submit. The filled form's own way forward is
                # chosen by structure, as on every other step.
                try:
                    from .probe.form_action import find_form_action

                    submit, label, _scan = find_form_action(self.page)
                    if submit is not None:
                        print(f"      [ACCOUNT-GATE] kayıt formunun ileri düğmesi yapıdan bulundu: {label or '?'}")
                        obs.event("account.create_action_structural", label=str(label)[:60])
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "account.create_action_structural")
                    submit = None
            if submit is None:
                raise ManualCheckpoint(
                    "Hesap formu dolduruldu ancak Create/Register butonu bulunamadı.",
                    code="account_create_action_not_found",
                    recoverable=True,
                )

            # A BOT CHECK ON THE ACCOUNT FORM IS THE PERSON'S. E.S. Fox's
            # SuccessFactors registration carries reCAPTCHA: Create Account was
            # pressed three times into "Please confirm that you are not a
            # robot" and the job ended as a validation failure.
            if _active_captcha_dom(self.page) and not _captcha_solution_present(self.page):
                obs.event("account.registration_captcha", url=str(self.page.url)[:200])
                raise ManualCheckpoint(
                    "Hesap kayıt formunda CAPTCHA var; form dolu, CAPTCHA + Create Account sende.",
                    code="account_captcha",
                    recoverable=False,
                )
            # The mail that finishes this account is sent by THIS click, so the
            # mailbox is only ever read for something newer than it.
            created_at = self._account_created_at = time.time()
            safe_click(submit, timeout=6_000)
            self.page.wait_for_timeout(900)
            post = self._text()
            # THE SITE'S ANSWER CAN TAKE SECONDS. SuccessFactors (Fujitsu) drew
            # "Email already exists" after the 900ms read; the account was
            # recorded as created and the job stopped on a verification mail
            # that never comes (2026-11-17).
            for _ in range(8):
                if self.says_account_exists() \
                        or any(marker in post for marker in self.EMAIL_VERIFY_MARKERS):
                    break
                self.page.wait_for_timeout(400)
                post = self._text()

            # Create-first ATS flows (notably Workday) may reveal that this
            # email already owns an account only AFTER submit. Treat that as a
            # state transition, not a registration failure: switch to Sign In
            # and reuse the same configured credentials.
            if self.says_account_exists():
                # Next advert on this portal signs in before any form is filled.
                self.registry.record(self.page.url, str(credentials.get("email") or ""), "exists")
                sign_in = find_clickable(self.page, self.LOGIN_PATTERNS, prefer_bottom=True)
                if sign_in is not None:
                    safe_click(sign_in, timeout=5_000)
                    self.page.wait_for_timeout(500)
                    if self._login_form_visible() and self._login_with_stored(credentials):
                        return True

            # REFUSED UNTIL THE ADDRESS IS VERIFIED: no account exists yet and no
            # link was mailed; the form's own Verify asks for a code (Darwinbox).
            if self._verify_link_in_email_box() is not None and self.resolve_email_verification():
                return True
            if any(marker in post for marker in self.EMAIL_VERIFY_MARKERS):
                # The account exists; the only thing missing is the click on
                # the link it just mailed. Fetch it and open it here.
                if self._open_mailed_verification_link(created_at):
                    return True
                self.vault.mark_status(self.page.url, "verification_required")
                self.registry.record(self.page.url, str(credentials.get("email") or ""), "created")
                manual_continue = str(
                    self.config.get("runtime", "account_verification_mode", "manual_continue")
                ).casefold() == "manual_continue"
                raise ManualCheckpoint(
                    "Hesap oluşturuldu; e-posta doğrulaması gerekiyor. "
                    "Doğrulamayı tarayıcı/e-posta üzerinden manuel tamamlayıp ENTER ile devam edebilirsin.",
                    code="account_email_verification",
                    recoverable=manual_continue,
                )

            if not self._registration_form_visible():
                self.vault.mark_status(self.page.url, "created")
                self.registry.record(self.page.url, str(credentials.get("email") or ""), "created")
                # The account exists now: the earlier failed sign-in no longer
                # counts (Workday returns to Sign In after Create Account).
                getattr(self, "_login_attempted_hosts", set()).discard(
                    (urlsplit(str(self.page.url or "")).hostname or "").casefold())
                print("      -> hesap oluşturuldu; aynı parola ile giriş yapılıyor")
                self.__dict__.setdefault("_created_hosts", set()).add(
                    (urlsplit(str(self.page.url or "")).hostname or "").casefold())
                # Some SuccessFactors tenants return to Sign In after creation.
                if self._login_form_visible():
                    if self._login_with_stored(credentials):
                        return True
                return True

            if attempt < 2:
                self.page.wait_for_timeout(200)
                continue

        errors = ""
        try:
            errors = normalize_text(self.page.evaluate(
                deep_script(r"""
                () => [...__EAA.deepQueryAll(
                  '[role="alert"],[class*="error" i],[class*="invalid" i],.errorMessage'
                )].filter(el=>{
                  const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                  return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';
                }).map(el=>el.innerText||el.textContent||'').join(' | ').slice(0,1800)
                """)
            ) or "")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "handle_if_needed")
        raise ManualCheckpoint(
            "Hesap kayıt formu doğrulamayı geçemedi"
            + (f": {errors[:500]}" if errors else "."),
            code="account_registration_validation",
            recoverable=True,
        )
