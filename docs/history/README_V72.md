# External Apply v72 — Composite Widget + Slot Binding Root Fix

Bu paket **v71 üzerine delta** olarak uygulanır; yalnız değişen dosyaları içerir.

## Kök nedenler ve sistemik düzeltmeler

### 1. Telefon ülkesi ve abone numarası tek bileşik widget olarak modellenmiyordu

- Yanlış ülke (ör. UK) seçiliyken ayrı prefix selector yalnızca `Türkiye/+90` zaten doğrulanmışsa var sayılıyordu.
- Bu nedenle `+90 537...` değeri abone numarası kutusuna `90537...` biçiminde yazılıyor ve “number is too long” hatası oluşuyordu.
- `selected-flag`, `flag-container`, `selected-country`, `country-selector`, `dial-code`, `data-country-code` ve `data-dial-code` yapıları genel olarak tanınır.
- Selector’ın **varlığı** ile seçili ülkenin **doğruluğu** ayrıldı. Ayrı selector varsa telefon kutusuna yalnız yerel abone numarası yazılır; başarı için canlı DOM’da ayrıca Türkiye/TR/+90 kanıtı zorunludur.
- Telefon grubundaki adı yalnız `Country` olan combobox, ancak aynı yerel DOM kökünde ayrı telefon input’u kanıtlanırsa dial-country alanı sayılır.
- Ülke arama sırası `Turkey → Türkiye → +90 → 90` oldu; hiçbir fallback abone numarası input’una ülke metni yazamaz.

### 2. Özel dropdown’lar rate-limit yüzünden manuel alana düşüyordu

- `Area of Interest / Career Area / Functional Area / Job Family` ortak bir intent olarak eklendi.
- Adayın doğrulanmış IT eğitimi/tecrübesi varsa `Information Technology` canlı dropdown’da deterministik aranır; AI sağlayıcısı gerekmez.
- `Where/How Did You Hear About Us` için LinkedIn, seçenekler dropdown açılmadan görünmese bile deterministik hedef olarak planlanır.
- İki aşamalı kaynak alanlarında önce `Job Board/Social Media`, yeniden gözlemden sonra etkinleşen genel `Please Specify` alanında `LinkedIn` seçilir.
- Devre dışı bağımlı kontroller soru kuyruğuna alınmaz; üst seçimden sonraki canlı DOM taramasında etkinleşirse işlenir.

### 3. Dosya yükleme semantik slot yerine geniş kapsayıcı metnine bağlıydı

- `Photo Browse` düğmesinin geniş üst kapsayıcısında `Resume` geçmesi artık onu CV düğmesi yapmaz.
- Aynı bağlamda Photo + Resume + Cover gibi birden fazla slot kanıtı varsa sınıflandırma belirsiz kabul edilir ve fail-closed davranır.
- Proaktif CV araması en yakın, tek-anlamlı Resume/CV alan köküne bağlanır.
- Dosya chooser açmayan ikinci yol artık sayfadaki bütün file input’larını denemez; yalnız seçilen Resume kökünün içindeki tek bağlı input’a dosya verir.
- Profil fotoğraf yolu yoksa Photo alanı atlanır; CV hiçbir koşulda Photo slotuna yönlendirilmez.

## Değişen dosyalar

- `app/external/local_engine/form_engine.py`
- `app/external/local_engine/ai/form_agent_v2.py`
- `tests/test_v72_composite_widgets_and_slot_binding.py`

## Doğrulama

- Değişen üretim dosyaları ve test dosyası `py_compile` ile doğrulandı.
- Tüm `app/` ve `tests/` Python kaynakları parse/compile kontrolünden geçti (130 dosya).
- Ortamda pytest paketi bulunmadığı için test fonksiyonları bağımsız koşucuyla çalıştırıldı: 99 test geçti, hata yok.
- Playwright paketi bu analiz ortamında kurulu olmadığından gerçek tarayıcı gerektiren 7 eski test dosyası burada içe aktarılamadı; v72’nin 7 yeni regresyonu ve ilgili v63/v65/v66 testleri dahil 48 odaklı test geçti.

## Kurulum

ZIP içeriğini v71 proje köküne, klasör yapısını koruyarak çıkarıp mevcut dosyaların üzerine yazın.
