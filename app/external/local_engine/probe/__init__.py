"""Structural probes that read the composed tree, not just the light tree.

One question per module:

* :mod:`deep_dom`   - run a script with the shared shadow-piercing prelude
* :mod:`selectors`  - the selector strings and marker regexes everyone shares
* :mod:`census`     - how many application controls are on this surface
* :mod:`surface`    - is a form open / mixed with registration / already owned
* :mod:`starter`    - which control opens an application, and which must not
* :mod:`form_action` - which control moves the FILLED form forward, by structure
* :mod:`lazy_regions` - load the frames that wait to be scrolled to (Teamtailor)
* :mod:`text`       - what the page actually says, shadow roots included

Import the function, not the module, at the call site.  These are pure
functions over a Playwright page: they can be exercised against a saved page
without constructing an ATS adapter.
"""

from __future__ import annotations

from .census import EMPTY_CENSUS, control_census
from .deep_dom import deep_script, eval_deep, iter_scopes, live_scopes, prelude
from .starter import (
    MIN_STARTER_SCORE,
    find_application_starter,
    refuse_reason,
    scan_application_starters,
)
from .surface import (
    application_form_open,
    mixed_application_surface,
    starter_inside_active_form,
)
from .text import deep_page_text

__all__ = [
    "EMPTY_CENSUS",
    "MIN_STARTER_SCORE",
    "application_form_open",
    "control_census",
    "deep_page_text",
    "deep_script",
    "eval_deep",
    "find_application_starter",
    "iter_scopes",
    "mixed_application_surface",
    "prelude",
    "refuse_reason",
    "scan_application_starters",
    "starter_inside_active_form",
]
