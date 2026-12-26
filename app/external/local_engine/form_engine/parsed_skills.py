"""Skills a site read out of the CV by itself.

ADP's "My Skills" page turns the CV into dozens of tags and asks the applicant
to "remove any skills that don't apply": beside Docker and VLAN it listed "Stop
Payments", "Prepare Budgets" and "Open VMS" (2026-12-27). A tag stays only when
the applicant's own record says it.
"""

from __future__ import annotations

import re
from typing import Any

from .... import obs

# Words the site adds to a real skill ("DNS Server", "Python Scripting").
_FILLER = frozenset(
    "technologies technology server servers scripting scripts script administration environments environment "
    "product products applications application connectivity provisioning professional language maintenance guidelines microsoft ssl the and".split()
)
_TAGS = "cx-workflow-skill-tags sdf-tag"


def _words(text: str) -> list[str]:
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9+#]+", text.lower())]


def on_record(skill: str, record: str) -> bool:
    """The skill's own words stand together, in this order, in the record."""
    own = _words(" ".join(w for w in re.findall(r"[a-z0-9+#]+", skill.lower()) if w not in _FILLER and not w.isdigit()))
    if not own:
        return True  # nothing but filler: says nothing, claims nothing
    said = " " + " ".join(_words(record.replace("_", " "))) + " "
    return f" {' '.join(own)} " in said or (len(own) > 1 and f" {''.join(own)} " in said)


def drop_unrecorded_tags(engine: Any, record: str) -> int:
    page = engine.page
    try:
        tags = page.locator(_TAGS)
        if not tags.count():
            return 0
        names = [" ".join(t.split()) for t in tags.all_inner_texts()]
        if not any(names):  # the text is in the tag's own shadow root
            names = [" ".join(str(tags.nth(i).evaluate(
                "el => window.__EAA?.deepTextOf ? window.__EAA.deepTextOf(el, 120) : (el.shadowRoot?.textContent || '')"
            ) or "").split()) for i in range(tags.count())]
        names = [re.sub(r"(?i)\s*(?:[×✕]|\bremove\b|\bdelete\b)\s*$", "", n) for n in names]
        wrong = [n for n in dict.fromkeys(names) if n and not on_record(n, record)]
        if len(wrong) * 2 > len(names):
            # Most of a CV being untrue means the tags were misread, not the CV.
            obs.event("skills.unrecorded_kept", wanted=wrong[:20], total=len(names))
            return 0
        dropped = []
        for name in wrong[:60]:
            tag = tags.filter(has=page.get_by_text(name, exact=True)).first
            cross = tag.locator("button,[role=button],sdf-icon-button").first
            if not tag.count() or not cross.count():
                continue
            before = tags.count()
            cross.click(timeout=3_000)
            for _ in range(15):
                page.wait_for_timeout(100)
                if tags.count() < before:
                    dropped.append(name)
                    break
        if wrong:
            print(f"      [SKILLS] sitenin CV'den çıkardığı {len(names)} beceriden kayıtta olmayan {len(dropped)}/{len(wrong)} silindi: "
                  + ", ".join(dropped)[:300])
            obs.event("skills.unrecorded_dropped", dropped=dropped, wanted=wrong)
        return len(dropped)
    except Exception as exc:  # noqa: BLE001 - the page can go on with its own list
        obs.swallowed(exc, "drop_unrecorded_tags")
        return 0


def site_already_lists_skills(engine: Any) -> bool:
    try:
        return engine.page.locator(_TAGS).count() > 0
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "site_already_lists_skills")
        return False
