# Bagimsiz saglayici anahtarlarini kullanici ortamina yazar.
#
# Neden ayri hesaplar: gonderilen rotalarin besi tek bir GROQ_API_KEY okuyor,
# yani tek bir 429 ayni anda fast ve heavy'yi birden dusuruyordu. Buradaki her
# anahtar ayri bir sirket, ayri bir kota kovasi. Kaskadda hicbir ardisik rota
# ayni anahtari kullanmiyor, o yuzden bir reddin hemen ardindaki rota baska bir
# hesaba ait ve aninda cevap veriyor.
#
# Anahtar ekrana, config dosyasina veya proje klasorune yazilmaz.
# Bir saglayiciyi atlamak icin ENTER'a bas.

$ErrorActionPreference = "Stop"

$providers = @(
    @{ Name = "Z.ai (GLM)";        Key = "ZAI_API_KEY";        Model = "ZAI_MODEL";        Default = "glm-5.3";       Url = "https://z.ai/manage-apikey/apikey-list" }
    @{ Name = "MiniMax";           Key = "MINIMAX_API_KEY";    Model = "MINIMAX_MODEL";    Default = "MiniMax-M3";    Url = "https://platform.minimax.io" }
    @{ Name = "Moonshot (Kimi)";   Key = "MOONSHOT_API_KEY";   Model = "MOONSHOT_MODEL";   Default = "kimi-k3";       Url = "https://platform.moonshot.ai/console/api-keys" }
    @{ Name = "Alibaba (Qwen)";    Key = "DASHSCOPE_API_KEY";  Model = "DASHSCOPE_MODEL";  Default = "qwen3.6-coder"; Url = "https://bailian.console.alibabacloud.com" }
    @{ Name = "DeepSeek";          Key = "DEEPSEEK_API_KEY";   Model = "DEEPSEEK_MODEL";   Default = "deepseek-v4-flash"; Url = "https://platform.deepseek.com/api_keys" }
)

Write-Host ""
Write-Host "Yedek AI saglayici anahtarlari" -ForegroundColor Cyan
Write-Host "Atlamak istedigin saglayicida bos birakip ENTER'a bas."
Write-Host ""

$installed = @()

foreach ($p in $providers) {
    $existing = [Environment]::GetEnvironmentVariable($p.Key, "User")
    $state = if ([string]::IsNullOrWhiteSpace($existing)) { "yok" } else { "KURULU" }
    Write-Host ("{0,-18} [{1}]  {2}" -f $p.Name, $state, $p.Url)

    $secure = Read-Host ("  {0}" -f $p.Key) -AsSecureString
    $bstr = [IntPtr]::Zero
    $plain = $null
    try {
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
        if (-not [string]::IsNullOrWhiteSpace($plain)) {
            [Environment]::SetEnvironmentVariable($p.Key, $plain.Trim(), "User")
            $currentModel = [Environment]::GetEnvironmentVariable($p.Model, "User")
            if ([string]::IsNullOrWhiteSpace($currentModel)) {
                [Environment]::SetEnvironmentVariable($p.Model, $p.Default, "User")
            }
            $installed += $p.Name
            Write-Host ("  kaydedildi. model={0}" -f $p.Default) -ForegroundColor Green
        }
    }
    finally {
        if ($bstr -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
        $plain = $null
        $secure = $null
    }
    Write-Host ""
}

# DeepSeek V97'den beri anahtarin varligiyla acilmiyor: acik bir switch istiyor.
# Anahtari yeni kaydedildiyse istenen sey belli, o yuzden switch'i de aciyoruz.
if ($installed -contains "DeepSeek") {
    [Environment]::SetEnvironmentVariable("ENABLE_DEEPSEEK", "1", "User")
    Write-Host "ENABLE_DEEPSEEK=1 ayarlandi." -ForegroundColor Green
}

if ($installed.Count -eq 0) {
    Write-Host "Hicbir anahtar girilmedi, hicbir sey degismedi." -ForegroundColor Yellow
}
else {
    Write-Host ("Kurulan: {0}" -f ($installed -join ", ")) -ForegroundColor Cyan
    Write-Host "Programi ve acik terminali kapatip yeniden ac."
    Write-Host "Sonra dogrula:  python tools/ai_live_smoke.py --fallbacks"
}
