LinkedIn Apply Assistant v4.2
CUMULATIVE EXTERNAL + SHORTLIST FIX
===================================

Bu paket KÜMÜLATİFTİR.

v4.0 field hardening + v4.1 Shortlist server queue fix + yeni v4.2
değişikliklerini birlikte içerir.

Easy Apply core dosyalarını değiştirmez.

==================================================
1) LINKEDIN EXTERNAL: LOCAL İLAN ARTIK HEMEN İŞLENİR
==================================================

Eski:
LinkedIn sayfası taranır
-> local ilanlar LOCAL_PENDING olur
-> sayfa bitince toplu local pipeline

Yeni:
LinkedIn ilanı bulunur
-> ATS route LOCAL ise
-> AYNI ANDA local application başlatılır
-> sonuç alınır
-> LinkedIn taramasına geri dönülür

SHORTLIST route ise:
-> sadece Shortlist queue'ya gönderilir
-> sayfa sonundaki Shortlist batch pipeline'ında prefill/approve/apply edilir

Shortlist queue başarısız olursa:
-> LOCAL_PENDING
-> local application hemen denenir

Page-end local pipeline artık yalnız sonradan LOCAL_PENDING olmuş işler için
safety-net'tir. LOCAL_FAILED / LOCAL_MANUAL_REQUIRED ilanlar aynı sayfada
tekrar tekrar kullanıcıyı rahatsız etmez.

Config:
external.local_apply_immediately = true

==================================================
2) SHORTLIST: "MISSING REQUIRED FIELDS" APPROVE FIX
==================================================

Görülen gerçek hata örneği:

Missing required fields:
- firstName
- lastName
- email
- phoneNumber
- location
- consent

hint:
Provide formAnswers for these fields before approving

v4.2:

approve_job
-> 400 Missing required fields
-> missingFields JSON parse edilir
-> kullanıcının GERÇEK Shortlist profile'ı okunur
-> yalnız güvenli basic alanlar çözülür:
   firstName
   lastName
   email
   phone
   location
   required privacy/data-processing consent
-> formAnswers oluşturulur
-> hosted schema direkt formAnswers göstermiyorsa:
   * formAnswers ek property olarak gönderilir (schema izin veriyorsa)
   * ayrıca required context içine JSON olarak gömülür
-> aynı answers ile prefill tekrar denenir
-> approve tekrar denenir

Kişisel bilgi bu dosyalara hard-code edilmez.
Source of truth = Shortlist profile.

Çözülemeyen custom required field varsa bilgi uydurulmaz.

LinkedIn External route'unda Shortlist yine güvenli şekilde approve edemezse:
-> LOCAL_PENDING
-> Local ATS fallback

Shortlist Autopilot'ta tek job hatası cycle'ı öldürmez.

==================================================
3) LOCAL FORM: BİR BİLİNMEYEN SORU TÜM FORMU BLOKLAMAZ
==================================================

Eski form motoru DOM sırasındaki ilk unknown required soruya geldiğinde hemen
terminal sorusu açıyordu.

Örnek:
Straße bilinmiyor
-> bot Straße'de duruyor
-> aşağıdaki bilinen Ort / Land / Email / CV / consent gibi alanlara hiç gelmiyor

Yeni iki-pass davranış:

PASS 1
-> saved DB
-> profile
-> deterministic rules
-> known selects
-> CV
-> email / phone / city / country
gibi cevaplanabilen TÜM alanlar önce doldurulur.

PASS 2
-> gerçekten unknown kalan required alan varsa kullanıcıya ancak SONRA sorulur.

Böylece tek eksik adres alanı formun geri kalanını boş bırakmaz.

==================================================
4) BOŞ CEVAP SONSUZ DÖNGÜSÜ BİTTİ
==================================================

Eski:
Cevap:
[ENTER]
Boş cevap kaydedilmedi.
Cevap:
[ENTER]
Boş cevap kaydedilmedi.
... sonsuza yakın

Yeni:
- en fazla 2 boş deneme
- sonra job LOCAL_MANUAL_REQUIRED olur
- diğer ilanlara devam edilir

==================================================
5) UYGUN OLMAYAN OKUL / ÇIRAKLIK FORMLARI
==================================================

Örnekteki:
"Schnupperpraktikum IT"

formunda:
- guardian / Erziehungsberechtigten
- Praktikumszeitraum
- Ausbildung
gibi okul/çıraklık alanları vardı.

Bu tip güçlü sinyaller artık başvuru için gereksiz zaman harcamaz:

Schnupperpraktikum
Schülerpraktikum
Schulpraktikum
school internship
pupil internship
Ausbildung
Auszubildende
apprenticeship
Lehrstelle

-> LOCAL_SKIPPED

Ayrıca required guardian/parental-consent alanı görülen form da hedef profile
uygun olmayan school/minor-style flow olarak skip edilir.

==================================================
6) ALMANCA / AVRUPA OPTION EŞLEŞMESİ
==================================================

Salutation semantic matching eklendi:

Mr. -> Herr / Monsieur / Signor / Señor / Dhr. / Pan ...
Mrs/Ms -> Frau / Madame / Signora / Señora / Mevrouw / Pani ...
No answer -> Ohne Angabe vb.

Country option matching:

Türkiye -> Turkey / Türkei / Turquie / Turchia / Turquía / Turkije /
Turcja ve diğer yaygın varyantlar

AnswerEngine aliasları genişletildi:

Anrede
Anredetitel
Land
country/pays/paese/pais/kraj

==================================================
7) DOSYA UPLOAD DOĞRULAMASI
==================================================

Bazı ATS'ler upload sonrası native <input type=file> öğesini sıfırlar.
Eski verification:
input.files boş
-> "alan dolu/seçili görünmedi"
-> CV'yi tekrar tekrar yüklemeye çalışma

Yeni:
- native input.files kontrolü
- yakın container içinde görünür .pdf/.doc/.jpg filename varsa upload başarılı say

File policy:
- Lebenslauf / Resume / CV -> resume
- Anschreiben -> cover letter varsa
- Foto / Bild / Passfoto -> CV yükleme
- Zeugnis / certificate / reference -> CV yükleme

==================================================
8) CUMULATIVE v4.1 SHORTLIST SERVER QUEUE FIX
==================================================

Manual Shortlist Center [4]/[5]/[6] artık local shortlist_center_jobs.json'a
bağımlı değildir.

Shortlist SERVER QUEUE source of truth.

Bu pakette v4.1 shortlist_center.py de vardır.

==================================================
TEST
==================================================

Compile + exact combined regression suite:

68 tests -> OK

Ek v4.2 testler:
- hosted approve Missing required fields parse
- Shortlist profile -> safe formAnswers
- required privacy consent
- hosted aggregate context/formAnswers recovery
- re-prefill + approve success
- cross-language salutation matching
- Türkiye -> Türkei country option mapping

KURULUM
=======

ZIP içeriğini direkt:

C:\linkedin_apply_assistant_v31\

üzerine overwrite et.

Sonra:

self_test.bat

ÖNEMLİ:
Bu patch bir önceki v4.0/v4.1 patchleri uygulanmamış olsa bile gereken dosyaları
kümülatif olarak içerir.
