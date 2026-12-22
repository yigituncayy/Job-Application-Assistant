V102 — TELEFON KODU KUTUSU / OLUMSUZ CEVAP TERSİ / DOĞUM TARİHİ /
       LOKASYON TERCİHİ / VİDEO OYNATICI
=================================================================

Değişen dosyalar:
    app/external/local_engine/form_engine.py       (dial kind, DOB, video)
    app/external/local_engine/ai/form_agent_v2.py  (polarity, lokasyon, DOB akışı)
    app/external/local_engine/ai/runtime.py        (max_tokens regresyonu)
    app/external/profile.json                      (date_of_birth)
    tests/test_country_phone_city_visa.py          (32 test, 0.3 saniye)


1) TELEFON — NUMARA ÜLKE KODU KUTUSUNA YAZILIYORDU
---------------------------------------------------
skeeled.com fotoğrafı kanıt:
    Code*          + 5301234566     <- ABONE NUMARASI, 90 olmalıydı
    Phone number*    05301234566

Kök neden: iki telefon-kodu dedektörünün İKİSİ de ilk satırda şunu diyordu:

    if field.kind not in {"select", "combobox"}:
        return False

skeeled'in Code kutusu spinner'lı bir SAYI girişi. Hiçbir dedektör tetiklenmiyor,
alan sıradan bir alan sanılıyor ve abone numarası oraya yazılıyordu. Sonra motor
"Phone Number"ı dropdown sanıp tüm numarayı seçenek olarak arıyordu:
    [FORM-AGENT-REPAIR] Phone Number: Dropdown eşleşmedi/seçilemedi: 5301234566

Artık text/number/tel türleri de kabul ediliyor — ama YALNIZCA katı yoldan:
açık kod etiketi ("Code/Prefix/Dial code") + telefon bağlamı. Gevşek
sezgiseller (sıfır-seçenekli combobox, uzun seçenek listesi) select/combobox'a
özel kaldı.

Yanlış pozitif testi (hepsi RED):
    Postal Code / Zip Code / Employee Code / Code (kupon bağlamı)
    Phone number (abone alanı — dial değil)


2) İŞSİZKEN "EMPLOYED" BEYAN EDİLMESİ  ← EN TEHLİKELİSİ
--------------------------------------------------------
"Current company" politikası zaten doğruydu ama seçenekli halde:

    politika:  ["Employed", "Unemployed", "N/A"]  ->  'Employed'   (!!)

_match_any, "Not employed" adayını içerme yoluyla "Employed" seçeneğiyle
eşleştiriyordu. Yani currently_employed=False iken forma "Employed" yazılacaktı.
Gerçek bir başvuruda yanlış beyan.

Kutupsallık koruması eklendi: aday bir olumsuzluk taşıyorsa (not/no/non/never/
without/none/n-a veya "un-" öneki) yalnızca yine olumsuzlayan seçenekler
cevaplayabilir. Olumlu adaylar AYNEN eskisi gibi davranıyor.

    ["Employed","Unemployed","N/A"]              -> Unemployed
    ["Employed","Not employed"]                  -> Not employed
    ["Currently employed","Not currently employed"] -> Not currently employed
    serbest metin                                -> Not currently employed
    Yes/Male/Professional/Türkiye                -> değişmedi


3) DOĞUM TARİHİ — 19 TEMMUZ 2002
---------------------------------
_format_birth_date_for_field() yazılmıştı ama HİÇBİR YERDEN ÇAĞRILMIYORDU,
profilde doğum tarihi yoktu, form_agent_v2'de BIRTH intent'i yoktu. Bu yüzden
her "Date of Birth *" önce modele, sonra manuele düşüyordu (Ultahost ve
interviweb'de tam olarak bu oldu).

    profile.json -> personal.date_of_birth = "2000-01-15"
    PROFILE-FIRST güvenlik duvarına date_of_birth semantiği eklendi
    _format_birth_date_for_field() nihayet bağlandı

Tanınan etiketler: Date of Birth / Birth Date / DOB / Doğum Tarihi /
Geburtsdatum / Data di nascita / Date de naissance / Fecha de nacimiento
"Date of Joining" ve "Postal Code" ETKİLENMİYOR.

Biçim kontrole göre:
    native date -> 2000-01-15      dd/mm/yyyy -> 15/01/2000
    mm/dd/yyyy  -> 01/15/2000      dd.mm.yyyy -> 15.01.2000


4) LOKASYON TERCİHİ — "HEPSİNİ SEÇSİN"
---------------------------------------
pradofamily'de "Locations *" onay kutusu grubu (Veurne, BE / Gent, BE).
JOB_LOCATION_PREFERENCE diye bir intent KODDA YOKTU — modelin uydurduğu bir
şeydi, üstelik gruba TEK değer yazmaya çalışıyordu:
    exact structured state did not commit: value= selected=[]

