"""What is on screen right now, read once per step.

WHY THIS EXISTS.

The run loop used to compute its picture of the page inline, in pieces, in the
middle of the control flow: a structural probe here, a mixed-surface probe two
screens later, a raw locator count inside a hydration wait, a starter scan at
the top and a different starter scan four hundred lines down.  Each of those
was a separate pass over a live DOM that could change between them, and no two
readers agreed on what "the page" was.

One observation per step, one object, one place to ask "what am I looking at".
Phases read it; they do not re-derive it.  When a phase changes the page it
says so, the step restarts, and a fresh observation is taken -- which is the
only honest way to work a DOM that re-renders under you.

Nothing here clicks, waits or repairs.  Observation only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from ...probe import (
    control_census,
    mixed_application_surface,
    scan_application_starters,
)

#: An address that says the page IS the authentication step, not a page that
#: merely links to one. Kept to path segments: a job URL with "login" inside a
#: query string is still a job URL.
_AUTH_URL_RX = re.compile(
    r"/(?:auth|authentication|authenticate|login|log-in|signin|sign-in|signup|sign-up|"
    r"register|registration|account/(?:login|signin|register)|sso|oauth|"
    r"anmelden|registrieren|connexion|inloggen)(?:[/?#]|$)",
    re.I,
)


#: A HOST that is the sign-in service itself (passport.amazon.jobs,
#: login.<x>, auth.<x>): its e-mail step has its own "Continue".
_AUTH_HOST_RX = re.compile(
    # "atoz-login.amazon.work" (Amazon's applicant sign-in, 2026-12-20).
    r"^(?:https?://)?(?:[a-z0-9]+-)?(?:passport|login|signin|auth|sso|identity|account|accounts)\.", re.I,
)


def is_account_wall(census: dict[str, Any], url: str, mixed_surface: bool) -> bool:
    """Is this surface an account wall rather than an application?

    One owner for the rule, because two callers need it from different places:
    the flow state below, and the supervisor's target check, which must stop
    refusing "Sign up" as a decoy on the one page where it is the way in.
    """
    if mixed_surface:
        return False
    passwords = int(census.get("password_count") or 0)
    account_words = bool(census.get("account_words"))
    if passwords > 0 and account_words:
        return True
    # A STEP WITH NO QUESTION AND ONE WAY FORWARD ASKS FOR NO SIGN-IN. Avature's
    # wizard keeps /Register in the address on "Personal information", which can
    # be empty but for its Continue; the header's Login made it a wall (Kyndryl).
    if (
        passwords == 0
        and int(census.get("field_count") or 0) == 0
        and int(census.get("file_count") or 0) == 0
        and int(census.get("sso_actions") or 0) == 0
        and int(census.get("transition_actions") or 0) == 1
    ):
        return False
    if census.get("auth_only"):
        return True
    auth_address = bool(_AUTH_URL_RX.search(str(url or "")) or _AUTH_HOST_RX.search(str(url or "")))
    authentication_surface = (
        auth_address
        or int(census.get("sso_actions") or 0) > 0
        or passwords > 0
    )
    # MEASURED ON THE LIVE WALL: an e-mail box is a STRONG application marker,
    # because on every other page it is one. Requiring zero strong markers here
    # made the emagine wall - 1 field, 4 provider buttons, no form - read as an
    # application surface and the gate stayed shut.
    #
    # What no ATS application has is this shape: at most a couple of controls,
    # nothing to upload, and no control that carries the form forward.
    no_application_here = (
        int(census.get("file_count") or 0) == 0
        and int(census.get("field_count") or 0) <= 3
        # The sign-in address's own e-mail step carries one "Continue"
        # (Amazon passport: 29 AWS jobs read as "no apply button", 2026-10-25).
        and int(census.get("transition_actions") or 0) <= (1 if auth_address else 0)
    )
    # THE E-MAIL STEP OF A SIGN-IN ADDRESS NEEDS NO ACCOUNT WORD. iCIMS'
    # /login page shows "Enter Your Information": one "Home Email" box and
    # "Next", nothing else -- read as no wall, eight NSC Global/GitHub/Orange
    # jobs ended on application_entry_not_found (2026-11-04..06).
    email_step = (
        bool(_AUTH_URL_RX.search(str(url or "")))
        and int(census.get("field_count") or 0) == 1
        and passwords == 0
        and int(census.get("file_count") or 0) == 0
        and int(census.get("transition_actions") or 0) <= 1
    )
    return (authentication_surface and account_words and no_application_here) or email_step


@dataclass
class PageState:
    """One step's reading of the live application surface."""

    #: 1-based step number within this application.
    step: int
    #: The URL at observation time.
    url: str

    # ---- structural census, deep DOM (see probe/census.py) ----------------
    fields: int = 0
    markers: int = 0
    strong_markers: int = 0
    files: int = 0
    passwords: int = 0
    transitions: int = 0
    shadow_fields: int = 0
    account_words: bool = False
    auth_only: bool = False
    mixed_surface: bool = False
    #: The open modal that owns the page, by its own name; "" when none.
    #: Every count above was taken inside it (probe/census.py).
    dialog: str = ""

    # ---- facts the run loop carries across steps -------------------------
    #: An entry action was clicked for this step.
    starter_clicked: bool = False
    #: A qualified application form has been processed at least once.
    form_started: bool = False
    #: A final Submit has already been attempted.
    submitted_once: bool = False

    #: Provider buttons ("Continue with Google") on the current surface.
    sso_actions: int = 0

    #: Set by the phase that owns the page once AI has classified it.
    supervisor: dict[str, Any] = field(default_factory=dict)

    #: The adapter, for the lazy scans below. Never used to mutate the page.
    _adapter: Any = None

    # ------------------------------------------------------------------
    # Verdicts
    # ------------------------------------------------------------------

    @property
    def auth_url(self) -> bool:
        return bool(_AUTH_URL_RX.search(str(self.url or "")) or _AUTH_HOST_RX.search(str(self.url or "")))
        return bool(_AUTH_URL_RX.search(str(self.url or "")))

    @property
    def account_gate(self) -> bool:
        """An account wall, with or without a password box on it.

        A password box on a page that also shows resume, address or salary is a
        combined registration+application surface (SuccessFactors does this),
        and handing the whole page to AccountFlow there loses the application.

        THE PASSWORD BOX WAS NEVER THE DEFINITION.

        Modern portals authenticate without one on the first screen: emagine
        answers Apply with Google / Microsoft SSO / LinkedIn buttons, an e-mail
        field and a Sign up link. Requiring `passwords > 0` made that page "not
        a gate", so AccountFlow was never asked, the supervisor's correct
        answer ("Sign up") was refused as a decoy, and the run stopped with the
        way in visible on screen.

        What actually distinguishes a wall from a careers page with a Sign in
        link in its header is the rest of the page: a wall has no application
        on it. Both halves are required here, which is why a header link on a
        page full of application controls still is not a gate.
        """
        return is_account_wall(
            {
                "password_count": self.passwords,
                "account_words": self.account_words,
                "sso_actions": self.sso_actions,
                "auth_only": self.auth_only,
                "strong_application_markers": self.strong_markers,
                "file_count": self.files,
                "field_count": self.fields,
            },
            self.url,
            self.mixed_surface,
        )

    @property
    def form_is_ready(self) -> bool:
        """Is there enough structural proof to fill this page without asking AI?

        Deliberately strict about WHAT counts as proof and deliberately cheap:
        this decides whether a network page-classification request is needed at
        all, and on a healthy form it must not be.
        """
        if self.account_gate:
            return False
        # AN UPLOAD DIALOG IS THE APPLICATION'S FIRST STEP.
        #
        # reteinformaticalavoro answers "Candidati Subito" with a modal that
        # asks for one thing, the CV, through a transparent file input laid
        # over its "Carica il tuo Cv" button; the site parses the file and
        # only then shows the form. One control is under the two-control
        # floor below, which exists for landing pages -- so the classifier
        # was asked, was shown the advert behind the modal, and answered
        # click_apply. A dialog the entry opened that asks for a document is
        # the form, and documents go first.
        if self.dialog and self.files >= 1 and (
            self.starter_clicked or self.form_started or self.step > 1
        ):
            return True
        # A LATER STEP OF AN APPLICATION WE ARE ALREADY IN.
        #
        # join.com and HeyJobs ask one thing per page -- a cover letter, a start
        # date, one Ja/Nein -- and every such step was sent to the page
        # classifier, 1-13 s and a model call each, to be told
        # "application_form, run_form" again. Our own Next brought us here and
        # nothing has been submitted: the question on screen is the form.
        if self.step > 1 and self.form_started and not self.submitted_once and self.fields >= 1:
            return True
        if self.fields < 2:
            return False
        if self.strong_markers >= 1 or self.files >= 1:
            return True
        # A later step can hold only custom questions, with no name/e-mail/CV
        # semantics of its own. Two application-shaped controls, or three
        # controls beside a real Next/Submit, is local proof enough -- but only
        # after step 1, where the same shape is what a landing page looks like.
        if self.step > 1 and self.markers >= 2:
            return True
        return self.step > 1 and self.fields >= 3 and self.transitions >= 1

    @property
    def why(self) -> str:
        """One line for the log: what the page looked like and what it decided."""
        return (
            f"fields={self.fields} strong={self.strong_markers} "
            f"markers={self.markers} files={self.files} "
            f"transitions={self.transitions} shadow={self.shadow_fields} "
            f"sso={self.sso_actions} dialog={self.dialog[:40] or '-'} "
            f"account_gate={self.account_gate} form_ready={self.form_is_ready}"
        )

    # ------------------------------------------------------------------
    # Lazy scans
    # ------------------------------------------------------------------
    #
    # These cost a DOM pass and write a temporary attribute, so they are paid
    # for only by the phases that actually need them -- the entry phase asks,
    # a healthy form step never does.

    @cached_property
    def entry_scan(self) -> list[dict[str, Any]]:
        """Every apply-shaped control on the page, ranked, with its verdict."""
        if self._adapter is None:
            return []
        return scan_application_starters(self._adapter.page)

    @property
    def refused_entries(self) -> list[dict[str, Any]]:
        """Apply-shaped controls that must not be pressed, and why."""
        return [row for row in self.entry_scan if row["refused"]]


def observe(
    adapter: Any,
    *,
    step: int,
    starter_clicked: bool = False,
    form_started: bool = False,
    submitted_once: bool = False,
) -> PageState:
    """Read the live page once.  Never raises: a blind step is not a dead run."""
    census = control_census(adapter.page)
    return PageState(
        step=int(step),
        url=str(getattr(adapter.page, "url", "") or ""),
        fields=int(census["field_count"]),
        markers=int(census["application_markers"]),
        strong_markers=int(census["strong_application_markers"]),
        files=int(census["file_count"]),
        passwords=int(census["password_count"]),
        transitions=int(census["transition_actions"]),
        shadow_fields=int(census["shadow_fields"]),
        account_words=bool(census["account_words"]),
        sso_actions=int(census["sso_actions"]),
        auth_only=bool(census.get("auth_only")),
        dialog=str(census.get("dialog") or ""),
        mixed_surface=mixed_application_surface(adapter.page),
        starter_clicked=bool(starter_clicked),
        form_started=bool(form_started),
        submitted_once=bool(submitted_once),
        _adapter=adapter,
    )
