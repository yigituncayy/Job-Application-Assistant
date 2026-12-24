"""First-time setup and later changes, in one guided console window.

``setup.bat`` installs Python packages and then starts this module. A new
computer walks through every step once; on a computer that is already set up
the same command opens a menu, and ENTER keeps any value shown.

    python -m app.setup_wizard              guided setup or menu
    python -m app.setup_wizard --step ai    one step (you, cv, experience, ai,
                                            portal, gmail, search)
    python -m app.setup_wizard --check      show what is ready, change nothing

Where things go:
    profile, portal password   app/external/profile.json      (ignored by git)
    experience records         app/external/career_knowledge.json   (ignored)
    CV, photo, letters         assets/                                (ignored)
    roles, regions, file names my_settings.json                       (ignored)
    API keys, Gmail password   Windows user environment, never a file
    copies of replaced files   data/setup_backups/<date and time>/    (ignored)
"""

from __future__ import annotations

from app import applicant, settings

import argparse
import ctypes
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "app" / "external" / "profile.json"
KNOWLEDGE = ROOT / "app" / "external" / "career_knowledge.json"
CONFIG = ROOT / "config.json"
EXTERNAL = ROOT / "external_config.json"
SETTINGS = ROOT / settings.FILE_NAME
ASSETS = ROOT / "assets"

#: Free accounts first; one is enough to start, two or more keep a run going
#: when the first reaches its limit. (name, variable, sign-up page, note)
AI_KEYS: tuple[tuple[str, str, str, str], ...] = (
    ("Groq", "GROQ_API_KEY", "https://console.groq.com/keys", "fastest, start here"),
    ("Google Gemini", "GEMINI_API_KEY", "https://aistudio.google.com/apikey", "good second account"),
    ("NVIDIA", "NVIDIA_API_KEY", "https://build.nvidia.com", "several models on one key"),
    ("OpenRouter", "OPENROUTER_API_KEY", "https://openrouter.ai/keys", "free models, small daily limit"),
    ("Cloudflare", "CLOUDFLARE_API_TOKEN", "https://dash.cloudflare.com/profile/api-tokens", "also asks for your account ID"),
    ("Mistral", "MISTRAL_API_KEY", "https://console.mistral.ai/api-keys", "backup"),
    ("Cohere", "COHERE_API_KEY", "https://dashboard.cohere.com/api-keys", "backup"),
    ("Z.ai", "ZAI_API_KEY", "https://z.ai/manage-apikey/apikey-list", "backup"),
)

#: How to get each key, and what a real one looks like. The examples are made up.
KEY_HELP: dict[str, tuple[str, str]] = {
    "GROQ_API_KEY": ("Sign in, press Create API Key, give it any name, copy the key.",
                     "gsk_a1B2c3D4e5F6...   (starts with gsk_)"),
    "GEMINI_API_KEY": ("Sign in with Google, press Create API key, copy the key.",
                       "AIzaSyA1b2C3d4...  or  AQ.Ab1C2d3...   (starts with AIza or AQ.)"),
    "NVIDIA_API_KEY": ("Sign in, open any model, press Get API Key, copy the key.",
                       "nvapi-a1B2c3D4e5...   (starts with nvapi-)"),
    "OPENROUTER_API_KEY": ("Sign in, press Create Key, copy the key. No credit is needed for free models.",
                           "sk-or-v1-0a1b2c3d...   (starts with sk-or-v1-)"),
    "CLOUDFLARE_API_TOKEN": ("Press Create Token, choose the Workers AI template, create it, copy the token.",
                             "cfut_a1B2c3D4...   The account ID is 32 characters, like 0a1b2c3d4e5f..."),
    "MISTRAL_API_KEY": ("Sign in, choose the free plan, press Create new key, copy the key.",
                        "a long code of letters and numbers"),
    "COHERE_API_KEY": ("Sign in and copy the Trial key.", "a long code of letters and numbers"),
    "ZAI_API_KEY": ("Sign in, press Create API Key, copy the key.",
                    "0a1b2c3d4e5f....A1b2C3d4   (two parts with a dot between them)"),
}

#: The author's own set, as a model for a new user.
RECOMMENDED = "Groq, Google Gemini, NVIDIA, OpenRouter, Cloudflare, Cohere and Z.ai"

REGIONS: tuple[tuple[str, str], ...] = (
    ("Europe", "91000000"), ("Dubai", "106204383"), ("Canada", "101174742"),
    ("United States", "103644278"), ("Australia", "101452733"), ("Türkiye", "102105699"),
)

_USER_AGENT = "job-application-assistant/1.0"


# --------------------------------------------------------------- console

