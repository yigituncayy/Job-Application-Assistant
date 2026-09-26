"""Preview external career evidence, optionally ask a configured real model.

No browser, employer submission, answer-memory writes or training jobs.
Default is offline; --live makes one normal API request with professional
facts only, using the production planner's prompt and compact payload.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.external.local_engine.ai.form_context import prepare_payload
from app.external.local_engine.ai.form_contract import COMPACT_FORM_SYSTEM_PROMPT, prose_box_brief
from app.external.local_engine.ai.runtime_payload import compact_form_payload_for_provider


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--role", default="heavy")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--job-title", default="")
    parser.add_argument("--company", default="")
    parser.add_argument("--job-description", default="")
    args = parser.parse_args()
    profile = json.loads((ROOT / "app/external/profile.json").read_text(encoding="utf-8"))
    applicant = {key: profile[key] for key in (
        "work_experience", "education", "skills_years", "certifications",
    )}
    applicant["career_knowledge"] = json.loads(
        (ROOT / "app/external/career_knowledge.json").read_text(encoding="utf-8")
    )
    job = {"title": args.job_title, "company": args.company, "description": args.job_description}
    prepared, _ = prepare_payload(
        form_state={}, current_field={"label": args.question, "kind": "textarea", "intent_hint": "UNKNOWN"},
        facts={}, applicant=applicant, job=job, host="", ats="", rejected=[], manifest=None,
    )
    payload = compact_form_payload_for_provider(prepared.payload, args.role, force=True)
    result = {"question": args.question, "payload": payload}
    if args.live:
        from ai_live_smoke import live_ai_config
        from app.external.local_engine.ai.provider import OpenAICompatibleProvider
        config, source = live_ai_config()
        model = config.model_for(args.role)
        if model is None:
            parser.error(f"No model configured for {args.role}")
        model = replace(model, response_mode="json_object")
        provider = OpenAICompatibleProvider(model, max_retries=0)
        response = provider.complete([
            {"role": "system", "content": COMPACT_FORM_SYSTEM_PROMPT + prose_box_brief(job, applicant, {}, question=args.question)},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ], difficult=True, max_tokens=max(1100, model.max_completion_tokens), has_image=False)
        result.update(model=model.model, config=source, response=response.json())
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
