from __future__ import annotations


class ApplicationError(RuntimeError):
    """Base error for recoverable application workflow failures."""


class SkipCurrentJob(ApplicationError):
    """Stop the current application and continue with the next job."""


class ApplicationTimeout(SkipCurrentJob):
    """The current application made no progress within the configured timeout."""


class HotSkip(BaseException):
    """Immediate user skip that must bypass ordinary recovery handlers.

    This deliberately inherits from BaseException: field/site recovery catches
    Exception broadly, while the hotkey must unwind the active Playwright call
    to the explicit job-level cleanup boundary.
    """


class RegistrationPassRequested(HotSkip):
    """R was pressed while a job was being filled: the ticked CAPTCHAs expire
    in two minutes, so this job steps aside and is run again after the pass."""

    kind = "registration_pass"


class ManualResumeRestart(BaseException):
    """The operator resumed a manual pause: drop this adapter run, read anew.

    A BaseException for the same reason as ``HotSkip``: the resume lands at a
    cancellation checkpoint in the middle of a phase, and every broad
    ``except Exception`` between there and the job loop would otherwise keep
    the phase going with locals taken from a page the operator has since
    changed, advanced or closed.

    ``page`` is the tab the application now lives in (None: it was closed and
    no successor was found); ``advanced`` says the operator moved it on.
    """

    def __init__(self, page=None, advanced: bool = False) -> None:
        super().__init__("manual resume")
        self.page = page
        self.advanced = advanced


class UnsupportedSite(SkipCurrentJob):
    """The external site is not supported safely enough to continue."""


class LocationBlocked(SkipCurrentJob):
    """The employer refuses applications from the applicant's location.

    A skip, not a checkpoint: there is no field to fill and no human action
    that can open the page from here, so the job is dropped for good and its
    LinkedIn card is dismissed.
    """

    def __init__(self, message: str, *, phrase: str = "", kind: str = "explicit") -> None:
        super().__init__(message)
        self.phrase = phrase
        self.kind = kind


class LinkedInDiscoveryError(ApplicationError):
    """LinkedIn search results could not be read reliably.

    This is deliberately not treated as "the list is finished". Silently
    paginating when the left list cannot be parsed can skip every job.
    """


class ManualCheckpoint(ApplicationError):
    """Human action is required before automation can continue."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "manual_required",
        recoverable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.recoverable = recoverable
