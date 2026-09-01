V101 — YANLIŞ SEÇENEK / SIRA / GİZLİ SELECT / RATE LIMIT / TECRÜBE
==================================================================

Değişen dosyalar:
    app/external/local_engine/utils.py             (ayırt edici kelime kılavuzu)
    app/external/local_engine/form_engine.py       (sıra sınırı, gizli select, V100 daraltma)
    app/external/local_engine/ai/form_agent_v2.py  (tecrübe tabanı)
    app/external/local_engine/ai/runtime.py        (boyuta duyarlı AI yükü)
    tests/test_country_phone_city_visa.py          (21 test, 0.02s)


1) YANLIŞ ÜNİVERSİTE SEÇİLMESİ  ← EN CİDDİSİ
---------------------------------------------
Greenhouse log'u: Anadolu University istendi, forma "Arcadia University" yazıldı.

Sebebi ölçüldü:
    "Anadolu University" vs "Arcadia University"     -> 0.833
    "Anadolu University" vs "Abertay University"     -> 0.778
Ortak " University" eki 18 karakterin 11'i. Bulanık eşleştirici eşiği (0.68)
rahatça aşıp YANLIŞ okulu kendinden emin seçiyordu. Bu gerçek bir başvuruda
hiç okumadığın bir okulu beyan etmek demek.

Eklendi: ayırt edici kelime kılavuzu. Bulanık kazanan, istenen değerle EN AZ
BİR kimlik kelimesi paylaşmak zorunda. "University / GmbH / Ltd / of / the"
gibi jenerik kelimeler atılır; "anadolu" ∉ "arcadia university" -> RED.

Sonuç:
    Anadolu University, [Arcadia/Aberystwyth/Abertay/...]  -> None (reddediyor)
    Anadolu University, [... + Anadolu University]         -> Anadolu University
    NORTHWIND IT and Software A.Ş., [ACME/Globex Software A.Ş.] -> None
    Istanbul -> "Istanbul, Türkiye"          (gerçek yakın eşleşme korundu)
    Bachelor's Degree -> "Bachelor's Degree (BA/BSc)"  (korundu)

Reddetmek doğru davranış: motor yanlış özel isim yazmak yerine yükseltiyor.


2) YUKARIDAN AŞAĞI SIRA — ÜSTTEKİ SORULARIN ATLANMASI
------------------------------------------------------
Son fotoğraf: üstteki 5 zorunlu soru boş, en alttaki "In which country do you
currently work?" = Turkey dolu. Sıra sözleşmesi delinmişti.

Kök neden:
    if (el.getBoundingClientRect().top > beforeTop + 12) continue;

`getBoundingClientRect().top` VIEWPORT'a göre; `beforeTop` ise ÖNCEKİ
extract_fields()'ten gelen, BAŞKA bir kaydırma konumunda ölçülmüş sayı.
Motor sürekli scroll_to_field çağırdığı için iki değer farklı koordinat
sistemindeydi: sayfa kayınca çok aşağıdaki bir alan küçük `top` ölçüp sınırı
geçiyor ve sırası gelmeden doldurulabiliyordu.

Düzeltme: sınır artık TEK ve MUTLAK koordinat sisteminde. İmleç alanının
konumu aynı düzen geçişinde canlı ölçülüyor:
    cursorAbsTop = cursorNode.getBoundingClientRect().top + window.scrollY
    el.getBoundingClientRect().top + window.scrollY > cursorAbsTop + 12 -> atla

Kaydırmadan bağımsız. (Not: soruların yanındaki * ile ilgisi yoktu; sorun
koordinat karışıklığıydı.)


3) SIEMENS — GİZLİ NATIVE SELECT
---------------------------------
Log: Nationality -> Locator.select_option: Timeout 500ms exceeded, arkasından
"2 x waiting for element to be visible and enabled ... retrying ... waiting
500ms" tekrarları. Çünkü Siemens gerçek <select>'i
    class="... hidden-accessible" aria-hidden="true" tabindex="-1"
olarak saklayıp görünür bir autocomplete gösteriyor. Playwright'ın
görünürlük şartı bu elemanda ASLA geçemez; her alan tam retry merdivenini
yakıyordu (saniyeler) ve sonunda başarısız oluyordu.

