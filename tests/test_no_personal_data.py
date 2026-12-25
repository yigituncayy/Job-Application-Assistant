"""The code holds rules; the person is in profile.json and my_settings.json.

When a real profile is on this computer, none of its identifying values may
appear in the program, its tools' shipped configuration or the tests. Personal
helper scripts that are never published are left out.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REAL = ROOT / "app" / "external" / "profile.json"


def _identifying(data: dict) -> set[str]:
    person = dict(data.get("personal") or {})
    values = [person.get(key) for key in (
        "first_name", "last_name", "email", "phone", "street_address", "street_name", "district", "postal_code",
        "linkedin_url", "github_url", "date_of_birth", "ats_password")]
    values += list(person.get("ats_password_previous") or [])
    values += [row.get("company") for row in data.get("work_experience") or []]
    values += [row.get("school") for row in data.get("education") or []]
    born = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", str(person.get("date_of_birth") or ""))
    if born:
        year, month, day = born.groups()
        values += [f"{day}.{month}.{year}", f"{day}/{month}/{year}", f"{month}/{day}/{year}"]
    return {str(value).casefold() for value in values if len(str(value or "")) >= 4}


def test_the_code_names_nobody() -> None:
    if not REAL.exists():
        pytest.skip("no real profile on this computer")
    mine = json.loads(REAL.read_text(encoding="utf-8"))
    sample = json.loads(REAL.with_name("profile.example.json").read_text(encoding="utf-8"))
    if all((mine.get("personal") or {}).get(k) == (sample.get("personal") or {}).get(k) for k in ("email", "last_name")):
        pytest.skip("profile.json is still the invented example person")
    wanted = _identifying(mine)
    files = [p for p in (ROOT / "app").rglob("*") if p.suffix in {".py", ".js", ".json"}
             and "__pycache__" not in p.parts and p.name not in {"profile.json", "career_knowledge.json"}]
    files += [*(ROOT / "tests").rglob("*.py"), *(ROOT / "tests" / "fixtures").glob("*.json"),
              *(ROOT / name for name in ("config.json", "external_config.json", "my_settings.example.json"))]
    found = []
    for path in files:
        text = path.read_text(encoding="utf-8").casefold()
        # The value itself is not printed: a test log is not private.
        count = sum(1 for value in wanted if value in text and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text))
        if count:
            found.append(f"{path.relative_to(ROOT)} ({count})")
    assert not found, "personal data of the real applicant in: " + ", ".join(found)
