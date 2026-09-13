"""Record a verified widget write; durable learning still waits for submit proof."""
from __future__ import annotations
from typing import TYPE_CHECKING
from .answer_selection import AnswerDecision

if TYPE_CHECKING:
    from .engine import FormEngine


def record_answer(engine: FormEngine, decision: AnswerDecision) -> None:
    field, answer, chosen_meta = decision.field, decision.answer, decision.metadata
    engine.db.record_field(
        engine.job.job_id,
        engine.site_name,
        engine.page.url,
        field.label,
        field.kind,
        "***" if field.kind == "password" else answer,
        "FILLED",
    )
    if field.kind != "password":
        engine._queue_learning_candidate(field, str(answer), chosen_meta)
        print(f"      [FEEDBACK] staged until Submit proof: {field.label}")
    display_answer = "***" if field.kind == "password" else answer
    print(f"      ✓ {field.label}: {display_answer}")