def _paint(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if sys.stdout.isatty() else text


def title(text: str, detail: str = "") -> None:
    print("\n" + _paint("1;36", text))
    print(_paint("36", "-" * max(len(text), 40)))
    if detail:
        print(_paint("90", detail) + "\n")


def good(text: str) -> None:
    print("  " + _paint("32", "OK ") + " " + text)


def warn(text: str) -> None:
    print("  " + _paint("33", "!  ") + " " + text)


def ask(label: str, current: Any = "", *, check: Callable[[str], str] | None = None, required: bool = False) -> str:
    """One answer. ENTER keeps ``current``; ``check`` returns why it is wrong."""
    shown = f" [{current}]" if str(current or "").strip() else ""
    while True:
        value = input(f"  {label}{_paint('90', shown)}: ").strip() or str(current or "").strip()
        problem = check(value) if check and value else ("This one is needed." if required and not value else "")
        if not problem:
            return value
        warn(problem)


def yes(label: str, default: bool) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        value = input(f"  {label} [{hint}]: ").strip().casefold()
        if not value:
            return default
        if value in {"y", "yes", "e", "evet"}:
            return True
        if value in {"n", "no", "h", "hayir", "hayır"}:
            return False
        warn("Type y or n.")


def secret(label: str) -> str:
    """Hidden input: nothing appears while typing or pasting."""
    return getpass.getpass(f"  {label} (hidden, ENTER to skip): ").strip().strip("<>\"' ")


# ----------------------------------------------------------------- files

def read_json(path: Path) -> dict[str, Any]:
    source = path
    if not source.exists():
        source = path.with_name(f"{path.stem}.example{path.suffix}")
    if not source.exists():
        return {}
    return json.loads(source.read_text(encoding="utf-8"))


_BACKUPS = ROOT / "data" / "setup_backups" / time.strftime("%Y-%m-%d_%H-%M-%S")


def keep_copy(path: Path) -> None:
    """The file as it was before this window first changed it."""
    kept = _BACKUPS / path.name
    if path.is_file() and not kept.exists():
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, kept)


def write_json(path: Path, data: dict[str, Any]) -> None:
    """Replace the file in one step, so a closed window cannot leave half of it."""
    keep_copy(path)
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def remember(path: Path, changes: dict[str, Any]) -> None:
    """Keep a choice in my_settings.json; the shipped config stays as it is."""
    keep_copy(SETTINGS)
    settings.remember(path.name, changes, ROOT)


def ask_file(label: str, suffixes: tuple[str, ...]) -> Path | None:
    print(_paint("90", "  Tip: drag the file into this window, then press ENTER. ENTER alone skips."))
    while True:
        value = input(f"  {label}: ").strip()
        if value.startswith("& "):  # PowerShell adds this to a dragged file
            value = value[2:]
        value = value.strip("\"' ")
        if not value:
            return None
        path = Path(os.path.expandvars(value)).expanduser()
        if not path.is_file():
            warn(f"File not found: {path}")
        elif path.suffix.casefold() not in suffixes:
            warn("This needs to be one of: " + ", ".join(suffixes))
        else:
            return path


def copy_into(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and source.resolve() == target.resolve():
        return
    keep_copy(target)
    shutil.copyfile(source, target)


def set_user_env(name: str, value: str) -> None:
    """Store for this Windows user and for this process."""
    os.environ[name] = value
    if os.name != "nt":
        warn(f"Add {name} to your shell profile; it is only set for this window.")
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    # New windows read the change without signing out (WM_SETTINGCHANGE).
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 2000, None)


# ----------------------------------------------------------------- state

def is_example(profile: dict[str, Any]) -> bool:
    email = str((profile.get("personal") or {}).get("email") or "")
    return not email or email.casefold().endswith("@example.com")


def cv_path(config: dict[str, Any] | None = None) -> Path:
    resumes = ((config or settings.load(CONFIG)).get("linkedin") or {}).get("resumes") or {}
    return ASSETS / str(resumes.get("default_filename") or "CV.pdf")


def keys_present() -> list[str]:
    return [name for name, variable, _url, _note in AI_KEYS if os.environ.get(variable, "").strip()]


def find_brave() -> Path | None:
    try:
        from app.browser import _find_brave

        configured = (settings.load(CONFIG).get("browser") or {}).get("executable_path")
        return _find_brave(configured or None)
    except (FileNotFoundError, ImportError):
        return None


