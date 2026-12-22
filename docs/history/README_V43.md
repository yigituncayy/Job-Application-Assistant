LinkedIn Apply Assistant v4.3
SUCCESS DETECTION + ACCOUNT CREATION + SHORTLIST LOCAL FALLBACK
===============================================================

Bu patch v4.2 tabanı üstüne hazırlanmıştır.
Easy Apply core'a dokunmaz.

1) EXTERNAL BAŞVURU BİTTİĞİNİ ARTIK ÇOKLU SİNYALLE ANLAR
---------------------------------------------------------
Eski sistem birkaç literal "thank you/application submitted" cümlesine
fazla bağımlıydı. Final submit sonrası sayfa değişse bile bunu kaçırıp
"action not found" / manual checkpoint'e düşebiliyordu.

Yeni SubmissionSuccessDetector şu sinyalleri birlikte kullanır:

- güçlü teşekkür / application received metni
- Avrupa dillerindeki confirmation metinleri
- success/thank-you/confirmation URL değişimi
- sayfa title değişimi
- confirmation/reference ID
- final submit sonrası application form'un kaybolması
- popup/application penceresinin final submit sonrası kapanması
- iframe içindeki confirmation text
- görünür validation/server error sinyalleri

English + German + Dutch + French + Italian + Spanish + Portuguese + Polish +
Czech + Danish + Swedish + Norwegian + Finnish + Estonian + Latvian +
Lithuanian confirmation ifadeleri eklendi.

Örnek:
  "Vielen Dank für Ihre Bewerbung"
  "Ihre Bewerbung ist eingegangen"
  "Merci pour votre candidature"
  "Grazie per la candidatura"
  "Bedankt voor uw sollicitatie"
  vb.

Final submit sonrası:
- confirmed -> LOCAL_SUBMITTED
- kuvvetli ama tam olmayan çoklu sinyal -> probable SUBMITTED + metadata
- validation error -> form doldurma döngüsüne geri dön
- belirsiz -> job'u sonsuza kadar bekletme

German final CTA:
  Senden
  Abschicken
de destekleniyor.

2) TARGETCLOSEDERROR / SEKME KAPANMASI
--------------------------------------
Manual checkpoint sırasında sekme kullanıcı tarafından kapatılırsa:

TargetClosedError: Target page, context or browser has been closed

artık bütün local batch için "unhandled error" değildir.

Sadece o job:
  LOCAL_SKIPPED

olur ve sıradaki job'a geçilir.

3) ZORUNLU ÜYELİK / HESAP OLUŞTURMA
------------------------------------
Yeni AccountFlowManager:

Öncelik:
1. Apply as guest
2. Continue without account
3. Apply manually
4. mevcut kayıtlı hesapla login
5. site gerçekten zorunlu tutuyorsa hesap oluştur

Otomatik hesap oluşturma default:
  local_fallback.auto_create_mandatory_accounts = true

Account formunda güvenli şekilde:
- email
- first name
- last name
- password
- confirm password
- required terms/privacy consent
doldurulur.

Optional marketing checkbox'ları otomatik açılmaz.

CAPTCHA / MFA / 2FA / email verification BYPASS EDİLMEZ.

E-mail verification gerekiyorsa:
  LOCAL_MANUAL_REQUIRED
olarak işaretlenir ve diğer job'lar çalışmaya devam eder.

Bu aşamayı tamamen otomatik yapmak için ileride Gmail API OAuth entegrasyonu
eklenebilir; mevcut patch mail güvenlik mekanizmasını bypass etmez.

4) CREDENTIAL VAULT
-------------------
Otomatik oluşturulan ATS hesap şifreleri plaintext JSON olarak tutulmaz.

Windows'ta:
  DPAPI (CryptProtectData)

ile current Windows user'a bağlı şekilde şifrelenir.

Vault:
  data/external_runtime/credential_vault.json

Password terminale/log'a yazılmaz.

Aynı host tekrar gelirse oluşturulan hesap yeniden kullanılabilir.

Güvenli listeleme:
  python external_manage.py accounts

Sadece:
- host
- email
- status
- timestamp

gösterir; şifreyi göstermez.

5) WORKDAY
----------
Workday artık kendi eski "manual login required" mantığını taşımıyor.
Shared AccountFlowManager kullanır.

Guest/manual route varsa onu seçer.
Zorunlu account varsa vault hesabını oluşturur/reuse eder.
Email verification gerekiyorsa manual-required bırakıp diğer job'a geçer.

6) SHORTLIST SCRAPING FAILED -> LOCAL HANDOFF
----------------------------------------------
Gerçek hosted Shortlist'te görülen:

  Prefill failed (500): {"error":"Scraping failed"}

Workday/BambooHR/custom URL'leri artık Shortlist'te sonsuza kadar PREFILL_FAILED
olarak bırakmak zorunda değil.

LinkedIn External Shortlist route:
  scraping failed
  -> LOCAL_PENDING
  -> aynı External local Playwright motoru

Shortlist Manual Center / Shortlist Autopilot:
  scraping failed
  -> data/external_apply.db içine LOCAL_PENDING handoff

Bunlar External modu çalıştığında local motor tarafından işlenir.

Yani Shortlist server'ın scraper'ı bir URL'de başarısız olsa bile URL kaybolmaz.

7) SECURITY CHALLENGE DİLLERİ
------------------------------
Email verification / 2FA detection German/French/Italian/Spanish/Dutch vb.
ifadelerle genişletildi.

Bunlar otomatik bypass edilmez.

8) CONFIG
---------
Yeni local_fallback ayarları:

  post_submit_confirmation_seconds: 24
  auto_create_mandatory_accounts: true
  account_verification_mode: manual_continue

Shortlist:
  local_handoff_on_scrape_failure: true

9) TEST
-------
Compile + mevcut v3.x/v4.x regression suite:

75 tests -> OK

Yeni v4.3 regression:
- German thank-you confirmation
- success URL + form disappearance
- visible validation error false-positive prevention
- final submit sonrası closed window probable success
- password generation policy
- DPAPI-vault compatible roundtrip
- plaintext password'ın JSON'da bulunmaması
- Shortlist scrape failure local handoff

10) KURULUM
-----------
ZIP içeriğini doğrudan:

C:\linkedin_apply_assistant_v31\

üzerine overwrite et.

Sonra:
  self_test.bat

External:
  start.bat -> 2

Shortlist Auto:
  start.bat -> 3

Account listesi:
  .venv\Scripts\python.exe external_manage.py accounts

NOT
---
Bu patch account oluşturmayı mümkün olduğunca otomatikleştirir ama
CAPTCHA/MFA/e-mail verification gibi güvenlik kontrollerini bypass etmez.
Tam otomatik verification için en doğru sonraki aşama Gmail API OAuth ile
yalnız verification mail'lerini okuyacak ayrı bir modüldür.
