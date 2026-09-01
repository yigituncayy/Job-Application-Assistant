from __future__ import annotations

import re
from typing import Any

from .salary_policy import has_salary_question, salary_answer


def assess_prefill_risk(
    text: str,
    *,
    location: str,
    config: dict[str, Any],
) -> list[str]:
    auto = dict(config.get('shortlist_autopilot', {}))
    raw = str(text or '')
    lower = raw.casefold()
    reasons: list[str] = []

    for keyword in auto.get('risky_keywords') or []:
        if str(keyword).casefold() in lower:
            reasons.append(f'risk keyword: {keyword}')

    if re.search(r'\b(current\s+salary|current\s+compensation)\b', lower):
        reasons.append('current salary sorusu')

    if has_salary_question(raw):
        salary = salary_answer(raw, location, config.get('salary_policy', {}))
        if salary is None:
            reasons.append('salary currency/periyot güvenli eşleşmedi')

    currency_tokens = [str(x).upper() for x in auto.get('unsupported_salary_currencies') or []]
    upper = raw.upper()
    if has_salary_question(raw) and any(
        re.search(rf'\b{re.escape(cur)}\b', upper) for cur in currency_tokens
    ):
        reasons.append('desteklenmeyen salary currency')

    if re.search(
        r'\b(?:german|dutch|french|spanish|italian|polish)\b.{0,45}'
        r'\b(?:fluent|native|c1|c2|required|mandatory)\b',
        lower,
        re.S,
    ):
        reasons.append('yerel dil seviyesi sorusu')

    if re.search(
        r'\b(?:unanswered|required answer missing|needs input|manual input|human review)\b',
        lower,
    ):
        reasons.append('prefill eksik/manual işaretli')

    return list(dict.fromkeys(reasons))