def status() -> list[tuple[str, bool, str, bool]]:
    """(what, ready, detail, needed to run)"""
    profile = read_json(PROFILE)
    personal = profile.get("personal") or {}
    brave = find_brave()
    keys = keys_present()
    records = len(read_json(KNOWLEDGE).get("evidence") or []) if KNOWLEDGE.exists() else 0
    real = PROFILE.exists() and not is_example(profile)
    review = bool((settings.load(EXTERNAL).get("local_fallback") or {}).get("review_before_submit"))
    words = ((settings.load(EXTERNAL).get("external") or {}).get("search_rotation") or {}).get("keywords") or []
    example_records = "example" in str(read_json(KNOWLEDGE).get("purpose") or "").casefold()
    return [
        ("Brave browser", brave is not None, str(brave or "not installed"), True),
        ("Your details", real, str(personal.get("full_name") or "") if real else "still the example person", True),
        ("CV", cv_path().is_file(), cv_path().name, True),
        ("Experience", bool(records) and not example_records,
         f"{records} records" if records and not example_records else "still the example records", False),
        ("AI keys", bool(keys), ", ".join(keys) or "none", True),
        ("Portal password", bool(personal.get("ats_password")),
         "saved" if personal.get("ats_password") else "not set: sites that need an account are left to you", False),
        ("Gmail", bool(os.environ.get("GMAIL_ADDRESS") and os.environ.get("GMAIL_APP_PASSWORD")),
         "connected" if os.environ.get("GMAIL_APP_PASSWORD") else "not set: e-mailed codes are left to you", False),
        ("Job search", bool(words), f"{len(words)} roles, approval before sending: {'on' if review else 'off'}", True),
    ]


def show_status() -> bool:
    title("Setup status")
    ready = True
    for what, ok, detail, needed in status():
        (good if ok else warn)(f"{what:<16} {detail}")
        ready = ready and (ok or not needed)
    print()
    print("  " + (_paint("1;32", "Ready to run.") if ready else _paint("1;33", "Not ready: finish the required steps above.")))
    return ready


# ----------------------------------------------------------------- steps

def _email(value: str) -> str:
    return "" if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}", value) else "That is not an e-mail address."


def _date(value: str) -> str:
    try:
        import datetime

        datetime.date.fromisoformat(value)
        return ""
    except ValueError:
        return "Write it as YYYY-MM-DD, for example 1998-04-23."


def _digits(value: str) -> str:
    return "" if re.fullmatch(r"[\d\s()-]{5,20}", value) else "Digits only, without the country code."


def _dial(value: str) -> str:
    return "" if re.fullmatch(r"\+\d{1,4}", value) else "Write it like +44."


_NEEDED = {"first_name", "last_name", "email", "phone_country_code", "phone", "city",
           "country_residence", "country_citizenship"}


_ODD_HOURS = ("shift_work", "night_shift", "weekend_work", "on_call_rotation")


def step_you() -> None:
    title("Your details", "Name, contact, work permits and languages. Forms get them exactly as you type them,\n"
                          "so write your name as it is in your passport.\n"
                          "Example: phone country code +44, phone number 7700900123, date of birth 1998-04-23.")
    first_time = is_example(read_json(PROFILE)) or not PROFILE.exists()
    profile = read_json(PROFILE)
    personal = profile.setdefault("personal", {})

    def old(key: str) -> str:
        return "" if first_time else str(personal.get(key) or "")

    for key, label, check in (
        ("first_name", "First name", None), ("last_name", "Last name", None),
        ("email", "E-mail", _email), ("phone_country_code", "Phone country code", _dial),
        ("phone", "Phone number", _digits), ("date_of_birth", "Date of birth (YYYY-MM-DD)", _date),
        ("city", "City", None), ("district", "District", None), ("street_address", "Street address", None),
        ("postal_code", "Postal code", None), ("country_residence", "Country you live in", _country_name),
        ("country_citizenship", "Country of citizenship", _country_name),
        ("gender", "Gender (optional)", None),
        ("linkedin_url", "LinkedIn profile link (optional)", None),
        ("github_url", "GitHub link (optional)", None),
    ):
        personal[key] = ask(label, old(key), check=check, required=key in _NEEDED)
    personal["phone"] = re.sub(r"\D", "", str(personal["phone"]))
    personal["full_name"] = f"{personal['first_name']} {personal['last_name']}".strip()
    personal["state"] = old("state") or personal["city"]
    if first_time:
        # Nothing of the example person may reach a form. Blank, not removed: a
        # missing gender or title falls back to a default further on.
        for key in ("title", "honorific", "pronouns", "street_name", "house_number", "photo_file",
                    "reference_file", "transgender", "disability_status", "criminal_record", "related_to_employee",
                    "politically_exposed", "government_official", "non_compete", "currently_employed"):
            personal[key] = ""
        profile["facts"] = {"application_privacy_consent": True, "marketing_opt_in": False,
                            "referred_by_employee": False}
        kept = profile.setdefault("preferences", {})
        for key in [k for k in kept if k.startswith(("salary_", "driving_license", "remote_work_experience"))
                    or re.fullmatch(r"[a-z_]+_(?:level|cefr)", k)
                    or k in {"answer_languages", "minimum_reported_experience_years"}]:
            del kept[key]
        profile["work_experience"], profile["education"] = [], []
        profile["skills_years"], profile["certifications"] = {}, []

    print()
    facts = profile.setdefault("facts", {})
    preferences = profile.setdefault("preferences", {})
    _work_permits(personal, facts, first_time)
    facts["has_valid_passport"] = yes(
        "Do you have a valid passport?", not first_time and bool(facts.get("has_valid_passport")))
    facts["highest_education"] = ask(
        "Highest finished education (for example Bachelor's degree)", facts.get("highest_education"))
    preferences["willing_to_relocate"] = yes(
        "Would you move for a job?", bool(preferences.get("willing_to_relocate", True)))
    preferences["willing_to_travel"] = yes(
        "Would you travel for work?", bool(preferences.get("willing_to_travel", True)))
    odd_hours = yes("Would you work shifts, nights, weekends or on call?",
                    not first_time and all(bool(preferences.get(key)) for key in _ODD_HOURS))
    if first_time or odd_hours != all(bool(preferences.get(key)) for key in _ODD_HOURS):
        preferences.update(dict.fromkeys(_ODD_HOURS, odd_hours))
    days = ask("Notice period in days (0 when you can start now)", preferences.get("notice_period_days", 0),
               check=lambda value: "" if value.isdigit() else "A whole number of days.")
    if first_time or int(days or 0) != int(preferences.get("notice_period_days") or 0):
        preferences["notice_period_days"] = int(days or 0)
        preferences["start_availability"] = "Immediately" if int(days or 0) == 0 else f"After {int(days)} days"
    preferences["driving_license"] = yes(
        "Do you have a driving licence?", not first_time and bool(preferences.get("driving_license")))
    known = ", ".join(f"{name} {level}" for name, level in _languages_on(preferences, first_time))
    typed = ask("Languages with levels (native or A1 to C2), for example: English native, German B1", known,
                check=_languages_check, required=True)
    if typed != known:
        for key in [k for k in preferences if re.fullmatch(r"[a-z_]+_(?:level|cefr)", k)]:
            del preferences[key]
        for name, level in _parse_languages(typed):
            key = name.casefold().replace(" ", "_")
            preferences[f"{key}_cefr"] = "C2" if level == "native" else level
            preferences[f"{key}_level"] = "Native" if level == "native" else _level_name(level)
    if first_time:
        facts["professional_field"] = ask("Your field of work, for example IT infrastructure or accounting", "", required=True)
        years = ask("Years of work experience in it", "", check=lambda v: "" if v.isdigit() else "A whole number.")
        preferences["total_years_experience"] = int(years or 0)
    write_json(PROFILE, profile)
    good(f"Saved for {personal['full_name']}.")


