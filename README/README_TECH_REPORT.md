# Teknoloji ve Beceri Açığı Analizi

Başvuru motoru her ilanın detay panelini zaten açıyor. Bu modül o metni saklar,
işverenlerin sorduğu sorularla birleştirir ve tek bir soruya cevap verir:
**hangi teknolojiyi öğrenmen en çok işe yarar.**

Analiz tamamen yereldir; hiçbir API çağrısı yapmaz, hiçbir token harcamaz.
Çıkarım sözlük tabanlıdır: aynı veriyle her çalıştırmada aynı sonucu verir ve
yanlış bir eşleşmeyi tek satır düzenleyerek düzeltebilirsin.

## Parçalar

| Dosya | İşi |
| --- | --- |
| `app/job_corpus.py` | İlan metnini yakalar ve saklar (başvuruyu asla bozmaz) |
| `app/tech_dictionary.py` | Sözlük: teknolojiler, iş aileleri, kıdem, diller |
| `app/tech_analysis.py` | Metni okur, sınıflandırır, puanlar |
| `app/tech_gui.py` | Uygulama içi pencere — sözlüğü de buradan düzenlersin |
| `app/tech_report.py` | Tek dosyalık HTML rapor + JSON/CSV dışa aktarım |
| `data/tech_dictionary.json` | Senin eklediklerin ve gizlediklerin |

## Nasıl çalıştırılır

| Yol | Ne yapar |
| --- | --- |
| GUI → **Teknoloji Analizi** | Analiz penceresini açar (önerilen) |
| `run_tech_gui.bat` | Aynı pencere, ana panele uğramadan |
| GUI → **Analiz → HTML Rapor** | Raporu üretip tarayıcıda açar |
| `run_tech_report.bat` | Rapor + JSON + CSV üretir, tarayıcıda açar |
| `python -m app.tech_report --json --csv --open` | Aynısı, komut satırından |
| Başvuru sırasında otomatik | Belirli aralıklarla arka planda tazelenir |

Çıktılar: `data/tech_report.html`, `data/tech_report.json`,
`data/tech_report.csv`.

## Analiz penceresi

Beş sekme, hepsi başlığa tıklayınca sıralanır:

- **Özet** — Alan alan nerede durduğun; yanında ülke, kıdem, istenen dil ve
  çalışma şekli kırılımı.
- **Açıklar** — Öğrenme planı. Filtre kutusu var.
- **Güçlü yönler** — Piyasanın istediği ve senin zaten karşıladıkların.
- **İlanlar** — İlan başına uyum yüzdesi; çift tıkla LinkedIn'de açılır.
- **Sözlük** — Aşağıya bak.

Analiz ayrı bir thread'de çalışır, sonucu bir kuyrukla ana thread'e verir;
pencere hiçbir zaman donmaz.

## Sözlüğü büyütmek

`TECHNOLOGIES` tablosu ne ararsa onu bulur. Tabloda karşılığı olmayan bir
teknoloji ilanda ne kadar geçerse geçsin görünmez — bu yüzden analiz kendi kör
noktasını da çıkarır.

**Sözlük sekmesi** ilanların kullandığı ama tablonun tanımadığı terimleri,
geçtikleri satırla birlikte listeler. Bir terim seçtiğinde alan tahmini
otomatik gelir:

- **Sözlüğe ekle** → `data/tech_dictionary.json` dosyasına yazılır, yerleşik
  tablonun üstüne biner. Yenile'ye basınca normal bir teknoloji gibi sayılır.
- **Bir daha gösterme** → şirketin kendi ürün adı gibi işe yaramaz terimleri
  kalıcı olarak listeden çıkarır.
- **Elle ekle** → ad + virgülle ayrılmış takma adlar.

Aynı dosya yerleşik bir kaydı *düzeltmek* için de kullanılabilir: aynı adla
kayıt eklersen seninki kazanır, kaldırınca yerleşik hâline döner.

Takma ad yazarken: düz metin tam kelime olarak ve çoğuluyla eşleşir
(`firewall` → `firewalls`). Regex gerekiyorsa `\b` sınırlarını kendin yaz
(`r"\baws\b"`), yoksa `AWS` her `awstruck` içinde eşleşir. Her takma ad için
otomatik olarak bir düz metin "çapa" çıkarılır ve regex ancak o metin satırda
varsa çalıştırılır; testler her kaydın çapasının bulunduğunu doğrular.

