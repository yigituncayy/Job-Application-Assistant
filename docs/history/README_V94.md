# V94 — Manual Pause, Türkiye Scope and Sanitized Learning

Bu paket **V93 üzerine uygulanacak delta pakettir**. LinkedIn Easy Apply
çekirdeğini değiştirmez.

## Manuel tarayıcı modu

- `Ctrl+Alt+P`: otomasyonu durdurur. Tarayıcıda alanları elle düzelt.
- `Ctrl+Alt+P`: ikinci basışta canlı DOM/alan/seçenek önbelleklerini temizler,
  formu yeniden gözlemleyip kaldığı işte devam eder.
- `Ctrl+C`: mevcut davranışını korur; sadece o ilanı atlar.

Kısayol Windows `RegisterHotKey` ile global kaydedilir; tarayıcı odaktayken de
çalışır. Kısayol başka bir program tarafından kullanılıyorsa başlangıç logunda
kayıt hatası görünür ve uygulama çalışmaya devam eder.

## Türkiye kapsamı

- Türkiye'de çalışma hakkı: `Evet`
- Türkiye'de çalışma iznine ihtiyaç: `Hayır`
- Türkiye'de işveren/vize sponsorluğuna ihtiyaç: `Hayır`
- `Hayır` içindeki noktasız `ı` artık seçenek eşleştirmesinde kaybolmaz.
- Bu hukuki cevaplar yalnız `COUNTRY=turkiye` kapsamında kullanılır. Hedef ülke
  belirlenemiyorsa veya başka ülkeyse sistem otomatik varsayım yapmaz.

## Değişen dosyalar

- `app/external/manual_pause.py`
- `app/external/local_fallback.py`
- `app/external/local_engine/form_engine.py`
- `app/external/local_engine/answer_engine.py`
- `app/external/local_engine/utils.py`
- `tests/test_v94_pause_db_turkiye.py`

DB temizliği ayrı `V94_CLEAN_DATABASES_TURKIYE.zip` paketindedir.