def _country_name(value: str) -> str:
    return "" if applicant.country(value) else "That country is not known. Write its English name."


def _work_permits(personal: dict[str, Any], facts: dict[str, Any], first_time: bool) -> None:
    """Where a permit is not needed. The rest of the world is answered "I need one"."""
    home = applicant.country(personal["country_residence"])
    held = applicant.country(personal["country_citizenship"])
    if home == held:
        facts["home_work_authorized"] = True
    else:
        facts["home_work_authorized"] = yes(
            f"Can you work in {home.english} without a new permit?",
            not first_time and bool(facts.get("home_work_authorized", facts.get("local_work_authorized"))))
    if held.bloc:
        facts["eu_work_authorized"] = True
    else:
        facts["eu_work_authorized"] = yes(
            "Can you already work in every EU country without a permit?",
            not first_time and bool(facts.get("eu_work_authorized")))
    before = "" if first_time else ", ".join(str(c) for c in facts.get("work_authorized_countries") or [])
    typed = ask("Other countries where you may work without a permit (names with commas, ENTER for none)", before,
                check=lambda value: next((p for p in (_country_name(c.strip()) for c in value.split(",") if c.strip()) if p), ""))
    facts["work_authorized_countries"] = [c.strip() for c in typed.split(",") if c.strip()]
    facts["requires_visa_sponsorship"] = not facts["eu_work_authorized"]


def _parse_languages(value: str) -> list[tuple[str, str]]:
    found = []
    for part in filter(None, (p.strip() for p in value.split(","))):
        match = re.fullmatch(r"([^\W\d_][\w ]*?)\s+(native|[A-Ca-c][12])", part, re.I)
        if not match:
            return []
        level = match.group(2)
        found.append((match.group(1).strip().title(), "native" if level.casefold() == "native" else level.upper()))
    return found


def _languages_check(value: str) -> str:
    return "" if _parse_languages(value) else "Write each language with native or A1 to C2, separated by commas."


def _languages_on(preferences: dict[str, Any], first_time: bool) -> list[tuple[str, str]]:
    if first_time:
        return []
    out = []
    for key, level in preferences.items():
        match = re.fullmatch(r"([a-z_]+)_cefr", key)
        if match and level:
            native = str(preferences.get(f"{match.group(1)}_level") or "").casefold() == "native"
            out.append((match.group(1).replace("_", " ").title(), "native" if native else str(level)))
    return out


