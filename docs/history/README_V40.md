LinkedIn Apply Assistant v4.0 — Claude Fixes Reviewed + Corrected
================================================================

Bu paket, Claude'un app_fixes.zip değişikliklerini mevcut v3.9 tabanı üstünde
inceleyip doğrudan overwrite edilebilir update haline getirir.

CLAUDE'DAN KORUNAN İYİ DEĞİŞİKLİKLER
------------------------------------
- email / tel / url için açık field kind'ları
- email -> float crash kök nedeninin giderilmesi
- field-level bounded retry
- optional field failure -> skip/continue
- required field failure -> recoverable ManualCheckpoint
- bir job exception'ının local batch'i öldürmemesi

İNCELEMEDE DÜZELTİLEN 3 NOKTA
-----------------------------

1) Postal code numeric olmamalı
Claude'un fixture'ı digits-only postal code'u number kabul ediyordu.
Bu riskli:
  01234 -> 1234
gibi leading-zero kaybına yol açabilir.

v4.0:
postal / postcode / ZIP / PLZ ve Avrupa dillerindeki yaygın karşılıkları
string/text olarak korur; inputmode=numeric veya digits-only pattern olsa bile.

2) Date/month numeric heuristic'ten önce gelmeli
Bir <input type=date min=... max=...> eski sırada min/max yüzünden number
olabilirdi.

v4.0:
email/tel/url/date/month/postal güçlü semantik tipleri numeric heuristic'ten
ÖNCE sınıflandırılır.

3) Yanlış numeric answer sessizce text olarak doldurulmamalı
Claude fix'i kind=number alanına "user@example.com" gelirse crash etmemek için
metni yine input'a yazmayı deniyordu. Bu gerçek numeric alanlarda yanlış cevabı
maskeleyebilir.

v4.0:
- yanlış numeric cevap ValueError üretir
- ama bu hata field-recovery katmanı içinde tutulur
- retry edilir
- required ise ManualCheckpoint
- overall runner/job batch ölmez

Ayrıca DetectedField.answered artık non-numeric text bulunan number alanını
"answered=True" saymaz.

DEBUG CAPTURE DÜZELTMESİ
------------------------
Claude'un local_fallback debug capture'ı outer catch'te çalışıyordu.
Fakat _run_one finally bloğu page'i exception dışarı çıkmadan önce kapattığı için
çoğu gerçek unhandled error'da screenshot/HTML alınamayacaktı.

v4.0:
debug capture page kapanmadan önce _run_one içinde alınır;
outer batch loop artifact path'ini loglar ve sonraki ilana devam eder.

TEST
----
Exact Windows self_test unittest list + v4.0 tests:
58 tests -> OK

Ayrıca:
python -m pytest -q tests
58 passed + 12 subtests

Yeni regression alanları:
- email/tel/url string-safe
- non-numeric number unresolved
- email float conversion yok
- invalid numeric answer field-level contained
- real numeric still works
- date classification order
- postal codes stay string
- field retry bounded
- one job exception does not stop batch

KURULUM
-------
ZIP içeriğini doğrudan:
C:\linkedin_apply_assistant_v31\

üzerine overwrite et.

Sonra:
self_test.bat

NOT
---
Easy Apply core dosyaları bu pakette yok ve değiştirilmez.

HALA AYRI BİR GELİŞTİRME ALANI
------------------------------
Claude'un "existing multilingual layer already meets the brief" yorumu fazla
iyimser. Mevcut External semantic DB tasarımı iyi (semantic_key + scope sistemi
zaten var), fakat question/option alias coverage tüm hedef Avrupa dillerinde
eşit değil. Özellikle Czech/Danish/Swedish/Norwegian/Finnish/Estonian/Latvian/
Lithuanian soru semantiği kapsamı İngilizce/German/Dutch/French/Italian/
Spanish/Portuguese kadar geniş değil.

Bu crash fix'inin önünde engel değil; ayrı bir multilingual coverage pass'i
olarak geliştirilmesi daha doğru.
