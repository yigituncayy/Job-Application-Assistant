$ErrorActionPreference = "Stop"

Write-Host "Gmail triyaji icin baglanti bilgileri kaydedilecek."
Write-Host "Bilgiler kullanici ortam degiskenine yazilir; proje klasorune veya"
Write-Host "config dosyasina yazilmaz, ekrana basilmaz."
Write-Host ""
Write-Host "ONEMLI: Normal Google sifresi IMAP'te calismaz."
Write-Host "  1) 2 Adimli Dogrulama acik olmali"
Write-Host "  2) https://myaccount.google.com/apppasswords adresinden 16 haneli"
Write-Host "     bir uygulama sifresi olustur"
Write-Host ""

$address = Read-Host "Gmail adresi"
if ([string]::IsNullOrWhiteSpace($address)) {
    throw "Bos adres kaydedilemez."
}

$securePassword = Read-Host "16 haneli uygulama sifresi" -AsSecureString
$bstr = [IntPtr]::Zero
$plainPassword = $null

try {
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
    $plainPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    if ([string]::IsNullOrWhiteSpace($plainPassword)) {
        throw "Bos sifre kaydedilemez."
    }
    # Google sifreyi dortlu gruplar halinde gosterir; bosluklarla yapistirilan
    # deger IMAP tarafindan yanlis sifre olarak reddedilir.
    $cleaned = $plainPassword -replace "\s", ""
    if ($cleaned.Length -ne 16) {
        Write-Host ""
        Write-Host "UYARI: Girilen deger $($cleaned.Length) hane. Uygulama sifreleri 16 hanedir."
        Write-Host "Yine de kaydediliyor; calismazsa yeniden olustur."
    }
    [Environment]::SetEnvironmentVariable("GMAIL_ADDRESS", $address.Trim(), "User")
    [Environment]::SetEnvironmentVariable("GMAIL_APP_PASSWORD", $cleaned, "User")
}
finally {
    if ($bstr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    $plainPassword = $null
    $cleaned = $null
    $securePassword = $null
}

Write-Host ""
Write-Host "GMAIL_ADDRESS ve GMAIL_APP_PASSWORD kullanici ortaminda ayarlandi."
Write-Host "Acik terminali kapatip yeniden ac, sonra:"
Write-Host "    python mail_main.py --check"
