"""Everything one application run carries between phases and across steps.

These were local variables inside a 1072-line ``run()``.  As locals they were
invisible: whether ``form_started`` had been set, and by which branch, could
only be answered by reading the whole function, and a phase that wanted to know
had to be physically inside it.

Named here, the data flow between phases is something you can look at.  Fields
are grouped by lifetime, because that is the property that actually matters
when reasoning about them: a per-step field is meaningless once the page has
re-rendered, and treating one as if it survived is how stale locators get
clicked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar

from .state import PageState, observe


@dataclass
class ApplicationRun:
    """One application, from the first landing page to a terminal result."""

    adapter: Any
    max_steps: int

    #: Extra steps a manual takeover buys, and how many takeovers still buy
    #: them.  Bounded on purpose: a rescue is worth more steps, but a page the
    #: operator keeps re-rescuing is not an application that is going to end.
    MANUAL_STEP_GRANT: ClassVar[int] = 12
    MAX_MANUAL_STEP_GRANTS: ClassVar[int] = 4

    # ---- lifetime: the whole application ---------------------------------
    #: A qualified application form has been processed at least once. Nothing
    #: may press a final Submit before this is true.
    form_started: bool = False
    #: A final Submit has been attempted. Changes what a bare page means: an
    #: actionless page after a submit is a candidate confirmation, not a dead
    #: end.
    submitted_once: bool = False
    #: The last URL that was NOT a standalone privacy/terms document, to
    #: return to when a click leaks into one.
    safe_url: str = ""
    #: The proactive resume-widget crawl is worth doing once per application.
    resume_probe_done: bool = False
    #: How many times the operator took the browser over and gave it back.
    manual_resumes: int = 0
    #: The submit gate's refills, and the blockers it last refilled for. A
    #: blocker set that survives its own refill is not a late-revealed field.
    submit_gate_refills: int = 0
    submit_gate_issues: tuple[str, ...] = ()
    #: URLs already given a window to mount a late-loading form.
    entry_hydration_waited: set[str] = field(default_factory=set)

    # ---- lifetime: one step ----------------------------------------------
    step: int = 0
    state: PageState | None = None
    #: An entry action was clicked during THIS step.
    starter_clicked: bool = False
    #: The page classification in force for this step, from AI or asserted
    #: deterministically when the structure already proves it.
    supervisor: dict[str, Any] = field(default_factory=dict)
    #: The field queue this step started from, and the answer-bearing subset.
    fields_before: list[Any] = field(default_factory=list)
    substantive_before: list[Any] = field(default_factory=list)
    #: This step's page held a real form, by structure or by classification.
    qualified_form: bool = False
    #: The coverage/pre-flight audit for this step's DOM state, reused rather
    #: than re-requested at the submit gate.
    preflight: dict[str, Any] = field(default_factory=dict)
    #: The same audit, as the submit gate sees it. Deliberately the SAME
    #: analysis: asking a second provider to re-judge an identical DOM is a
    #: request spent to be told what we already know.
    final_audit: dict[str, Any] = field(default_factory=dict)
    #: The control this step will press. Valid only until it is pressed: the
    #: click re-renders the page and every locator taken before it is stale.
    action: Any = None
    #: The label on that control, and whether pressing it ENDS the application.
    action_label: str = ""
    submit_like: bool = False

    # ------------------------------------------------------------------

    @property
    def page(self) -> Any:
        return self.adapter.page

    @property
    def page_type(self) -> str:
        return str(self.supervisor.get("page_type") or "").casefold()

    @property
    def next_action(self) -> str:
        return str(self.supervisor.get("next_action") or "").casefold()

    @property
    def supervisor_says_form(self) -> bool:
        """Did the page classifier call this an application form?

        A hint, never proof. It opens the form phase; it never authorises a
        submit, and it never overrides a deterministic security or coverage
        gate.
        """
        return self.page_type in {
            "application_form", "multistep_form", "validation_error",
        } or self.next_action in {"run_form", "fix_validation"}

    @property
    def form_is_open(self) -> bool:
        """Structural proof, or the classifier's word for it."""
        return bool(self.state and self.state.form_is_ready) or self.supervisor_says_form

    @property
    def ai_blocked(self) -> bool:
        """Did the audit name a CONCRETE blocker, rather than merely fail?

        A provider outage or an exhausted budget must never strand a form that
        the live DOM says is complete, so only a named blocker counts.
        """
        return bool(
            str(self.final_audit.get("status") or "").casefold() == "fix"
            and (
                self.final_audit.get("blockers")
                or self.final_audit.get("failed_repairs")
            )
        )

    @property
    def ai_may_submit(self) -> bool:
        """AI gets click authority over the final action only on a clean form."""
        return self.form_started and not self.ai_blocked

    def classify_as_form(self, reason: str) -> None:
        """Override the page classification, on evidence stronger than AI.

        Two things outrank the classifier and both are deterministic: a click
        that demonstrably revealed live controls, and the widget/token check
        that proves a "security" label was stale copy rather than a challenge.

        Written into `supervisor` rather than into a local, so every later
        phase asks the same object and gets the same answer. When these were
        loop locals, a phase that had been moved out of the loop could not see
        the override at all.
        """
        self.supervisor["page_type"] = "application_form"
        self.supervisor["next_action"] = "run_form"
        self.supervisor["reclassified"] = reason

    def note_manual_resume(self) -> None:
        """The operator edited this page by hand and handed it back.

        Called from the adapter's cancellation checkpoint, so it can land in
        the middle of a phase.  Everything it clears is something that was
        decided about a page that no longer exists: the classification, the
        coverage audit the submit gate was going to reuse, and the control
        this step was about to press -- a locator taken before a human touched
        the DOM.

        The step budget is extended as well.  Being stuck is what makes a
        person reach for the pause key, and being stuck costs steps: without
        this, a rescued application could run out of its 30 steps a few steps
        after the rescue and be filed as "adım sınırına ulaştı".
        """
        self.manual_resumes += 1
        self.supervisor = {}
        self.preflight = {}
        self.final_audit = {}
        self.action = None
        self.action_label = ""
        self.submit_like = False
        self.submit_gate_refills = 0
        self.submit_gate_issues = ()
        if self.manual_resumes <= self.MAX_MANUAL_STEP_GRANTS:
            self.max_steps += self.MANUAL_STEP_GRANT
        print(
            f"      [MANUAL-RESUME] sayfa sınıflandırması ve gönderim denetimi "
            f"iptal edildi; adım bütçesi {self.max_steps}"
        )

    def begin_step(self, step: int) -> PageState:
        """Start a step: clear what belonged to the last one, read the page."""
        self.step = step
        self.starter_clicked = False
        self.supervisor = {}
        self.fields_before = []
        self.substantive_before = []
        self.qualified_form = False
        self.preflight = {}
        self.final_audit = {}
        self.action = None
        self.action_label = ''
        self.submit_like = False
        return self.reobserve()

    def reobserve(self) -> PageState:
        """Take a fresh reading. Call this after anything that changed the page."""
        self.state = observe(
            self.adapter,
            step=self.step,
            starter_clicked=self.starter_clicked,
            form_started=self.form_started,
            submitted_once=self.submitted_once,
        )
        return self.state
