# v3.2.0 External Integration

- Process-isolated launcher: Easy Apply / External Apply.
- Existing Easy Apply core preserved byte-for-byte.
- Dedicated `data/external_apply.db` tracking DB.
- LinkedIn external scanner preserving user filters; removes only Easy Apply filter in external mode.
- Disposable-tab external URL resolver.
- ATS router with Shortlist and local fallback routes.
- Direct Shortlist MCP client through `mcp-remote`; no Continue/Groq runtime dependency.
- Direct-tool + aggregate-tool Shortlist adapter compatibility.
- Queue -> prefill -> review -> approve -> optional start applying workflow.
- Isolated local ATS fallback based on the previously tested External Apply Pro engine.
- Local fallback canonical profile updated: NORTHWIND through May 2026, German A1, total experience 3, notice 0.
- Generic total work-experience questions hard-resolve to numeric 3 instead of becoming a skill/Yes-No answer.
- Local current-employment answer derives from actual `is_current` records.
- Debug/output stored only under external-specific paths.
