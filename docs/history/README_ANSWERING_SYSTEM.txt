SORU-CEVAP SİSTEMİ — MİMARİ DEĞİŞİKLİK
======================================

ChatGPT'nin V50 sürümünün ÜZERİNE uygulanır. Sadece 2 kaynak dosya değişir:

    app/external/local_engine/form_engine.py
    app/external/local_engine/ai/runtime.py

Yeni: tests/test_answering_system.py

    python -m pytest tests/test_answering_system.py -q    -> 22 passed


NEDEN SÜREKLİ MANUEL'E DÜŞÜYORDU
--------------------------------
Ekran görüntülerindeki iki tıkanma aynı kök nedene çıkıyor: sistem, işi
yapabildiği halde kendini durduruyordu.


1) WORKDAY "Country" — cevap DOĞRUYDU, doğrulama reddetti
   Ekranda Türkiye seçili görünüyor, log "alan dolu/seçili görünmedi" diyor.

   Neden: _value_matches_expected doğrulamayı kontrol TİPİNE göre yapıyordu.
     - select/combobox dalı  : semantically_equivalent -> Türkiye == Turkey OK
     - text dalı             : sadece normalize eşitlik -> "turkiye"!="turkey" RED

   Workday'in custom ülke seçicisi "text" olarak sınıflandığında, AI'ın doğru
   verdiği ve tarayıcıda GÖRÜNEN cevap çöpe gidiyordu.

   Düzeltme: doğrulama artık tipe göre farklı davranmıyor. Her tipte
   semantically_equivalent + canonical_country_option denenir.

   ÖNEMLİ: "Yigit" -> "Yigit Tuncay Ozdemir" koruması korundu. Süs kabulü
   ("Türkiye (+90)") yalnızca ARTAKALANDA HARF YOKSA geçerli. İlk denememde
   düz substring kullanmıştım ve kendi testim Ad/Tam-Ad regresyonunu yakaladı.


2) "Görünür dolu ama doğrulanamadı" = tüm iş manuel
   Doğrulayıcının kör noktası, formun gerçekten eksik olduğu anlamına gelmez.

   Düzeltme: zorunlu alan doğrulanamazsa artık önce CANLI DOM'a bakılır.
   Kontrol gerçekten dolu, native geçerli ve görünür hata mesajı yoksa alan
   "iyimser kabul" ile geçilir ve karar submit öncesindeki hard DOM gate'e
   bırakılır. Gate hâlâ eksikse zaten bloklar — boşuna manuel devir olmaz.


3) SERBEST METİN SORUSU — iki model de "manual" dedi
   "What makes you interested in this role?" için FAST manual, HEAVY manual.
   Bu soru cevaplanamaz değil; model fazla temkinli.

   Düzeltme (iki katmanlı):
   a) Prompt sıkılaştırıldı: manual_required ARTIK yalnızca eksik kimlik/hukuk
      GERÇEĞİ için. Motivasyon/ilgi/güçlü yön/başlama tarihi/çalışma tarzı
      için asla.
   b) Son çare: seçeneksiz, kimlik/hukuk dışı metin sorularında modele
      şemasında manual_required OLMAYAN ikinci bir çağrı yapılır. Model cevap
      yazmak zorundadır.

   Güvenlik: bu yol yalnızca serbest metinde açılır. Pasaport no, IBAN, maaş,
   doğum tarihi, ehliyet no gibi alanlar açıkça dışlanır — oralarda uydurma
   tehlikelidir ve manuel doğru cevaptır. Seçenekli sorularda da kapalıdır.


4) WORKDAY "Type to Add Skills" submit'i sonsuza dek blokluyordu
   extract_fields bu koleksiyon editörlerini zaten opsiyonel sayıyordu, ama
   hard_required_dom_issues gate'i saymıyordu — iki yer aynı fikirde değildi.
   Gate de artık dışlıyor (yıldızlı/gerçek doğrulama hatası varsa hâlâ bloklar).


DAVRANIŞ DEĞİŞİKLİĞİ — BİLMEN GEREKENLER
----------------------------------------
- Serbest metin sorularına artık AI cevap YAZAR. İlk ilanlarda üretilen
  metinleri gözden geçir; ton beğenmezsen prompt'taki "2-5 sentences" ve
  "first person" kısmını değiştir (runtime.py, _force_free_text_answer).

- "İyimser kabul" bir alanı doğrulamadan geçirebilir. Bu bilinçli: karar
  submit gate'ine devrediliyor. Yanlış submit riski YOK, çünkü gate hâlâ
  zorunlu boş alanları blokluyor.

- Token: serbest metin zorlaması ilan başına en fazla 1-2 ek çağrı. Buna
  karşılık her manuel devir bir ilanın tamamen kaybı demekti.


DOKUNULMAYANLAR
---------------
_live_control_state -> _verify_field sıralaması, operation ledger, tek-alan
döngüsü, dial-code'un AI öncesi deterministik çözümü, Easy Apply, Shortlist.
