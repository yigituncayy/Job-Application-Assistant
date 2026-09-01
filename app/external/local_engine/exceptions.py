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


class UnsupportedSite(SkipCurrentJob):
    """The external site is not supported safely enough to continue."""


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
