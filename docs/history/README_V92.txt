EXTERNAL V92 - SINGLE LIVE FORM MAP / QUESTION COVERAGE / PERFORMANCE
====================================================================

KURULUM
-------
Bu paket V91 uzerine uygulanacak DELTA pakettir.
ZIP'i proje kokune cikartin ve degisen dosyalarin uzerine yazilmasina izin verin.
Veritabani, profil, CV, debug kaydi veya API anahtari pakete dahil degildir.

MIMARI KOK DUZELTMELER
----------------------
1. Tek canli form haritasi ve tek yazar
   - Alanlari yalniz fill_visible_form sirayla yazar.
   - required/coverage/hard-submit denetimleri salt-okunurdur; profil, telefon,
     dosya ve consent rescue zincirini yeniden baslatmaz.
   - Ayni alanin yeniden render edilmesi ikinci tam DOM/provider turu acmaz.
   - Footer, newsletter, marketing ve login formlari basvuru kokunun disinda
     tutulur. Experis benzeri alt/yan iletisim formu basvuru sanilmaz.

2. Tum gorunen sorular icin kapsama kapisi
   - Required isareti olmasa bile gorunen radio/select/combobox/checkbox grubu
     ve uzun metin basvuru sorulari cevaplanmadan Next/Submit acilmaz.
   - AI'in gercek bir gorunen soruya skip_optional demesi reddedilir ve ayni
     sinirli cascade icinde sonraki bagimsiz provider'dan somut cevap istenir.
   - Hassas gonullu demografi, gercekten pasif bagimli alan ve CV'de bulunmayan
     istege bagli gecmis bilgisi mevcut guvenli kurallarla tahmin edilmez.

3. Telefon ve alan sahipligi
   - Telefon makbuzu yalniz telefonun kendi label/selector/widget kokune aittir.
   - Address Line 2, City, ZIP, haftalik saat ve sayac/stepper telefon olarak
     siniflandirilamaz; onceki telefon-sekilli sizintilar temizlenir.
   - Canli ve browser-valid telefon bir kez kanitlaninca required denetimi onu
     yeniden yazmaz. Ayri ulke kodu varsa Turkiye/+90 da birlikte dogrulanir.

4. CAPTCHA ve privacy yasam dongusu
   - Sayfa siniflandirici AI'in VERIFY/challenge metni gormesi tek basina
     CAPTCHA kaniti degildir. Gercek widget/token denetimi son sozu soyler.
   - Cozulmus tokenla sayfa devam eder; aktif CAPTCHA insan kontrolunde kalir.
   - Privacy Notice modalinda yalniz Accept/Agree kullanilir; Decline ve Print
     secenekleri tiklanmaz. Modal kapanmadan consent basarili sayilmaz.

5. Cok adimli, kayit+basvuru ve bitis sayfalari
   - Password/kayit alanlariyla application alanlari ayni sayfadaysa form
     AccountFlow'a terk edilmez; asil basvuru kokunde sirayla ilerler.
   - HTML type=submit olsa bile gorunen Next/Continue final submit sayilmaz.
   - Submit ancak tum canli soru/required/validation kapilari temizse tiklanir.
   - Gercek tiklama yapilmadan Thank You/Create Profile metni basvuru basarisi
     sayilmaz; tiklama sonrasi guclu kanit varsa tekrar Apply aranmaz.

6. SuccessFactors / Almanca alan politikasi
   - Notification method = Email.
   - Salary currency is ulkesinin para birimidir; frequency = Annual.
   - Almanca Gehaltsvorstellung ve ilan kaynagi alanlari deterministik taninir.
   - Application privacy Yes, future talent pool Yes, newsletter/marketing No
     ayrimi korunur.

AI VE RATE LIMIT DAVRANISI
--------------------------
- AI gucu kisilmadi: bilinmeyen gercek sorular tam form semantigiyle analiz
  edilir ve mevcut Groq -> DeepSeek -> Gemini -> Compound -> Cloudflare ->
  opsiyonel yerel Ollama zinciri korunur.
- Ilk FULL_SNAPSHOT sonrasinda form semantik manifesti cache'lenir; sonraki
  alanlarda yalniz current field + live delta + gerekli profil/ilan kaniti
  gider. Compound/Cloudflare/Ollama ayrica compact payload alir.
- Ayni canli alan durumu icin provider cascade bir kez calisir. Secenek/deger/
  validation degisirse yeni durum olarak yeniden analiz edilebilir.
- Saglikli formda pre_transition, validation_repair ve final_preflight adlariyla
  uc ayri sayfa AI istegi atilmaz; tek coverage analizi gerekirse calisir.
- Compound ayri route olarak cagrilir. Ancak Groq Compound istegi altta
  openai/gpt-oss-120b modeline yonelirse o modelin TPM kotasi 429 dondurebilir.
  Reddedilen istegin dashboard maliyet grafiginde sifir gorunmesi route'un hic
  denenmedigi anlamina gelmez; [AI-COMPOUND] request/failure loglari kanittir.
- Yerel Ollama V92 tarafindan kapatilmaz. Daha once
  tools/enable_local_ai.ps1 calistirildiysa tum bulut yollari bittikten sonra
  son fallback olarak kullanilir. Otomatik one alinmaz; eski 4 GB GPU/CPU'da
  her alan icin yerel modeli beklemek toplam sureyi ciddi uzatabilir.

DEGISEN DOSYALAR
----------------
- app/external/local_engine/ai/form_agent_v2.py
- app/external/local_engine/ai/runtime.py
- app/external/local_engine/ats/generic.py
- app/external/local_engine/form_engine.py
- tests/test_v92_live_form_coverage.py
- README_V92.txt

DOGRULAMA
---------
- V89 Compound + V90 CAPTCHA/telefon + V91 form sahipligi + V92 yeni hedefli
  regresyonlar: 27/27 gecti.
- Tum app ve tests agacinda 152 Python dosyasi AST/soz dizimi kontrolunden gecti.
- V92 degisen modullerindeki sabit gomulu JavaScript bloklari Node ile parse
  edildi.
- Genis standalone kontrolde Playwright/pytest bulunmayan ortam testleri
  calistirilamadi; V80'den kalan local-fallback eski beklenti hatasi V91
  tabaninda da aynidir ve V92 yeni bir hata eklememistir.

