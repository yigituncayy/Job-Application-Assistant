LinkedIn Apply Assistant v3.5 — SHORTLIST CENTER FIX

This patch is intentionally small. It does NOT touch Easy Apply core files.

FIXED
=====

1) search_jobs required `context`
---------------------------------
Your hosted Shortlist endpoint has a 10-tool aggregate schema where search_jobs
requires a context field. v3.3/v3.4 mapped query/location/etc. but the custom
search method skipped the generic context builder.

v3.5 now builds context from the actual runtime schema:
- string context
- object context
- nested required context fields
- future context/metadata field-name variants

2) manage_profile / update_questions required `context`
--------------------------------------------------------
Base Profile Sync option [8] failed for the same reason.
v3.5 injects a schema-compatible context for update_application_questions.

3) get_profile context
----------------------
Profile view also uses the same compatibility layer, so an aggregate endpoint
requiring context no longer breaks profile reads.

4) Generic aggregate action compatibility
------------------------------------------
Action-branch discovery now prefers a specific oneOf/anyOf/allOf branch before
a broad root action enum. This is safer for hosted schemas that expose both.

5) Shortlist Center no longer exits on one MCP error
-----------------------------------------------------
Menu operations are wrapped independently.
A failed search/profile sync/prefill/etc. prints the error and RETURNS TO MENU.
The whole Shortlist Center process no longer closes just because one endpoint
call failed.

6) Endpoint self-check
----------------------
New menu option:
[9] Endpoint self-check / schema mapping

It shows which real hosted tool/action is used for:
- search_jobs
- update_application_questions
- get_profile
- add_to_queue
- get_queue
- prefill_job
- get_job_details
- approve_job
- approve_all
- start_applying
- application progress

It also prints required fields and the detected context type.

7) Profile view
---------------
New menu option:
[10] Shortlist profile'ı göster

8) Search-result parser hardened
--------------------------------
Supports:
- documented numbered Shortlist output
- JSON/structured-ish output
- URL fallback if hosted response formatting changes

9) Queue context
----------------
URLs pasted in Shortlist Center now carry a source/title/company/location
context too.

TESTS
=====
Merged v3.2 + v3.3 + v3.4 + v3.5 code was compiled and tested.

30 tests: OK

New regression tests explicitly cover:
- search_jobs required object context
- update_questions required string context
- get_profile required context
- queue required context
- endpoint diagnostics
- JSON search result parsing

INSTALL
=======
Copy this ZIP over:
C:\linkedin_apply_assistant_v31\

Overwrite only included files.

Then run:
self_test.bat

FIRST LIVE CHECK
================
start.bat
-> 3 Shortlist Center

On startup you should see SHORTLIST ENDPOINT SELF-CHECK.

Then try:
9  -> endpoint self-check
8  -> Base profile sync
10 -> profile view
1  -> job search

If a hosted Shortlist call still fails, the Center MUST stay open and return to
the menu. Send the self-check output plus:
data\external_debug\shortlist_tools.json
for exact endpoint-specific adaptation.
