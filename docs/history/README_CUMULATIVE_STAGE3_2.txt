LinkedIn Apply Assistant — CUMULATIVE AI UPDATE through Stage 3.2
==================================================================

INSTALL
-------
Extract this ZIP directly over your CURRENT project root, for example:

    C:\linkedin_apply_assistant_v31\

Allow overwrite when Windows asks.

YOU DO NOT NEED TO APPLY:
- Stage 2
- Stage 2.1
- Stage 2.2
- Stage 3
- Stage 3.1
- Stage 3.2

separately. Their latest received/tested bytes have been consolidated here.

INCLUDED
--------
- Latest Stage 3.2 AI provider/router/budget/agent/vision stack
- Latest Stage 3.2 observer/executor/types/config/prompts/progress
- Recommended model config module
- Manual Groq smoke tool
- Latest AI tests included by Stage 3.2
- Stage 2.2 External-only form_engine.py helper required for real frame-aware
  AI observation/execution
- Stage 2.2 boundary test that was not superseded

NOT TOUCHED BY THIS UPDATE
--------------------------
- Easy Apply files
- app/external/runner.py
- external_config.json

IMPORTANT ABOUT STAGE 1
-----------------------
The original Stage 1 foundation artifact itself was never provided as a real ZIP
in this chat. Therefore exact tested Stage-1-only files such as memory.py,
knowledge.py and patch_safety.py cannot be honestly reconstructed here.

The Stage 3.2 runtime/provider/smoke stack included in this ZIP does not import
those files yet, so the Groq smoke tests can be run after installing this ZIP.

Before Stage 4 verified-learning integration, obtain/include the exact Stage 1
foundation files from Claude (or have Claude include their latest exact bytes in
the Stage 4 cumulative package). Do NOT substitute fabricated replacements.

GROQ SMOKE TEST
---------------
From project root:

    python tools\ai_live_smoke.py --config-check
    python tools\ai_live_smoke.py --qwen-text
    python tools\ai_live_smoke.py --qwen-vision
    python tools\ai_live_smoke.py --gpt-schema

GROQ_API_KEY is read from the Windows environment; do not put it in source.

CURRENT STATUS
--------------
This package stops at Stage 3.2.
The AI provider/agent is NOT yet wired into app/external/runner.py.
That integration is Stage 4.
