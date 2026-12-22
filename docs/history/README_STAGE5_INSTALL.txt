LinkedIn Apply Assistant — STAGE 5 CUMULATIVE INSTALL
=====================================================

Complete cumulative update, Stage 1 through Stage 5. You do NOT need any
earlier AI ZIP installed. Extract over your project root and overwrite.

Easy Apply remains untouched: all 8 manifest files byte-identical, and no Easy
Apply file imports AI code.


1. WHAT STAGE 5 ADDS
--------------------
Two things:

  a) FIXES the Stage 4 repair writer. Learned repairs are now genuinely
     replayable, which is what makes the zero-token loop actually work.

  b) Adds VERIFIED SOURCE SELF-REPAIR: a structural failure the AI recovers
     from can propose a source fix, which is staged in isolation, proven with a
     reproduction test, gated, and only then promoted.

Both ship with the source-repair master switch OFF.


2. BEFORE YOU START
-------------------
Back up your project, or commit your current state.

Files this ZIP REPLACES (External only):

    app/external/local_fallback.py
    app/external/local_engine/answer_engine.py
    app/external/local_engine/form_engine.py
    app/external/external_config.json

Everything else is new or an AI-package update.

PRESERVE these if they exist — they are your data, not code:

    data/ai_repair.db
    data/ai_patch_backups/
    data/ai_patch_artifacts/

Do not delete ai_patch_backups: it is what makes a promoted patch reversible.


3. INSTALL AND VERIFY
---------------------
Extract over the project root, then:

    python verify_easy_core.py
        -> expect 8/8 OK

    python -m pytest tests -q --ignore=tests/test_simple_flow.py
        -> expect 606 passed

No API key needed. The suite makes no network calls.


4. THE REPAIR WRITER FIX (IMPORTANT)
------------------------------------
Stage 4 stored repair plans that could never rebind, so every recurrence fell
through to a model call. Stage 5 stores SEMANTIC steps captured at execution
time:

    normalized field label + kind
    option text
    button role + text
    key / direction

instead of ephemeral ids or raw selectors. Stored plans carry
repair_version = 2.

Any Stage 4 repair rule already in your ai_repair.db is legacy format. It will
be rejected safely on lookup, penalized, and fall through to AI — no crash. It
will be replaced the next time that incident is recovered and learned. If you
want a clean start, delete data/ai_repair.db.


5. SOURCE SELF-REPAIR — OFF BY DEFAULT
--------------------------------------
In external_config.json:

    "source_repair": { "enabled": false, ... }

With this false, nothing in the system will ever modify your source. Stage 5
still records structural candidates for later review.

To enable, set enabled: true. Then:

    auto_promote_medium_risk: true    (default)

means a MEDIUM-risk External fix may promote automatically, but ONLY when every
gate passes. HIGH risk is proposal-only, always.


6. WHAT CAN AND CANNOT BE PATCHED
---------------------------------
MEDIUM (auto-promotable):
    ATS adapters, form_engine, dom_utils, answer_engine, models/utils helpers

HIGH (proposal-only, forever):
    local_fallback.py, runner.py, submission_state, credential/account modules,
    External DB core, ALL AI machinery, config, any unknown path

NEVER (rejected outright):
    every Easy Apply file, verify_easy_core.py, easy_core_manifest.json,
    main.py, the patch manager and patch safety modules themselves

An unknown path defaults to HIGH. The model's own risk claim is ignored;
Python's classifier decides.

Not every recovery becomes a code change. Language aliases, option synonyms,
bad stored answers, transient network errors and security checkpoints are data
or manual problems and are rejected before the planner ever runs.


7. THE GATE CHAIN
-----------------
A MEDIUM patch promotes only when ALL of these PASS:

    G1  PATH_POLICY               G8  FULL_EXTERNAL_REGRESSION
    G2  STATIC_SAFETY             G9  ALL_AI_TESTS
    G3  PATCH_SIZE                G10 EASY_INTEGRITY
    G4  PY_COMPILE                G11 PROTECTED_CHANGED_SET
    G5  REPRO_FAILS_BEFORE        G12 NO_UNEXPECTED_FILES
    G6  REPRO_PASSES_AFTER        G13 NO_DEPENDENCY_CHANGE
    G7  TARGETED_TESTS            G14 BACKUP_READY

A gate that cannot RUN is UNAVAILABLE, and UNAVAILABLE blocks exactly like
FAIL. An empty gate report cannot pass. There is no skip flag.

G5/G6 are the load-bearing pair: the generated reproduction test must FAIL on
current code and PASS with the patch. If it already passes, the defect is not
proven and the candidate is marked UNREPRODUCED.


8. THE MAINTENANCE TOOL
-----------------------
Patch planning never runs during a live recovery. Candidates are queued and
processed between jobs, or manually:

    python tools\ai_patch_maintenance.py --list
    python tools\ai_patch_maintenance.py --show <patch_id>
    python tools\ai_patch_maintenance.py --dry-run <patch_id>
    python tools\ai_patch_maintenance.py --process-one
    python tools\ai_patch_maintenance.py --rollback <patch_id>

--dry-run runs every gate and reports what WOULD happen. It never promotes.
Start there.


9. ROLLBACK
-----------
Every promotion backs up the originals to:

    data/ai_patch_backups/<patch_id>/

    python tools\ai_patch_maintenance.py --rollback <patch_id>

If you edited a patched file yourself after promotion, rollback REFUSES rather
than overwriting your work, and reports ROLLBACK_CONFLICT.

A promoted patch does not hot-reload. It takes effect on the next External run.


10. LIVE MODEL CHECKS (STILL PENDING)
-------------------------------------
No live Groq call has been made during development.

    setx GROQ_API_KEY "your-key-here"      (then open a NEW terminal)

    python tools\ai_live_smoke.py --config-check     (offline, no HTTP)
    python tools\ai_live_smoke.py --qwen-text
    python tools\ai_live_smoke.py --qwen-vision
    python tools\ai_live_smoke.py --gpt-schema

qwen/qwen3.6-27b is a PREVIEW model; unavailable is a normal fallback.
Recommended order: verify smoke checks -> enable ai.enabled -> run normally for
a while -> only then consider source_repair.enabled.


11. KILL SWITCHES
-----------------
    ai.enabled = false                       everything off
    ai.source_repair.enabled = false         no source patching, learning still on
    ai.source_repair.auto_promote_medium_risk = false
                                             plans and gates, but never writes

DB/knowledge learning keeps working with source repair disabled.