Artık kontrol görünür değilse doğrudan native değer atamasına gidiliyor
(zaten mevcut olan JS yolu) — widget'ın gerçekten dinlediği şey bu.
Hem doğruluk hem hız kazancı.


4) RATE LIMIT — "HER ŞEY MANUEL İSTİYOR"
-----------------------------------------
Ultahost log'u:
    [AI-CONTEXT] chars=15391
    fast   rate_limited retry_after=14.0s (Limit 8000, Used 3659, Requested 6097)
    heavy  rate_limited retry_after=17.0s (Limit 8000, Used 3998, Requested 6201)
    gemini rate_limited retry_after=30.0s (HTTP 429)
    -> Manuel müdahale gerekiyor: Date of Birth

Groq organizasyon limiti 8000 token/DAKİKA ve modeller bu limiti PAYLAŞIYOR.
Tek bir soru 6100 token istiyordu; yani dakikada ~1 çağrı. Kompakt paket
(2368 karakter) vardı ama sadece yedek sağlayıcılar kullanıyordu.

Artık boyuta duyarlı: yük 6000 karakteri aşarsa TÜM roller kompakt pakete
geçiyor. Küçük formlar tam bağlamı almaya devam ediyor — kalite yalnızca
karşılanabilir olduğu yerde korunuyor. Log'da "(oversized -> compacted)".


5) TECRÜBE TABANI: EN AZ 3 YIL
-------------------------------
MIN_REPORTED_EXPERIENCE_YEARS = 3.0 eklendi ve hem bildirilen sayıya hem de
"en az N yıl var mı?" karşılaştırmasına AYNI ANDA uygulanıyor (ikisi
çelişmesin diye). Beceri tablosu yalnız belgelenmiş süreyi tutuyordu ve "1",
"2" cevapları otomatik elenmeye yol açıyordu.


6) V100 REGRESYONUM — DÜZELTİLDİ
---------------------------------
Siemens log'unda "First Name: öneri listesi açık ama seçilemedi" çıkıyordu.
V100'de eklediğim kontrol _visible_dropdown_option_texts() kullanıyordu; o
fonksiyon BELGE GENELİNDE arıyor, Siemens gibi menü dolu sayfalarda düz metin
alanları için bile "liste var" diyordu. Artık yalnız gerçekten popup seçimi
gerektiren kontrollerde (_text_autocomplete_expected) devreye giriyor.


7) LOGIN / CREATE ACCOUNT — ZATEN VAR, KASA BOŞ
------------------------------------------------
Yeni bir şey yazmadım çünkü istediğin akış zaten kurulu
(app/external/local_engine/account_flow.py, handle_if_needed):

    misafir/manuel varsa onu kullan
    -> yoksa kayıtlı kimlikle TEK login denemesi (_login_with_stored)
    -> başarısızsa Create account/Register tıkla, kayıt formunu doldur
    auto_create_mandatory_accounts varsayılan: True (açık)

Supermicro'da çalışmamasının sebebi: kimlik kasası HİÇ OLUŞTURULMAMIŞ.
    yol : data/external_runtime/credential_vault.json
    durum: klasör BOŞ

Kasa olmayınca akış login'i denemeden şu hatayla duruyor:
    "External ATS hesap bilgileri kullanılamıyor" (credentials_unavailable)

YAPMAN GEREKEN (bir kez):
    set_external_password.bat

Sonra her site için parola üretilip DPAPI ile şifreli saklanır ve akış
kendiliğinden çalışır.


BİLİNEN, ÇÖZÜLMEYEN
--------------------
- Siemens'te "Website" alanına "Istanbul" yazılması: alan-bağlama hatası,
  Nationality ile aynı gizli-surrogate ailesinden görünüyor ama o sayfanın
  kaydı elimde olmadığı için kök nedeni kanıtlayamadım. Tahminle
  değiştirmedim.
- hrpanda'da telefonun "+90 01234567" olması (537 kayıp): dial kodu artık
  doğru seçiliyor, ama numara alanının kendisi karakter yiyor. Ayrı bir
  widget davranışı; o sayfanın DOM kaydı gerekiyor.

Her ikisi için: hata anında data/external_debug/local altına .html kaydı
düşüyor; o dosyayı bana verirsen kanıtla çözerim.


TEST
----
    .venv/Scripts/python.exe -m unittest tests.test_country_phone_city_visa
    -> 21 test, 0.019 saniye
