from __future__ import annotations

import re

from .generic import GenericAdapter


class GreenhouseAdapter(GenericAdapter):
    name = "greenhouse"
    success_patterns = re.compile(
        r"thank you for applying|application has been submitted|we have received your application",
        re.I,
    )
