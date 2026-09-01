from __future__ import annotations

import re

from .generic import GenericAdapter
from ..models import SubmissionResult


class WorkdayAdapter(GenericAdapter):
    name = "workday"
    success_patterns = re.compile(
        r"application submitted|thank you for applying|your application has been received|"
        r"vielen dank .* bewerbung|bewerbung .* eingegangen|"
        r"merci pour votre candidature|grazie per .*candidatura",
        re.I,
    )

    def run(self) -> SubmissionResult:
        # Workday account/sign-in screens are now handled by the shared
        # AccountFlowManager in GenericAdapter.  This keeps credential/account
        # behavior consistent across Workday and custom ATS sites instead of
        # maintaining a Workday-only manual checkpoint.
        return super().run()