Deterministik politika eklendi:
    ÇOĞUL soru ("Locations", "select all")  -> HEPSİ  ("A||B")
    TEKİL soru                              -> kendi şehrin/ülken varsa o,
                                               yoksa ilk seçenek

Dar tutuldu: "current/reside/citizen/nationality" geçen sorular DIŞARIDA,
yani ikamet ve mevcut-konum soruları çalınmıyor.


5) VİDEO OYNATICI FORM ALANI SANILIYORDU
-----------------------------------------
Biogen'de Apply'a basılamamasının sebebi:
    [FORM-COVERAGE] AI analysis required for: 0:00 / 2:19

Kariyer sayfasındaki kültür videosunun ilerleme çubuğu ve ses kaydırıcısı
gerçek <input> elemanları. Alan olarak çıkarılıyor, ilerleme çubuğunun
geometrik etiketi de akan zaman damgası oluyordu — cevaplanamaz bir "zorunlu
alan". Başvuru hiç Apply'a ulaşamıyordu.

Artık <video>/<audio> içeren bir oynatıcı kabında bulunan hiçbir kontrol
çıkarılmıyor. Fikstürle doğrulandı: seek + volume elendi, First Name ve Email
duruyor.


6) V101 REGRESYONUM
--------------------
Kompaktlama sırasında max_tokens'ı 500'e düşürmüştüm; bu GİRDİYİ değil ÇIKTIYI
kısıyordu ve cevaplar JSON'un ortasında kesiliyordu:
    gemini_lite: invalid_response ... Unterminated string starting at line 3
    fast failed: ValueError: form-agent response is not object
Çıktı bütçesi 650'ye geri alındı. (Kompaktlama girdi tarafında çalışmaya devam
ediyor — log'da "(oversized -> compacted)" görünüyor, yani V101 amacına ulaştı.)


YAPMADIKLARIM — DÜRÜST LİSTE
-----------------------------
- LinkedIn'de başarılı başvurudan sonra ilanın X'ine basma: YAPMADIM.
  Sebebi ciddi: bu, mode 1'in TAŞIYICI değişmezine aykırı. app/linkedin.py:70
  ve README.md açıkça şöyle diyor:
      "The bot never clicks a job card or its dismiss control."
  Tüm akış, arama sayfasından hiç ayrılmadan yalnızca currentJobId'yi
  değiştirmek üzerine kurulu. Karttaki X'e basmak listeyi yeniden sıralıyor
  (dismiss + Undo şeridi) ve yukarıdan aşağı ilerlemeyi bozabilir.
  Yapılabilir ama tek turda, test edemeden, çalışan sistemin en kritik
  kuralını değiştirmek doğru olmaz. Onay verirsen bir sonraki turda config
  bayrağı arkasında ve dikkatli yaparım.

- Sign In / Create Account gidip gelmesi (Siemens Healthineers): ÇÖZMEDİM.
  Log'da AI-SUPERVISOR sürekli state=login <-> state=account_login arasında
  salınıyor. O sayfanın DOM kaydı olmadan tahminle değiştirmek istemedim.

- Şehir otomatik tamamlama (İstanbul): fotoğrafta liste "Loading" durumundaydı,
  yani öneriler henüz gelmemişti. V100'de bekleme bütçesini 510ms'den ~1.6s'ye
  çıkarmıştım; bu senaryoda yeterli mi doğrulayamadım.

- "Daha sağlam/yedek AI": YAPMADIM. Şu an rotalar Groq (2 model) + Gemini +
  Cloudflare. Asıl darboğaz model kalitesi değil, 8000 token/dakikalık paylaşımlı
  kota. V101'deki kompaktlama bunu hafifletti; kalıcı çözüm ya kota artırımı ya
  da yerel bir modelin (local_qwen zaten config'de) etkinleştirilmesi.

Bu üçü için: hata anında data/external_debug/local altına .html düşüyor.
O dosyayı verirsen Keka ve Workday'i çözdüğüm gibi kanıtla çözerim.


TEST
----
    .venv/Scripts/python.exe -m unittest tests.test_country_phone_city_visa
    -> 32 test, 0.315 saniye
