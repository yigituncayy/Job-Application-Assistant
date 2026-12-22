FIELD ANSWERING ENGINE — DÜZELTMELER
====================================

KURULUM
-------
ZIP'i proje köküne çıkart, üzerine yaz. Sadece 2 kaynak dosya değişiyor:

    app/external/local_engine/form_engine.py
    app/external/local_engine/ai/runtime.py

Yeni: tests/test_field_answering.py

Easy Apply'a dokunulmadı. Shortlist'e dokunulmadı.

DOĞRULAMA
---------
    python verify_easy_core.py
    python -m pytest tests/test_field_answering.py -q     -> 33 passed


1. KRİTİK: DOĞRULAMA HATASI OLAN ALAN BİR DAHA İŞLENMİYORDU
-----------------------------------------------------------
fill_visible_form içindeki pending filtresi şuydu:

    not answered  or  (not valid and not answered)  or  should_correct

Bu mantıksal olarak "not answered or should_correct"e eşit — ikinci koşul
tamamen ölüydü (8 kombinasyonun hepsinde doğruluk tablosuyla kanıtlandı).

Sonuç: "dolu ama kırmızı hata gösteren" alan hiç kuyruğa girmiyordu.
Üstelik _field_effectively_answered de field.error'a hiç bakmıyordu; değeri
olan bir text alanı hata gösterse bile "cevaplanmış" sayılıyordu.

Yani AI-validation düzeltmesi SADECE doldurma anında patlarsa çalışıyordu.
Sunucu tarafı doğrulama, blur sonrası hata, ya da Next'e bastıktan sonra
çıkan hata hiç düzeltilmiyordu — hard gate submit'i bloklayıp iş manuel'e
düşüyordu.

Düzeltme:
- yeni _needs_processing() metodu, açık ve test edilebilir
- _field_effectively_answered artık hata taşıyan alanı "cevaplanmış" saymıyor
- düzeltme denemesi 3 ile sınırlı (sonsuz döngü koruması)

ÖNEMLİ AYRINTI: deneme sınırı, "cevaplanmamış" kontrolünden ÖNCE uygulanmalı.
İlk denememde sonra uygulamıştım ve kendi testim sonsuz döngü riskini yakaladı.


2. PERFORMANS: O(n²) ANSWER-ENGINE TRAFİĞİ
------------------------------------------
_should_correct_prefilled, pending liste kavrayışı içinde HER iterasyonda,
cevaplanmış HER alan için çağrılıyordu ve her çağrı answer-engine + DB
sorgusu tetikliyordu. 30 alanlı formda ~600 gereksiz sorgu.

Artık alan+değer başına önbellekli. Değer değişirse önbellek geçersiz olur.

Ayrıca "tekrar bastırma" kontrolü alan başına ikinci bir tam extract_fields()
çağırıyordu (~30 gereksiz tam DOM taraması). Artık tek düğüm okuyan
_live_control_state kullanıyor; okunamazsa eski davranışa düşüyor.


3. SANAL LİSTEDE AI CEVABI ATILIYORDU
-------------------------------------
Seçenekli alanda model cevabı görünür seçeneklerde bulunamazsa atılıyordu.
Ama virtualized/typeahead dropdown'larda extract_fields yalnızca render
edilmiş ilk birkaç seçeneği görür. Model "Sweden" diyor, liste henüz o kadar
kaydırılmamış, cevap çöpe gidiyordu — oysa _select_virtualized_dropdown tam
da yazarak aramak için var.

Artık: seçenek listesi boş ya da >=90 (kırpılmış şüphesi) ise combobox/select
için ham cevap geçiliyor ve dropdown motoru yazarak arıyor.
Yes/No gibi kısa TAM listelerde eski katı doğrulama korunuyor.


4. ETİKETSİZ ALAN: ÖLÜ KOD BAĞLANDI
-----------------------------------
_context_question_label (bağlamdan soru çıkarır) tanımlıydı ama hiçbir yerden
çağrılmıyordu. Etiketi boş/bozuk alanlar AI'a "soru yok" olarak gidiyordu.
Artık etiket 3 karakterden kısaysa bağlamdan kurtarılıyor.


5. ÖĞRENİLMİŞ SEÇENEK ALIAS'I BAĞLANDI
--------------------------------------
runtime.py'de elle yazılmış 4 girdilik alias tablosu vardı (türkiye/yes/no).
Projede zaten KnowledgeStore.map_option ve öğrenme döngüsü kurulu ama
bağlanmamıştı — sistem aynı Almanca/Fransızca seçeneği her seferinde
yeniden öğreniyordu. Artık önce öğrenilmiş alias deneniyor.


6. DİĞER
--------
- AI cevap önbelleği imzasına field.error eklendi (aynı soru + farklı hata =
  farklı cevap gerekir)
- combobox/select için deneme sayısı 2 -> 3 (en kırılgan tipler)
- opsiyonel textarea artık AI'a gidiyor (cover letter, motivasyon soruları
  sessizce boş geçiliyordu)
- 160 tur sonu RuntimeError -> ManualCheckpoint (iş artık LOCAL_FAILED değil,
  manuel devir)
- zorunlu telefon dial kodu çözülemezse sessizce ertelenmek yerine açık
  ManualCheckpoint (teşhis kolaylığı)


DOKUNULMAYANLAR (bilerek)
-------------------------
- _live_control_state -> _verify_field sıralaması: stale React sorununun
  doğru çözümü, korundu
- _operation_key ledger'ı (CV tekrar yüklemesini engelleyen): korundu
- tek alan işle -> doğrula -> yeniden tara döngüsü: korundu
- dial-code'un AI'dan önce deterministik çözülmesi: korundu