Madenci gürültüyü şöyle eler: sıradan bir kelimeyi ancak aynı satırda zaten
tanınan bir teknoloji varsa aday sayar; şirketin kendi adını, başlık
kelimelerini, mevcut takma adların yarısını ("Active", "Directory") ve
çoğullarını ("Dockerfiles") dışarıda bırakır.

## Talep skoru nasıl hesaplanır

İki kanal var ve boyları çok farklı: yüzlerce işveren sorusu, onlarca
yakalanmış ilan metni. Ham toplama sorular kazanırdı, o yüzden her kanal kendi
en güçlü kaydına göre ölçeklenip harmanlanır:

```
talep = 100 × (0.65 × ilan_ağırlığı/en_yüksek + 0.35 × soru_sayısı/en_yüksek)
```

İlan ağırlığı, teknolojinin ilanın neresinde geçtiğine bakar:

| Bölüm | Ağırlık |
| --- | --- |
| Zorunlu / sorumluluklar ("Requirements", "Aranan nitelikler", "Elvárás") | 2.0 |
| Başlıksız gövde | 1.0 |
| "Artı olur" ("Nice to have", "Előny", "Tercihen") | 0.5 |
| Yan haklar, şirket tanıtımı ("What we offer", "Rólunk") | 0.0 |

Açık hesabında hedef yıl, ilanların o teknoloji için istediği yılların
medyanıdır; hiçbir ilan yıl belirtmemişse 3 varsayılır. Hiç kaydın yoksa açık
talebin tamamı, sığ kaldıysan eksik kaldığın orandır.

**"Kayıtsız" bilmiyorsun demek değil** — profilinde, iş açıklamalarında, ön
yazılarında ve bugüne kadar verdiğin cevaplarda hiç geçmiyor demek. Çoğu zaman
CV açığıdır; profile ekleyince bir sonraki raporda düşer.

## Sınıflandırmalar

- **Alan** (kategori) — Her teknoloji bir alana bağlıdır ve alanlar ayrıca
  toplulaştırılır. "CI/CD ve Sürüm: 6 teknolojinin 0'ı sende" tek bir eksik
  araçtan daha pahalı bir bulgudur.
- **İş ailesi** — İlan başlığı puanlanarak seçilir, ilk eşleşme değil: özel
  bir işaret ("traction") genel olanı ("system") yenebilsin diye. Başlık
  belirsizse ilan metninin en güçlü işaretleri oy kullanır.
- **Kıdem** — Başlıktan okunur: Başlangıç / Orta / Kıdemli / Lead / Yönetici.
- **Çalışma şekli ve ülke** — LinkedIn'in konum metninden çıkarılır
  ("Madrid, Community of Madrid, Spain (Hybrid)" → Spain / Hybrid). `jobs`
  tablosundaki `detected_country` bir yönlendirme kararıdır, coğrafya değil —
  satırların çoğunda "Default/Other" yazar, o yüzden kullanılmaz.
- **Alan dışı ilan** — Tanınan teknoloji sayısı 1'i geçmeyen ilan. Oranı
  yüksekse sorun beceride değil, arama filtresindedir.

## Veri nereden geliyor

| Kaynak | Tablo |
| --- | --- |
| İlan metinleri | `data/linkedin_apply.db` → `job_descriptions` |
| Başlık, şirket, konum | `data/linkedin_apply.db` → `jobs` (job_id ile birleştirilir) |
| İşveren soruları | `question_answers`, `application_answers`, `answer_memory` |
| Senin beyanların | `profile.json`, iş geçmişi, sertifikalar, ön yazılar, `skills` |

Yakalama hiçbir zaman başvuruyu bozamaz: her giriş noktası kendi hatasını
yutar. Rapor korpus büyüdükçe daha seyrek tazelenir (5 → 25 → 100 ilanda bir),
çünkü her üretim bütün korpusu yeniden ayrıştırır.

## Test

```
.venv\Scripts\python.exe -m unittest tests.test_tech_analysis
```
