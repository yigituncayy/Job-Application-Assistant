V52 — AI DAHA AKTİF, ÖĞRENME BİRİKİYOR
======================================

V51'in üzerine uygulanır. Değişen 3 kaynak dosya:

    app/external/local_engine/form_engine.py
    app/external/local_engine/ai/runtime.py
    app/external/local_fallback.py

    python -m pytest tests -q    -> 52 passed


KÖK BULGU: ÖĞRENME İFADEYE GÖRE, ANLAMA GÖRE DEĞİLDİ
----------------------------------------------------
answer_engine.py bilinmeyen soruları şöyle anahtarlıyordu:

    exact::{canonical_key(label)}

Yani:
    "What makes you interested in this role?"  -> exact::what_makes_you_...
    "Why do you want to work with us?"         -> exact::why_do_you_want_...
    "Was motiviert Sie für diese Rolle?"       -> exact::was_motiviert_...

Üçü AYNI soru, üç ayrı kayıt. 100 ATS'de aynı soruyu 100 kez öğrenmen
gerekiyordu. DB bu yüzden birikmiyordu ve her ilan yeniden token yakıyordu.


A) NİYET-ANAHTARLI ÖĞRENME  (ek model çağrısı YOK)
--------------------------------------------------
Cevap şemasına iki alan eklendi:

    canonical_intent : sorunun ANLAMI (WHY_THIS_ROLE, WORK_AUTHORIZATION,
                       YEARS_EXPERIENCE...) — dil/ifade fark etmeksizin aynı
    reusable         : cevap sabit bir gerçek mi, ilana özel mi

Model zaten cevabı üretirken soruyu anlıyor; artık anlamayı da yazıyor.
Ayrı bir sınıflandırma çağrısı olsaydı her alan iki kat pahalı olurdu.

reusable ayrımı önemli:
  - true  (work auth, ülke, notice period, yıl deneyimi)
        -> CEVAP saklanır, sonraki ilanlarda 0 token
  - false (motivasyon, neden biz)
        -> cevap SAKLANMAZ, yalnızca NİYET saklanır
        -> "bu bir motivasyon sorusu" kararı 0 token'a verilir, sadece
           yazma çağrısı kalır

Motivasyon metnini başka ilana kopyalamak zaten kötü olurdu.


B) NEGATİF KANIT  (şimdiye kadar hiç yoktu)
-------------------------------------------
Doğrulamada reddedilen cevap hiçbir yere yazılmıyordu; aynı yanlış cevap bir
sonraki sitede yeniden üretiliyordu.

Artık reddedilen cevaplar kaydediliyor ve prompt'a "previously_rejected"
olarak besleniyor. Kova başına son 5 kayıt (prompt şişmesin).
Hata oranını düşüren en ucuz mekanizma.


C) SAYFA-BAZLI TOPLU CEVAPLAMA  (en büyük değişiklik)
-----------------------------------------------------
ESKİ: alan başına 1 çağrı. Model her soruyu ANAHTAR DELİĞİNDEN görüyordu —
20 alanlı formda 20 çağrı, hiçbirinde diğer alanlardan haberi yok.

Bu, "AI neden temkinli" sorusunun asıl cevabıydı: izole ve bağlamsız bir
soruda temkinli olmak modelin DOĞRU davranışı. Sorun cesaret değil, görüş
alanıydı.

YENİ: görünür formun tamamı tek çağrıda gönderilir, tüm cevaplar tek seferde
alınır. Model artık First/Last Name ayrımını, Country ile Phone-country
ilişkisini, deneyim sorusunun hangi ilan için sorulduğunu görüyor.

  Token/gecikme : 20 çağrı -> 1 çağrı
  Doğruluk      : bağlam gördükçe manual_required ihtiyacı düşer

Sıralama korundu:
  1. Deterministik/profil/DB cevabı   (0 token, her zaman önce)
  2. Toplu AI cevabı                  (zaten ödenmiş)
  3. Tekil AI çağrısı                 (yalnızca eksik kalanlar)

Toplu çağrı başarısız olursa eski tekil yol aynen devrede — güvenli.
Parola ve dosya alanları toplu çağrıya ASLA girmez.


BEKLENEN DAVRANIŞ
-----------------
Log'da göreceklerin:

    [AI-BATCH] 14/17 alan tek çağrıda cevaplandı via fast (...)
    [AI-BATCH] Country: Türkiye
    [AI-LEARN] negatif kanıt: Turkey <- alan dolu/seçili görünmedi

İlk 10-20 ilandan sonra DB dolmaya başlayınca [AI-BATCH] satırındaki oran
düşecek (çünkü daha çok alan deterministik olarak çözülecek) — bu iyiye
işaret, kötüye değil.


BİLİNEN SINIR
-------------
answer_engine._semantic_key hâlâ exact:: fallback'ini kullanıyor. Niyet
katmanı cevabın YANINDA taşınıyor ve DB'ye yazılıyor, ama okuma tarafında
lookup_intent henüz exact::'ten ÖNCE denenmiyor. Bir sonraki adım bu:
okuma tarafını da niyet-öncelikli yapmak. Yazma tarafı hazır olduğu için
o değişiklik küçük ve risksiz olacak.
