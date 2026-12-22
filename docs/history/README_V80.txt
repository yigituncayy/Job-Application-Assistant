EXTERNAL V80 - CLOUDFLARE + OLLAMA FAILOVER
============================================

This is a delta-only update and must be applied over V79.

Provider order for unresolved text/form questions:
  Groq fast -> Groq heavy -> Gemini -> Gemini Lite -> Groq Compound
  -> Cloudflare Workers AI -> local Ollama -> manual

Cloudflare setup (Windows, new terminal required after setx):
  setx CLOUDFLARE_ACCOUNT_ID "YOUR_ACCOUNT_ID"
  setx CLOUDFLARE_API_TOKEN "YOUR_API_TOKEN"

Optional overrides:
  setx CLOUDFLARE_MODEL "@cf/meta/llama-3.1-8b-instruct-fast"
  setx OLLAMA_MODEL "qwen3:4b"
  setx OLLAMA_BASE_URL "http://127.0.0.1:11434"

Local Ollama is enabled by default and is contacted only after every earlier
text provider is unavailable/rate-limited. If no compact chat model is
installed, install qwen3:4b in Ollama. To opt out intentionally:
  setx LOCAL_AI_ENABLED "0"

No API key, account id, database, profile, CV or debug artifact is included in
this ZIP. Credentials are resolved only from environment variables at runtime.

V80 also preserves V79's compact FULL -> DELTA form context: repeated profile,
job text and already observed fields are not resent on every question.