def _level_name(cefr: str) -> str:
    return {"A": "Basic", "B": "Intermediate", "C": "Professional"}.get(cefr[:1], "None")


def step_cv() -> None:
    title("CV and documents", "Files are copied into the assets folder. The originals stay where they are.\n"
                               "Only the CV is needed. ENTER keeps the file you already have.")
    config = settings.load(CONFIG)
    resumes = dict((config.get("linkedin") or {}).get("resumes") or {})
    personal = read_json(PROFILE).get("personal") or {}
    current = cv_path(config)
    if current.is_file():
        good(f"Current CV: {current.name}")
    source = ask_file("CV (PDF)", (".pdf",))
    if source:
        name = "_".join(re.findall(r"\w+", str(personal.get("full_name") or ""))) or "My"
        target = ASSETS / f"{name}_CV.pdf"
        copy_into(source, target)
        resumes["default_filename"] = target.name
        # Easy Apply wants different names for its two standard files.
        resumes["international_filename"] = f"{name}_CV_International.pdf"
        copy_into(source, ASSETS / resumes["international_filename"])
        if str(applicant.preference("turkish_cefr") or ""):
            turkish = ask_file("Turkish CV for Turkish adverts (optional, PDF)", (".pdf",))
            if turkish:
                resumes["turkish_filename"] = f"{name}_CV_TR.pdf"
                copy_into(turkish, ASSETS / resumes["turkish_filename"])
                good("Turkish CV saved.")
        remember(CONFIG, {"linkedin": {"resumes": resumes}})
        good(f"CV saved as {target.name}")
    photo = ask_file("Photo (optional, JPG or PNG)", (".jpg", ".jpeg", ".png"))
    if photo:
        target = ASSETS / f"profile_photo{photo.suffix.casefold()}"
        copy_into(photo, target)
        profile = read_json(PROFILE)
        profile.setdefault("personal", {})["photo_file"] = f"assets/{target.name}"
        write_json(PROFILE, profile)
        good("Photo saved.")
    letter = ask_file("Cover letter (optional, DOCX)", (".docx",))
    if letter:
        copy_into(letter, ASSETS / "cover_letters" / "Cover_Letter.docx")
        remember(EXTERNAL, {"local_fallback": {"cover_letter_files": {
            category: "Cover_Letter.docx" for category in ("cloud_devops", "it_support", "systems_infrastructure")}}})
        good("Cover letter saved for every kind of job.")


_EXTRACT_PROMPT = """Read this CV and return ONE JSON object, nothing else. Copy only what the CV says.
Never add a tool, number, date or duty that is not written there. Leave unknown values as "".
{"work_experience":[{"job_title":"","company":"","description":"","location":"","start_date":"April 2024","end_date":"May 2025","is_current":false}],
"education":[{"school":"","degree":"","major":"","location":"","start_date":"MM/DD/YYYY","end_date":"MM/DD/YYYY","is_current":false}],
"certifications":[""],
"evidence":[{"company":"","role":"","topics":["tool or subject"],"facts":["one thing done, in one sentence"]}]}
Make one evidence record per project or duty. CV:
"""


def _models_for_setup() -> list[Any]:
    """Routes of the program's own AI configuration whose key is installed."""
    from app.external.local_engine.ai.config import load_ai_config

    config = load_ai_config(settings.load(EXTERNAL).get("ai"))
    return [m for m in config.models.values()
            if m.api_key_env and m.api_key and str(m.base_url).startswith("http")]


def chat(model: Any, prompt: str, *, max_tokens: int = 16, timeout: float = 30.0, as_json: bool = False) -> str:
    body: dict[str, Any] = {"model": model.model, "max_tokens": max_tokens, "temperature": 0,
                            "messages": [{"role": "user", "content": prompt}]}
    if as_json:
        body["response_format"] = {"type": "json_object"}
    request = urllib.request.Request(
        str(model.base_url).rstrip("/") + "/chat/completions", data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {model.api_key}", "Content-Type": "application/json",
                 "User-Agent": _USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        answer = json.loads(response.read().decode("utf-8"))
    return str(((answer.get("choices") or [{}])[0].get("message") or {}).get("content") or "")


def test_key(variable: str) -> tuple[bool, str]:
    """Ask the account one real question. (usable, what happened)"""
    models = [m for m in _models_for_setup() if m.api_key_env == variable]
    if not models:
        return False, "saved, but no model in external_config.json uses it"
    reason = ""
    for model in models:
        try:
            chat(model, "Reply with OK.")
            return True, f"works ({model.model})"
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403}:
                return False, "the provider refused this key"
            if exc.code == 429:
                return True, "the key is accepted, but its limit is used up for now"
            reason = f"the provider answered with error {exc.code}"
        except (OSError, ValueError) as exc:
            reason = f"no answer ({type(exc).__name__})"
    return False, reason


