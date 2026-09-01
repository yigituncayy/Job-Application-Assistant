$ErrorActionPreference = "Stop"

Write-Host "Gemini anahtari guvenli kullanici ortam degiskenine kaydedilecek."
Write-Host "Anahtar ekrana, config dosyasina veya proje klasorune yazilmaz."

$secureKey = Read-Host "Yeni Gemini API key" -AsSecureString
$bstr = [IntPtr]::Zero
$plainKey = $null

try {
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
    $plainKey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    if ([string]::IsNullOrWhiteSpace($plainKey)) {
        throw "Bos API key kaydedilemez."
    }
    [Environment]::SetEnvironmentVariable(
        "GEMINI_API_KEY", $plainKey.Trim(), "User"
    )
    [Environment]::SetEnvironmentVariable(
        "GEMINI_MODEL", "gemini-3.7-flash", "User"
    )
    [Environment]::SetEnvironmentVariable(
        "GEMINI_LITE_MODEL", "gemini-3.1-flash-lite", "User"
    )
}
finally {
    if ($bstr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    $plainKey = $null
    $secureKey = $null
}

Write-Host "GEMINI_API_KEY, GEMINI_MODEL ve GEMINI_LITE_MODEL kullanici ortaminda ayarlandi."
Write-Host "Programi ve acik terminali kapatip yeniden ac."
