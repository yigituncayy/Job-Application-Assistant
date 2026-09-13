# External form execution boundaries

This describes `app/external/local_engine/form_engine/`, not Easy Apply.

| Module | Responsibility | Result |
| --- | --- | --- |
| `fill_lifecycle.py` | Prepare the pass; reveal or rescue when ordinary fields run out | Completion state / observations |
| `filler.py` | Observe fields, choose cursor order, enforce repeat limits, count accepted writes | Filled count or checkpoint |
| `answer_selection.py` | Select an answer using the existing profile, policy, memory and AI order | `AnswerDecision` or re-observe |
| `answer_writing.py` | Write the selected answer and attempt recovery using observed validation evidence | Accepted `AnswerDecision`, optional deferral, or required-field checkpoint |
| `answer_recording.py` | Record the accepted widget write and stage learning | Field event and pending learning candidate |

`AnswerDecision` carries the field, answer, provenance metadata and AI-origin
flag together. A successful repair returns updated answer metadata; the caller
must record that returned decision, not its original selection.

The writer preserves existing authoritative-profile and policy exclusions from
AI repair. An optional failed write is deferred and returns `None`. A required
failed write raises `ManualCheckpoint`. Neither path records a successful
operation or increments the filled counter.

Recording a widget write does not establish that the employer accepted the
application. Learning remains staged until the existing submission-proof gate.
Password values remain masked in field records and excluded from learning.

Keep browser observation and cursor movement in the orchestrator. Keep
validation repair in the writer. Do not add submission decisions to the field
recorder. The modules are extracted responsibilities, not interchangeable
engines or a new policy layer.
