$ErrorActionPreference = "Stop"

Write-Host "DeepSeek anahtari guvenli kullanici ortam degiskenine kaydedilecek."
Write-Host "Anahtar ekrana, config dosyasina veya proje klasorune yazilmaz."

$secureKey = Read-Host "Yeni DeepSeek API key" -AsSecureString
$bstr = [IntPtr]::Zero
$plainKey = $null

try {
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
    $plainKey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    if ([string]::IsNullOrWhiteSpace($plainKey)) {
        throw "Bos API key kaydedilemez."
    }
    [Environment]::SetEnvironmentVariable(
        "DEEPSEEK_API_KEY", $plainKey.Trim(), "User"
    )
    [Environment]::SetEnvironmentVariable(
        "DEEPSEEK_MODEL", "deepseek-v4-flash", "User"
    )
    [Environment]::SetEnvironmentVariable(
        "DEEPSEEK_BASE_URL", "https://api.deepseek.com", "User"
    )
}
finally {
    if ($bstr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    $plainKey = $null
    $secureKey = $null
}

Write-Host "DeepSeek ortam ayarlari kaydedildi."
Write-Host "Programi ve acik terminali kapatip yeniden ac."
