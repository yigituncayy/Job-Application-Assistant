$ErrorActionPreference = "Stop"

[Environment]::SetEnvironmentVariable("LOCAL_AI_ENABLED", "0", "User")
[Environment]::SetEnvironmentVariable(
    "LOCAL_AI_ALLOW_SLOW_FALLBACK", "0", "User"
)

Write-Host "Yerel AI devre disi birakildi. Yeni terminalde local_backup kullanilmayacak."
Write-Host "Programi ve acik terminali kapatip yeniden ac."
