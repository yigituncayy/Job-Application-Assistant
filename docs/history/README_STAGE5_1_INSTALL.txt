LinkedIn Apply Assistant — Stage 5.1 Production-Hardened Cumulative Update
============================================================================

INSTALL
-------
1. Close the running assistant.
2. Extract this ZIP over the existing project root, for example:

       C:\linkedin_apply_assistant_v31\

3. Allow overwrite when Windows asks.
4. Do NOT delete your existing data\ directory or databases.
5. Older Stage 1–5 AI update ZIPs are not required after applying this package.

IMPORTANT
---------
- ai.enabled remains FALSE until live Groq smoke checks are completed.
- source_repair.enabled remains FALSE. Runtime AI recovery/learning should be
  enabled and observed before source self-repair is turned on.
- GROQ_API_KEY stays in the Windows environment only. No API key is included.
- Easy Apply protected files are not changed by this package.

WHAT STAGE 5.1 HARDENS
----------------------
- Real patch candidates retain ATS/host/stage/code-version/evidence context.
- Open patch candidates deduplicate at write time by structural defect + ATS +
  code version, so repeated defects do not create an unbounded queue.
- Patch maintenance hydrates its planning context from linked incident rows.
- ATS -> adapter file targeting uses an explicit allowlisted map rather than
  deriving a filename from arbitrary ATS text.
- External engine source version is content-hashed and linked to incidents and
  patch health.
- Model-authored executable Python reproduction tests are no longer accepted
  for automatic promotion. Reproduction uses a bounded declarative DSL.
- Patched source is statically screened before any staged tests execute.
- Test subprocesses are launched without provider keys/tokens and with a
  no-network test flag.
- Actual changed-set checks compare manifests and catch added/deleted files.
- Multi-file promotion restores already-written files if a later write fails.
- Patch artifacts redact Bearer/API-key/token-like secrets.
- Planner usage is persisted to the AI repair DB.
- Patch health can record recurrence on the promoted code version.

SUPPORTED DECLARATIVE REPRODUCTION
----------------------------------
Current safe kinds:
- source_assertion
- ast_assertion

If a structural defect cannot be represented by these safe kinds, the patch is
kept proposal-only rather than executing model-written Python.

ACTIVATION ORDER AFTER INSTALL
------------------------------
1. Keep ai.enabled=false initially.
2. Run:
       python tools\ai_live_smoke.py --config-check
       python tools\ai_live_smoke.py --qwen-text
       python tools\ai_live_smoke.py --qwen-vision
       python tools\ai_live_smoke.py --gpt-schema
3. If live smoke passes, set ai.enabled=true.
4. Keep source_repair.enabled=false for the first real External runs so runtime
   recovery + verified learning can be observed safely.
5. Inspect learned incidents/repairs.
6. Only then enable source_repair.enabled=true. Auto-promotion still obeys all
   fail-closed gates and HIGH-risk patches remain proposal-only.

PATCH MAINTENANCE
-----------------
    python tools\ai_patch_maintenance.py --list
    python tools\ai_patch_maintenance.py --show <patch_id>
    python tools\ai_patch_maintenance.py --dry-run <patch_id>
    python tools\ai_patch_maintenance.py --process-one
    python tools\ai_patch_maintenance.py --rollback <patch_id>

VERIFICATION STATUS IN THIS BUILD ENVIRONMENT
---------------------------------------------
- All packaged Python files compile successfully.
- New Stage 5.1 standalone hardening tests: 10 passed.
- New repair DB migration/dedup/hydration smoke: passed.
- No live Groq calls were made.

The uploaded Stage 5 archive is a cumulative UPDATE overlay, not the original
complete v31 repository. Therefore the full historical External/Easy regression
suite cannot be honestly re-run in this build environment because unchanged
base modules/tests are not present here. A final full-project merge/regression
requires the user's current full project ZIP.
