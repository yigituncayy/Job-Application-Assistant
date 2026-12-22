V53 — DÖRT SİSTEMİK KÖK NEDEN
=============================

V52'nin üzerine. Değişen 3 dosya. 70 passed, 81 subtests.


1) [AI-BATCH] NameError: name 'urlparse' is not defined     <-- BENİM HATAM
------------------------------------------------------------
V52'de eklediğim toplu cevaplama HİÇ ÇALIŞMADI. Üç ilanda da bu satır var.

local_fallback.py modül seviyesinde yalnızca `urlsplit` import ediyordu;
`urlparse` iki ayrı fonksiyonun İÇİNDE yerel olarak import edilmişti. Benim
yazdığım _ai_resolve_form üçüncü bir yerdeydi ve yerel import'u yoktu.

Yani V52'nin "20 çağrı -> 1 çağrı" vaadi hiç devreye girmedi; sistem tüm bu
süre boyunca eski tekil yolda çalıştı. Şimdi modül seviyesinde import edildi
ve bir test her urlparse kullanımının çözümlenebilir olduğunu doğruluyor.


2) PLACEHOLDER DEĞER SAYILIYORDU
--------------------------------
Ekran görüntüsü: Email alanında "Enter email here" yazıyor, alan BOŞ.
Log: "hâlâ açık: First Name, Last Name, Email, Phone Number"

Çıkarım placeholder metnini değer sanıyordu -> _field_effectively_answered
"dolu" diyordu -> alan pending listesine HİÇ girmiyordu -> doldurucu ona hiç
dokunmuyordu. Sonra submit gate'i doğru biçimde "boş" diyordu ve iş manuel'e
düşüyordu.

Bu, "en basit soruları bile yapamıyor" şikayetinin doğrudan sebebi: Email ve
Soyad gibi deterministik alanlar hiç denenmiyordu bile.

Artık 7 dilde placeholder tespiti var (Select One / Bitte wählen / Wybierz /
Seçiniz ...). Gerçek cevapları elemediği test ediliyor.


3) GATE VE ÇIKARIM FARKLI KAPSAM GÖRÜYORDU        <-- ASIL MİMARİ HATA
----------------------------------------------------------------------
    extract_fields          -> yalnızca _select_scope'un seçtiği TEK kapsam
    hard_required_dom_issues -> seçilen kapsam + ana sayfa (İKİ kapsam)

Garanti çelişki: doldurucu bir alanı hiç görmüyor, gate onu "hâlâ açık" diye
raporluyor. Doldurucunun asla ulaşamayacağı bir alan yüzünden iş manuel'e
düşüyordu. Logdaki "AI audit sonrası hâlâ açık: ..." satırlarının kaynağı bu.

Ayrıca gate'in değer okuyucusu sadece `value || textContent` okuyordu;
_live_control_state ise aria-valuetext / data-value / contentEditable de
okuyor. Aynı kontrole bakıp farklı karar veriyorlardı.

Artık iki taraf AYNI kapsamı ve AYNI okuyucuyu kullanıyor.


4) İYİMSER KABUL <-> GATE ÇELİŞKİSİ               <-- V51'DE BEN EKLEDİM
-----------------------------------------------------------------------
Log:
    ~ Phone Number: doğrulanamadı ama kontrol dolu; submit gate'e bırakılıyor
    ...
    Manuel müdahale gerekiyor: hâlâ açık: Phone Number

V51'de "doğrulayamadım ama kontrol dolu, kararı gate versin" davranışını
eklemiştim. Ama gate daha katıydı ve aynı alanı tekrar eksik ilan ediyordu.
Sonuç: hiçbir zaman çözülemeyen, garanti bir manuel devir döngüsü.

Artık iyimser kabul edilen alanlar kaydediliyor ve gate çıktısından
düşürülüyor. Gerçekten eksik alanlar hâlâ submit'i blokluyor (test edildi).


MUTASYON KANITI
---------------
Her düzeltme kasıtlı olarak geri alındı ve testlerin yakaladığı doğrulandı:

    urlparse import'u geri al        -> 2 fail
    gate'e page kapsamını geri ekle  -> 1 fail
    gate filtresini kaldır           -> 1 fail
    (placeholder testleri saf mantık, doğrudan doğrulanıyor)


HÂLÂ AÇIK OLAN
--------------
- Workday "Phone Device Type" dropdown'ı: seçenekler [] olarak çıkarılıyor
  ("Dropdown eşleşmedi/seçilemedi; seçenekler=[]"). Sanal liste okuyucusu bu
  widget'ı göremiyor. Ayrı bir iş.
- GPT-OSS strict şema zaman zaman json_validate_failed veriyor; [AI-COMPAT]
  gevşek retry devrede ama kök çözüm strict şemayı bırakmak olabilir.