def step_ai() -> None:
    title("AI keys", "An AI service writes the answers that are not simple facts. A key is your personal code for that service.\n"
                     "These accounts are free. One key is enough to start; two or three keep a long run going when one\n"
                     f"reaches its daily limit. The author uses {RECOMMENDED}.\n"
                     "\n"
                     "For each service: open the link, create the key, paste it here (right-click or Ctrl+V), press ENTER.\n"
                     "Nothing appears while you paste: that is normal. ENTER alone skips a service or keeps its key.\n"
                     "Keys are stored in your Windows user settings, never in this folder. Never share them.")
    for number, (name, variable, url, note) in enumerate(AI_KEYS, 1):
        installed = bool(os.environ.get(variable, "").strip())
        state = _paint("32", "already set, ENTER keeps it") if installed else _paint("90", "not set")
        how, example = KEY_HELP[variable]
        print(f"  {_paint('1', f'{number}/{len(AI_KEYS)} {name}')}  {state}  {_paint('90', note)}")
        print(f"      Link:     {url}\n      How:      {how}\n      Example:  {example}")
        value = secret("Paste key")
        if value:
            previous = os.environ.get(variable, "")
            if variable == "CLOUDFLARE_API_TOKEN":
                account = ask("Cloudflare account ID", os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""))
                if account:
                    set_user_env("CLOUDFLARE_ACCOUNT_ID", account)
            os.environ[variable] = value
            usable, detail = test_key(variable)
            if usable or yes(f"The test failed: {detail}. Save it anyway?", False):
                set_user_env(variable, value)
                (good if usable else warn)(f"{name}: {detail}")
            elif previous:
                os.environ[variable] = previous
                warn("Kept the key you had.")
            else:
                os.environ.pop(variable, None)
                warn("Not saved.")
        print()


def cv_text(path: Path) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages).strip()


def _tidy_dates(row: dict[str, Any], *, numeric: bool) -> dict[str, Any]:
    """Form dates: "April 2024" for jobs, "04/01/2024" for schools, "" for now."""
    import datetime

    for key in ("start_date", "end_date"):
        value = str(row.get(key) or "").strip()
        if key == "end_date" and (row.get("is_current") or value.casefold() in {"present", "now", "current", "today"}):
            row["is_current"], value = True, ""
        for shape in ("%B %Y", "%b %Y", "%m/%Y", "%Y-%m", "%Y") if numeric else ():
            try:
                value = datetime.datetime.strptime(value, shape).strftime("%m/01/%Y")
                break
            except ValueError:
                continue
        row[key] = value
    return row


