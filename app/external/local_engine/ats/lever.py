from __future__ import annotations

import re

from .generic import GenericAdapter


class LeverAdapter(GenericAdapter):
    name = "lever"
    success_patterns = re.compile(
        r"thanks for applying|application submitted|your application has been submitted",
        re.I,
    )
