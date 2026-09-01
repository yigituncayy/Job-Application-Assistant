$ErrorActionPreference = "Stop"

[Environment]::SetEnvironmentVariable("LOCAL_AI_ENABLED", "1", "User")
[Environment]::SetEnvironmentVariable(
    "LOCAL_AI_ALLOW_SLOW_FALLBACK", "1", "User"
)
[Environment]::SetEnvironmentVariable(
    "OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1", "User"
)
[Environment]::SetEnvironmentVariable("OLLAMA_MODEL", "qwen3:4b", "User")

Write-Host "Yerel AI bilincli yavas-fallback olarak etkinlestirildi: qwen3:4b"
if (Get-Command "ollama" -ErrorAction SilentlyContinue) {
    Write-Host "Kurulu Ollama modelleri:"
    & ollama list
    Write-Host "qwen3:4b listede yoksa bir kez: ollama pull qwen3:4b"
}
else {
    Write-Warning "Ollama komutu bulunamadi. Yerel yedek, Ollama calisana kadar atlanir."
}
Write-Host "Programi ve acik terminali kapatip yeniden ac."