def parse_cv(text: str) -> dict[str, Any]:
    for model in _models_for_setup():
        try:
            answer = chat(model, _EXTRACT_PROMPT + text[:14000], max_tokens=6000, timeout=90, as_json=True)
            found = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])
        except (OSError, ValueError):
            continue
        if isinstance(found, dict) and isinstance(found.get("work_experience"), list) and found["work_experience"]:
            return found
    return {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def knowledge_from(found: dict[str, Any]) -> dict[str, Any]:
    template = json.loads(KNOWLEDGE.with_name("career_knowledge.example.json").read_text(encoding="utf-8"))
    evidence = []
    for number, row in enumerate(_rows(found.get("evidence")), 1):
        facts = [str(f).strip() for f in row.get("facts") or [] if str(f).strip()]
        topics = [str(t).strip() for t in row.get("topics") or [] if str(t).strip()]
        if not facts:
            continue
        evidence.append({
            "id": f"cv_{number:02d}", "type": "responsibility", "status": "documented", "source": "cv",
            "topics": topics, "facts": facts, "company": str(row.get("company") or ""),
            "role": str(row.get("role") or ""), "claim_limits": "Only what the CV states.",
            "classification": {"context": "professional", "activity": "implementation", "domains": topics[:3]},
        })
    template.update(
        purpose="Applicant knowledge read from the CV by setup. Correct and extend it by hand.",
        evidence=evidence, sources={"cv": {"scope": "The applicant's CV"}})
    behavioral = template.get("behavioral") or {}
    behavioral["self_assessment"] = {}
    template["behavioral"] = behavioral
    return template


def step_experience() -> None:
    title("Your experience", "The AI writes about your work only from these records, so they must be true.\n"
                             "This step reads them from your CV and shows them to you before it saves.")
    if KNOWLEDGE.exists() and "example" not in str(read_json(KNOWLEDGE).get("purpose") or "").casefold():
        good(f"{len(read_json(KNOWLEDGE).get('evidence') or [])} records are saved.")
        if not yes("Replace them, and your saved jobs and education, with a new reading of your CV?", False):
            return
    if not cv_path().is_file():
        warn("Add your CV first (step 2).")
        return
    if not keys_present():
        warn("Add an AI key first (step 3).")
        return
    if not yes("Send the text of your CV to your AI provider and read your jobs, education and skills from it?", True):
        print(f"  You can write the records yourself in {KNOWLEDGE.relative_to(ROOT)}.")
        return
    text = cv_text(cv_path())
    if len(text) < 200:
        warn("This PDF holds no readable text (a scan?). Export the CV as a text PDF and try again.")
        return
    print("  Reading your CV...")
    found = parse_cv(text)
    if not found:
        warn("No AI provider gave a usable answer. Try again later.")
        return
    jobs = [_tidy_dates(row, numeric=False) for row in _rows(found.get("work_experience"))]
    schools = [_tidy_dates(row, numeric=True) for row in _rows(found.get("education"))]
    knowledge = knowledge_from(found)
    print()
    for job in jobs:
        end = "now" if job.get("is_current") else job.get("end_date")
        print(f"    {job.get('job_title')} at {job.get('company')} ({job.get('start_date')} to {end})")
    for school in schools:
        print(f"    {school.get('degree')} {school.get('major')}, {school.get('school')}")
    print(f"    {len(knowledge['evidence'])} experience records\n")
    if not yes("Is this correct?", True):
        warn("Nothing was saved.")
        return
    profile = read_json(PROFILE)
    profile["work_experience"], profile["education"] = jobs, schools
    profile["certifications"] = [str(c) for c in found.get("certifications") or [] if str(c).strip()]
    profile.setdefault("personal", {})["currently_employed"] = any(job.get("is_current") for job in jobs)
    write_json(PROFILE, profile)
    write_json(KNOWLEDGE, knowledge)
    good("Saved. Read both files once and correct anything that is not right:")
    print(f"    {PROFILE.relative_to(ROOT)}\n    {KNOWLEDGE.relative_to(ROOT)}")


def step_portal() -> None:
    title("Employer portal password", "Many employers ask you to create an account. The program uses this password there.\n"
                                      "Choose a new one: never your e-mail, Google or LinkedIn password.\n"
                                      "It is saved as plain text in app/external/profile.json on this computer.")
    value = secret("New portal password")
    if not value:
        return
    if len(value) < 12 or not all(re.search(p, value) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^\w\s]")):
        warn("Portals need at least 12 characters with a small letter, a capital, a number and a symbol. Not saved.")
        return
    if secret("Type it again") != value:
        warn("The two did not match. Not saved.")
        return
    profile = read_json(PROFILE)
    personal = profile.setdefault("personal", {})
    before = str(personal.get("ats_password") or "")
    if before and before != value:
        personal["ats_password_previous"] = [before, *(personal.get("ats_password_previous") or [])][:3]
    personal["ats_password"] = value
    write_json(PROFILE, profile)
    good("Saved.")


def step_gmail() -> None:
    title("Gmail (optional)", "Lets the program read confirmation codes and sort employers' replies. It never changes your mail.\n"
                              "1. Turn on 2-Step Verification in your Google account.\n"
                              "2. Create an app password: https://myaccount.google.com/apppasswords")
    address = ask("Gmail address (ENTER to skip)", os.environ.get("GMAIL_ADDRESS", ""), check=_email)
    if not address:
        return
    password = re.sub(r"\s", "", secret("16-character app password"))
    if not password:
        return
    import imaplib

    try:
        with imaplib.IMAP4_SSL("imap.gmail.com", timeout=20) as box:
            box.login(address, password)
    except imaplib.IMAP4.error:
        warn("Google refused this address and app password. Not saved.")
        return
    except OSError:
        if not yes("Gmail could not be reached. Save it anyway?", False):
            return
    set_user_env("GMAIL_ADDRESS", address)
    set_user_env("GMAIL_APP_PASSWORD", password)
    good("Gmail is connected.")


def _expected_pay(external: dict[str, Any], changes: dict[str, Any]) -> None:
    """The pay asked at home; other countries use the table in country_pay.py."""
    from app.country_pay import annual_for

    home = applicant.home()
    if not home:
        return
    own = dict((external.get("salary_policy") or {}).get("home") or {})
    amount, currency = annual_for(home.key)
    before = str(own.get("annual") or amount)
    typed = ask(f"Yearly gross pay to ask for in {home.english} ({own.get('currency') or currency})", before,
                check=lambda value: "" if re.fullmatch(r"\d{3,10}", value) else "Digits only.")
    if typed and typed != str(amount):
        changes["salary_policy"] = {"home": {"annual": int(typed), "monthly": round(int(typed) / 12),
                                             "currency": own.get("currency") or currency}}


def step_search() -> None:
    title("Job search", "What to search for and where. LinkedIn goes through every role in one region, then the next.")
    external = settings.load(EXTERNAL)
    changes: dict[str, Any] = {}
    rotation = dict((external.get("external") or {}).get("search_rotation") or {})
    roles = [str(w) for w in rotation.get("keywords") or []]
    print("  Now: " + (", ".join(roles) or "the job titles on your profile"))
    typed = ask("Roles, separated by commas (ENTER keeps them)")
    if typed:
        roles = [w.strip() for w in typed.split(",") if w.strip()]
        changes["external"] = {"search_rotation": {"keywords": roles}}
        changes["indeed"] = {"keywords": list(roles)}
    print()
    current = [str(r[0]) for r in rotation.get("regions") or []]
    for number, (name, _geo) in enumerate(REGIONS, 1):
        print(f"    {number}. {name}" + (_paint("32", "  on") if name in current else ""))
    while True:
        typed = ask("Regions in order, for example 1,3 (ENTER keeps them)")
        if not typed:
            break
        picked = [int(n) for n in re.findall(r"\d+", typed)]
        if picked and all(1 <= n <= len(REGIONS) for n in picked):
            changes = settings.merge(changes, {"external": {"search_rotation": {
                "regions": [list(REGIONS[n - 1]) for n in dict.fromkeys(picked)]}}})
            break
        warn(f"Use numbers from 1 to {len(REGIONS)}.")
    print()
    local = dict(external.get("local_fallback") or {})
    skipped = ", ".join(str(w) for w in local.get("skip_title_words") or [])
    typed = ask("Words in a job title you do not want, separated by commas (- for none)", skipped)
    chosen: dict[str, Any] = {}
    if typed != skipped:
        chosen["skip_title_words"] = [] if typed == "-" else [w.strip() for w in typed.split(",") if w.strip()]
    _expected_pay(external, changes)
    chosen["review_before_submit"] = yes(
        "Wait for your approval before each application is sent? (recommended at first)",
        bool(local.get("review_before_submit", True)))
    remember(EXTERNAL, settings.merge(changes, {"local_fallback": chosen}))
    good("Saved.")


def step_brave() -> None:
    if find_brave() is not None:
        good("Brave is installed.")
        return
    title("Brave browser", "The program works in its own Brave window, separate from your normal browser.")
    if shutil.which("winget") and yes("Install Brave now?", True):
        subprocess.run(["winget", "install", "-e", "--id", "Brave.Brave"], check=False)
    if find_brave() is None:
        warn("Brave was not found. Install it from https://brave.com and run setup.bat again.")
    else:
        good("Brave is installed.")


STEPS: tuple[tuple[str, str, Callable[[], None]], ...] = (
    ("you", "Your details", step_you),
    ("cv", "CV and documents", step_cv),
    ("ai", "AI keys", step_ai),
    ("experience", "Read experience from CV", step_experience),
    ("portal", "Employer portal password", step_portal),
    ("gmail", "Gmail", step_gmail),
    ("search", "Job search", step_search),
)


def guided() -> None:
    title("Welcome", "Seven short steps. ENTER skips a step or keeps the value in brackets.\n"
                     "Have ready: your CV as a PDF, and one free AI key (step 3 shows how to get it).\n"
                     "You can close this window at any time and run setup.bat again: finished steps are kept.")
    step_brave()
    for number, (_key, label, run) in enumerate(STEPS, 1):
        print("\n" + _paint("90", f"Step {number} of {len(STEPS)}"), end="")
        run()
    if show_status():
        print("  Next: open start.bat and choose LinkedIn jobs. Sign in to LinkedIn once in the Brave window.")


def menu() -> None:
    while True:
        show_status()
        print()
        for number, (_key, label, _run) in enumerate(STEPS, 1):
            print(f"  {number}. {label}")
        print("  0. Close")
        print(_paint("90", "\n  Nothing changes until you choose a step and type a new value. ENTER keeps what you have.\n"
                           "  Before a file is replaced, a copy goes to data\\setup_backups."))
        choice = input("\n  Change: ").strip()
        if choice in {"", "0"}:
            return
        if choice.isdigit() and 1 <= int(choice) <= len(STEPS):
            STEPS[int(choice) - 1][2]()
        else:
            warn(f"Type a number from 0 to {len(STEPS)}.")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if os.name == "nt":
        os.system("")  # turns on ANSI colours in the classic console
    parser = argparse.ArgumentParser(description="Set up the Job Application Assistant.")
    parser.add_argument("--check", action="store_true", help="show what is ready and change nothing")
    parser.add_argument("--step", choices=[key for key, _label, _run in STEPS], help="run one step")
    args = parser.parse_args()
    try:
        if args.check:
            return 0 if show_status() else 1
        step_brave_needed = find_brave() is None
        if args.step:
            next(run for key, _label, run in STEPS if key == args.step)()
        elif is_example(read_json(PROFILE)) or not PROFILE.exists():
            guided()
        else:
            if step_brave_needed:
                step_brave()
            menu()
    except (KeyboardInterrupt, EOFError):
        print("\n  Closed. Finished steps are saved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
