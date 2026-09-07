# Yedek saglayici anahtarlarini kullanici ortamina yazar.
#
# Neden ayri hesaplar: gonderilen rotalarin besi tek bir GROQ_API_KEY okuyor,
# yani tek bir 429 ayni anda fast ve heavy'yi birden dusuruyordu. Buradaki her
# anahtar ayri bir sirket, ayri bir kota kovasi. Kaskadda hicbir ardisik rota
# ayni anahtari kullanmiyor, o yuzden bir reddin hemen ardindaki rota baska bir
# hesaba ait ve aninda cevap veriyor.
#
# Buradaki her sey ucretsiz alinir ve varsayilan modeliyle ucretsiz calisir.
# Karti olan bir yedek kurulmayan bir yedektir, kurulmayan yedek de onlemesi
# gereken manuel durmanin ta kendisidir.
#
# Ucretsiz olmak yetmiyor: Z.ai burdaydi ve cikarildi. Dogru cevap veriyordu,
# ama 26.9 saniye p50 ile. Bir alanin tum butcesi 75 saniye.
#
# Anahtar ekrana, config dosyasina veya proje klasorune yazilmaz.
# Bir saglayiciyi atlamak icin bos birakip ENTER'a bas.

$ErrorActionPreference = "Stop"

$providers = @(
    @{
        Name    = "NVIDIA NIM"
        Key     = "NVIDIA_API_KEY"
        Model   = "NVIDIA_MODEL"
        Default = "nvidia/nemotron-3-super-120b-a12b"
        Url     = "https://build.nvidia.com"
        Note    = "Kart yok, suresi dolmuyor. gpt-oss-120b orada emekli (410)."
    }
    @{
        Name    = "OpenRouter"
        Key     = "OPENROUTER_API_KEY"
        Model   = "OPENROUTER_MODEL"
        Default = "minimax/minimax-m3:free"
        Url     = "https://openrouter.ai/keys"
        Note    = "':free' havuzu. Bakiyesiz 50 istek/gun, 20 istek/dk."
    }
    @{
        Name    = "Alibaba (Qwen)"
        Key     = "DASHSCOPE_API_KEY"
        Model   = "DASHSCOPE_MODEL"
        Default = "qwen3.6-coder"
        Url     = "https://bailian.console.alibabacloud.com"
        Note    = "Yeni hesap kotasi, 90 gun. Suresi dolan tek yedek bu."
    }
    @{
        Name    = "Hugging Face"
        Key     = "HUGGINGFACE_API_KEY"
        Model   = "HUGGINGFACE_MODEL"
        Default = "Qwen/Qwen3.8-27B:ovhcloud"
        Url     = "https://huggingface.co/settings/tokens"
        Note    = "Router jeton basina ucretlenir; varsayilan id 0/0 fiyatli OVH rotasina sabitli."
    }
)

Write-Host ""
Write-Host "Ucretsiz yedek AI saglayicilari" -ForegroundColor Cyan
Write-Host "Atlamak istedigin saglayicida bos birakip ENTER'a bas."
Write-Host ""

$installed = @()

foreach ($p in $providers) {
    $existing = [Environment]::GetEnvironmentVariable($p.Key, "User")
    $state = if ([string]::IsNullOrWhiteSpace($existing)) { "yok   " } else { "KURULU" }
    Write-Host ("{0,-16} [{1}]  {2}" -f $p.Name, $state, $p.Url)
    Write-Host ("                          {0}" -f $p.Note) -ForegroundColor DarkGray

    $secure = Read-Host ("  {0}" -f $p.Key) -AsSecureString
    $bstr = [IntPtr]::Zero
    $plain = $null
    try {
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
        if (-not [string]::IsNullOrWhiteSpace($plain)) {
            # Bastaki/sondaki bosluk canli cagriya kadar gorunmeyen bir arizadir:
            # config "kurulu" der, saglayici 401 doner.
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

if ($installed.Count -eq 0) {
    Write-Host "Hicbir anahtar girilmedi, hicbir sey degismedi." -ForegroundColor Yellow
}
else {
    Write-Host ("Kurulan: {0}" -f ($installed -join ", ")) -ForegroundColor Cyan
    Write-Host "Programi ve acik terminali kapatip yeniden ac."
    Write-Host "Sonra dogrula:  python tools/ai_live_smoke.py --fallbacks"
}
