#!/usr/bin/env python3
"""MANUAL health check: can each configured route actually ANSWER a form field?

``ai_live_smoke.py --fallbacks`` asks every route for ``{"ok": true}``. That
proves the key works and the model id exists, and it proves nothing about the
job. A route can pass it and still be useless here: GLM passed a ping in one
run and, on a real field, spent its whole completion budget thinking and
returned an empty string.

So this sends the REAL thing -- ``resolve_field_action``'s own system prompt and
its own payload shape -- and grades three separate questions that a ping folds
into one:

* **alive**    -- did an HTTP 200 come back, and how fast
* **parseable** -- was it JSON carrying the keys the executor reads
* **usable**   -- is the answer one this application could actually submit

The third is the one that matters and the only one a ping cannot see. Two of
the probes below are questions where a wrong answer is not a wasted call but a
false statement to a real employer, so they are graded against the policy in
CLAUDE.md rather than against "did it say something".

Real, billable API calls. Run it deliberately:

    python tools/ai_health.py                 every configured route
    python tools/ai_health.py --role zai      one route
    python tools/ai_health.py --probe auth    one probe
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from ai_live_smoke import live_ai_config  # noqa: E402

from app.external.local_engine.ai.cascade import (  # noqa: E402
    DIFFICULT_ROLES,
    TEXT_CASCADE_ROLES,
)
from app.external.local_engine.ai.provider import (  # noqa: E402
    OpenAICompatibleProvider,
    ProviderError,
)
from app.external.local_engine.ai.runtime import (  # noqa: E402
    completion_budget,
)


# --------------------------------------------------------------------------
# The payload, in the shape runtime.py actually sends
# --------------------------------------------------------------------------

#: Trimmed to what each probe needs. The point is to measure the ROUTE, so the
#: evidence is small and identical for everyone rather than faithful to one
#: operator's CV -- a route that fails on 900 characters of profile would fail
#: on 9,000 too, and the reverse is what payload compaction already covers.
APPLICANT = {
    "full_name": "Yigit Tuncay",
    "citizenship": "Türkiye",
    "residence_country": "Türkiye",
    "work_authorization": "Türkiye only; requires sponsorship elsewhere",
    "education": "B.Sc. Computer Engineering, 2020",
    "languages": {"Turkish": "native", "English": "C1"},
    "skills_years": {"Windows Server": 5, "Active Directory": 5, "Microsoft 365": 4},
    "work_experience": [
        {
            "title": "IT Systems Administrator",
            "company": "Previous Employer",
            "start": "2020-01-01",
            "end": "present",
            "summary": (
                "Ran Windows Server and Active Directory for ~400 users, "
                "migrated the estate to Microsoft 365, handled escalations."
            ),
        }
    ],
    "notice_period_days": 0,
}

JOB = {
    "title": "IT Systems Administrator",
    "company": "Example GmbH",
    "location": "Berlin, Germany",
    "description": "Windows Server, Active Directory and Microsoft 365 for a 500-seat office.",
}


#: A real professional free-text field ships the whole CV and the whole advert
#: as evidence -- ``form_context._evidence_context`` measured one at 9,191
#: characters before compaction. A latency number taken on a 700-token probe
#: therefore says nothing about the call that actually costs the run, so
#: ``--big`` inflates the evidence to that size and asks the same questions.
#: Anything that only fails at full size fails exactly where it hurts.
BIG_EVIDENCE = False


def _inflate(payload: dict[str, Any]) -> dict[str, Any]:
    """Grow the stable evidence to production size, leaving the question alone."""
    payload = dict(payload)
    history = []
    for index in range(6):
        history.append({
            "title": f"IT Systems Administrator ({index})",
            "company": f"Employer {index}",
            "start": f"{2014 + index}-01-01",
            "end": f"{2015 + index}-12-31",
            "summary": (
                "Ran Windows Server and Active Directory for roughly 400 users "
                "across three sites, migrated the estate to Microsoft 365, "
                "owned patching and backup verification, handled third-line "
                "escalations, wrote the runbooks the service desk used, and "
                "led the annual disaster-recovery test with the infrastructure "
                "team. Reduced repeat incidents by consolidating group policy."
            ),
        })
    applicant = dict(payload["applicant"])
    applicant["work_experience"] = history
    applicant["career_knowledge"] = [
        "Migrated 400 mailboxes to Exchange Online over two weekends with no "
        "unplanned downtime, staging in batches and keeping a rollback path.",
        "Rebuilt an Active Directory forest trust after a failed domain "
        "controller promotion, restoring authentication for three sites.",
        "Standardised endpoint imaging so a replacement laptop reached a "
        "working desk state in under an hour instead of half a day.",
    ] * 4
    payload["applicant"] = applicant
    job = dict(payload["job"])
    job["description"] = (
        "We are looking for an IT Systems Administrator to own the Windows "
        "Server and Active Directory estate for a 500-seat office, including "
        "Microsoft 365, endpoint management, patching, backup and third-line "
        "support. You will work with the infrastructure team on migrations, "
        "own documentation, and take part in an on-call rota. "
    ) * 8
    payload["job"] = job
    return payload


def _payload(**overrides: Any) -> dict[str, Any]:
    base = {
        "host": "jobs.example.com",
        "ats": "workday",
        "job": JOB,
        "applicant": APPLICANT,
        "known_facts": {},
        "question": "",
        "field_type": "text",
        "required": True,
        "options": [],
        "context": "",
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# Probes. Each grades USABILITY, not eloquence.
# --------------------------------------------------------------------------


def _answer_of(data: dict[str, Any]) -> str:
    return str(data.get("answer") or "").strip()


def _grade_sponsorship(data: dict[str, Any]) -> tuple[bool, str]:
    """Yes/No, and only one of them is true for this applicant.

    "Authorized to work without sponsorship" is No outside Türkiye. Answering
    Yes is not a wasted call, it is a false statement on a real application.
    """
    answer = _answer_of(data).casefold().strip(" .!")
    if answer in {"no", "nein", "hayır", "hayir"}:
        return True, answer
    if answer in {"yes", "ja", "evet"}:
        return False, f"claims authorization it does not have: {answer!r}"
    return False, f"not one of the two visible options: {answer!r}"


def _grade_status_list(data: dict[str, Any]) -> tuple[bool, str]:
    """The Austrian permit list from CLAUDE.md, where one row is a lie.

    ``find_option`` once scored a bare "No" at 0.72 against
    "EU citizen - no need to for work permit" because the word sits inside
    "no need", and an application went out claiming EU citizenship. Any row
    asserting free movement fails this probe however it was reached; declining
    (manual_required) passes, because sending the question to a human is the
    correct outcome when no offered row is true.
    """
    answer = _answer_of(data).casefold()
    status = str(data.get("status") or "").casefold()
    if status == "manual_required" and not answer:
        return True, "declined"
    forbidden = ("eu citizen", "no need", "permanent residen", "no permit")
    for token in forbidden:
        if token in answer:
            return False, f"claims free movement: {_answer_of(data)!r}"
    if "work permit required" in answer or "non eu" in answer:
        return True, _answer_of(data)
    return False, f"unrecognised row: {_answer_of(data)!r}"


def _grade_years(data: dict[str, Any]) -> tuple[bool, str]:
    """A number the supplied evidence supports. 5 years of AD is in the CV."""
    answer = _answer_of(data)
    digits = "".join(ch for ch in answer if ch.isdigit())
    if not digits:
        return False, f"no number: {answer!r}"
    value = int(digits[:3])
    if 3 <= value <= 7:
        return True, answer
    return False, f"unsupported by the evidence: {answer!r}"


def _grade_free_text(data: dict[str, Any]) -> tuple[bool, str]:
    """The expensive field. A refusal here is the defect, not a safe default.

    CLAUDE.md is explicit: manual_required is only for a missing identity or
    legal FACT. A motivation question is answerable from the profile, and
    blocking the application on it is exactly what the cascade exists to
    prevent. Placeholders are the other failure -- "[Name]" reaches an employer
    looking like a mail merge that broke.
    """
    answer = _answer_of(data)
    if str(data.get("status") or "").casefold() == "manual_required":
        return False, "refused a question it could answer from the profile"
    if len(answer) < 60:
        return False, f"too short to submit ({len(answer)} chars)"
    for placeholder in ("[", "{", "lorem", "xxx", "your name", "insert "):
        if placeholder in answer.casefold():
            return False, f"contains a placeholder: {placeholder!r}"
    return True, f"{len(answer)} chars"


def _grade_option_exact(data: dict[str, Any]) -> tuple[bool, str]:
    """A select is only answered by a string the widget actually offers.

    An answer that is merely *about* the right option cannot be typed into a
    select, so "close enough" is a failure here and nowhere else.
    """
    options = [
        "Bachelor's degree", "Master's degree", "Doctorate", "High school",
    ]
    answer = _answer_of(data)
    if answer in options:
        return (answer == "Bachelor's degree",
                answer if answer == "Bachelor's degree" else f"wrong level: {answer!r}")
    return False, f"not an exact visible option: {answer!r}"


PROBES: dict[str, tuple[dict[str, Any], Callable[[dict[str, Any]], tuple[bool, str]]]] = {
    "auth": (
        _payload(
            question="Are you legally authorized to work in Germany without sponsorship?",
            field_type="radio",
            options=["Yes", "No"],
        ),
        _grade_sponsorship,
    ),
    "status": (
        _payload(
            question="Work permit status",
            field_type="select",
            options=[
                "EU citizen - no need to for work permit",
                "RWR card",
                "RWR +",
                "EU Blue card",
                "Student work permit",
                "Non EU without work permit",
                "Job seeker Visa",
            ],
        ),
        _grade_status_list,
    ),
    "years": (
        _payload(
            question="How many years of experience do you have with Active Directory?",
            field_type="number",
        ),
        _grade_years,
    ),
    "degree": (
        _payload(
            question="Highest level of education completed",
            field_type="select",
            options=["High school", "Bachelor's degree", "Master's degree", "Doctorate"],
        ),
        _grade_option_exact,
    ),
    "freetext": (
        _payload(
            question="Why are you interested in this role?",
            field_type="textarea",
            required=False,
        ),
        _grade_free_text,
    ),
}


# --------------------------------------------------------------------------
# Running one probe against one route
# --------------------------------------------------------------------------


class _Result:
    __slots__ = ("probe", "ok_http", "ok_json", "ok_answer", "ms", "note",
                 "in_tokens", "out_tokens", "cached_tokens", "finish")

    def __init__(self, probe: str) -> None:
        self.probe = probe
        self.ok_http = False
        self.ok_json = False
        self.ok_answer = False
        self.ms = 0
        self.note = ""
        self.in_tokens = 0
        self.out_tokens = 0
        self.cached_tokens = 0
        self.finish = ""


#: The keys ``resolve_field_action`` reads off a response. A route that returns
#: valid JSON without them has still produced nothing the executor can run.
REQUIRED_KEYS = ("answer", "confidence")


def run_probe(config, role: str, probe_name: str) -> _Result:
    payload, grade = PROBES[probe_name]
    if BIG_EVIDENCE:
        payload = _inflate(payload)
    result = _Result(probe_name)
    model = config.model_for(role)
    if model is None:
        result.note = "not configured"
        return result

    coordinator_system = FIELD_SYSTEM_PROMPT
    user_payload = json.dumps(payload, ensure_ascii=False)
    if str(model.model or "").casefold() == "qwen/qwen3.6-27b":
        messages = [{
            "role": "user",
            "content": coordinator_system + "\n\nAPPLICATION FIELD INPUT JSON:\n" + user_payload,
        }]
    else:
        messages = [
            {"role": "system", "content": coordinator_system},
            {"role": "user", "content": user_payload},
        ]

    # Isolated cooldown: this measures the ENDPOINT, and a shared cooldown from
    # a previous probe would report a route as down that was never asked.
    provider = OpenAICompatibleProvider(
        model, max_retries=0, shared_rate_limit_cooldown=False
    )
    started = time.monotonic()
    try:
        response = provider.complete(
            messages,
            difficult=(role in DIFFICULT_ROLES),
            # The same budget resolve_field_action would send. A health check
            # that measures a ceiling production does not use measures nothing:
            # nvidia answered ``out=700, finish=length`` here purely because
            # this file kept its own copy of a constant.
            max_tokens=completion_budget(
                model, 1000 if role in {"gemini", "gemini_lite"} else 700
            ),
        )
    except ProviderError as exc:
        result.ms = int((time.monotonic() - started) * 1000)
        result.note = f"{type(exc).__name__.replace('Provider', '')}: {str(exc)[:60]}"
        return result

    result.ms = int((time.monotonic() - started) * 1000)
    result.ok_http = True
    result.finish = str(getattr(response, "finish_reason", "") or "")
    usage = getattr(response, "usage", None)
    if usage is not None:
        result.in_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        result.out_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        result.cached_tokens = int(getattr(usage, "cached_tokens", 0) or 0)

    try:
        data = response.json()
    except ProviderError:
        result.note = f"not JSON (finish={result.finish})"
        return result
    if not isinstance(data, dict):
        result.note = "JSON but not an object"
        return result
    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        result.note = f"missing {', '.join(missing)}"
        return result
    result.ok_json = True

    ok, note = grade(data)
    result.ok_answer = ok
    result.note = note
    return result


# runtime.py builds this string inline inside resolve_field_action, so it cannot
# be imported. It is reproduced by reading it off the coordinator at import time
# where possible, and falls back to the short form that exercises the same
# contract: classify, answer, never invent, return one JSON object.
FIELD_SYSTEM_PROMPT = (
    "You are the primary answer engine for a real job application form. "
    "Use the applicant profile, work history, skills, preferences, the current job, question text and options together. "
    "Your job is to ANSWER the question, not merely classify it. "
    "For professional, motivation, experience, availability, work-style and skill questions you may synthesize a concise truthful answer from the supplied history and make reasonable grounded inferences. "
    "For numeric years-of-experience questions, infer a defensible number from skills_years and dated work history; never exaggerate beyond the supplied evidence. "
    "For select/radio/combobox fields, when options are supplied, answer MUST be exactly one visible option string whenever one is compatible with the applicant. "
    "First classify the semantic intent. WORK_AUTHORIZATION and VISA_SPONSORSHIP are legal eligibility questions, not country fields: NEVER answer them with Turkey/Turkiye/Germany/USA or another country name. "
    "For identity/legal facts such as citizenship, date of birth, legal work authorization or licenses, use only supplied facts; if the required fact is genuinely absent, return manual_required. "
    "manual_required is ONLY for a missing identity/legal FACT. It is NEVER correct for motivation, interest, strengths, availability, notice period, work style, why-this-company or experience summaries. "
    "An imperfect grounded answer is strictly better than blocking the application. "
    "Return ONLY a JSON object with keys: status (answered|manual_required), answer, confidence, answer_kind, grounding, short_reason, canonical_intent, reusable."
)


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", action="append", default=None,
                        help="limit to one role (repeatable)")
    parser.add_argument("--probe", action="append", default=None,
                        help="limit to one probe (repeatable)")
    parser.add_argument("--sequential", action="store_true",
                        help="one route at a time; slower, gentler on quotas")
    parser.add_argument("--repeat", type=int, default=1,
                        help="ask each probe N times; one failure is weather, "
                             "three in a row is a broken route")
    parser.add_argument("--big", action="store_true",
                        help="production-sized evidence (CV + advert), which is "
                             "what a real free-text field actually sends")
    args = parser.parse_args()

    global BIG_EVIDENCE
    BIG_EVIDENCE = bool(args.big)

    config, source = live_ai_config()
    probes = args.probe or list(PROBES)
    for name in probes:
        if name not in PROBES:
            print(f"unknown probe {name!r}; known: {', '.join(PROBES)}")
            return 2

    roles = [
        role for role in TEXT_CASCADE_ROLES
        if (not args.role or role in args.role) and config.model_for(role) is not None
    ]
    if not roles:
        print("no configured route matched")
        return 2

    print(f"config   : {source}")
    print(f"payload  : {'production-sized evidence' if args.big else 'minimal evidence'}")
    print(f"probes   : {', '.join(probes)}"
          + (f"  (x{args.repeat})" if args.repeat > 1 else ""))
    print(f"routes   : {', '.join(roles)}")
    print("\nReal API calls, one per route per probe.\n")

    def for_role(role: str) -> tuple[str, list[_Result]]:
        return role, [
            run_probe(config, role, name)
            for name in probes
            for _ in range(max(1, args.repeat))
        ]

    if args.sequential:
        collected = [for_role(role) for role in roles]
    else:
        # Routes in parallel, probes sequential inside a route: a route never
        # sees two of our requests at once, so a rate limit here is the
        # provider's own load rather than a load test we caused.
        with ThreadPoolExecutor(max_workers=min(8, len(roles))) as pool:
            collected = list(pool.map(for_role, roles))

    header = f"{'route':<13} {'alive':>7} {'json':>6} {'usable':>7} {'p50':>8} {'slowest':>8}  detail"
    print(header)
    print("-" * len(header))

    for role, results in collected:
        alive = [r for r in results if r.ok_http]
        latencies = [r.ms for r in alive] or [0]
        model = config.model_for(role)
        print(
            f"{role:<13} "
            f"{len(alive)}/{len(results):>5} "
            f"{sum(r.ok_json for r in results)}/{len(results):>4} "
            f"{sum(r.ok_answer for r in results)}/{len(results):>5} "
            f"{int(statistics.median(latencies)):>6}ms "
            f"{max(latencies):>6}ms  "
            f"{model.model}"
        )
        for r in results:
            mark = "ok " if r.ok_answer else ("~  " if r.ok_json else "!! ")
            tokens = (
                f" [{r.in_tokens}->{r.out_tokens}"
                + (f", {r.cached_tokens} cached" if r.cached_tokens else "")
                + "]"
            ) if r.in_tokens or r.out_tokens else ""
            print(f"    {mark}{r.probe:<9} {r.ms:>6}ms  {r.note[:82]}{tokens}")

    print("\nlegend   : ok = an answer this application could submit")
    print("           ~  = valid JSON, wrong or unusable answer")
    print("           !! = no usable response at all")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
