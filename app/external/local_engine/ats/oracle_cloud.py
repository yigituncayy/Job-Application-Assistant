from __future__ import annotations

import re

from .generic import GenericAdapter


class OracleCloudAdapter(GenericAdapter):
    """Oracle Recruiting Cloud / Candidate Experience adapter.

    Oracle renders one long application as independently re-rendering sections
    (contact, address, history, questions and e-signature).  The generic
    verified state machine is intentionally retained; a distinct ATS identity
    keeps host-scoped receipts/learning and future section rules isolated from
    unrelated generic career sites.
    """

    name = "oracle_cloud"
    success_patterns = re.compile(
        r"thank you for applying|application (?:has been )?submitted|"
        r"application received|we received your application|"
        r"your application is complete",
        re.I,
    )
