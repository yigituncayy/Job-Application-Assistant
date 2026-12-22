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

Pencerenin etiketleri İngilizce (rapor hâlâ Türkçe; ikisi aynı veriyi
gösteriyor). Yedi sekme, hepsi başlığa tıklayınca sıralanır:

- **Summary** — Alan alan nerede durduğun; yanında ülke, kıdem, istenen dil ve
  çalışma şekli kırılımı.
- **Plan** — Öğrenme sırası. Aşağıya bak.
- **Roles** — Her iş ailesinin gerçekte istediği yığın.
- **Gaps** — Açık listesi, talep skoruna göre. Filtre kutusu var.
- **Strengths** — Piyasanın istediği ve senin zaten karşıladıkların.
- **Adverts** — İlan başına uyum yüzdesi; çift tıkla LinkedIn'de açılır.
- **Dictionary** — Aşağıya bak.

Analiz ayrı bir thread'de çalışır, sonucu bir kuyrukla ana thread'e verir;
pencere hiçbir zaman donmaz.

**Adverts sekmesindeki hazır görünümler** dört yüz ilanda metin kutusunun
ulaşamadığı yere gider: liste uyuma göre sıralı olduğu için asıl bakılması
gereken satırlar en dipte kalır. *Poor fit (<60%)*, *Off target*, *Remote* ve
*Senior* tek tıkla oraya götürür; sayaç kaç ilanın elendiğini söyler.

## Öğrenme sırası (Plan sekmesi)

Açık listesi teknolojileri **piyasanın ne kadar yüksek sesle istediğine** göre
sıralar. Bu aynı soru değildir: *bunu öğrenirsem bana ne olur?* İkincisini
ancak gerçek ilanlardan oluşan bir korpus cevaplayabilir, ve burada tam olarak
öyle ölçülür — her ilan, o teknoloji sendeymiş gibi yeniden puanlanır.

İki sayı, çünkü farklı şeyler söylerler:

| Sütun | Anlamı |
| --- | --- |
| **Adds** | Ortalama uyuma eklediği puan. Kesindir ve **sıradan bağımsızdır** — uyum bildiklerine göre doğrusaldır, A'yı öğrenmek B'nin değerini değiştirmez. |
| **Clears 80%** | Eşiği aşan ilan sayısı. **Kümülatiftir** — bir ilanın eşiği aşması için eksiklerinin tamamının kapanması gerekir, o yüzden üstündeki satırlara bağlıdır. |

Gerçek korpusta (405 ilan) ilk on satır ortalama uyumu %76.2'den %88.7'ye,
%80 ve üzeri ilan sayısını 155'ten 270'e çıkarıyor.

Listenin başındaki satırlar çoğu zaman öğrenilecek şeyler değil, **CV'ye
yazılacak** şeylerdir: zaten bildiğin ama hiçbir kaydında geçmeyen bir
teknoloji burada hiç bilmediğin biri gibi görünür. Öyleyse ucuz çözüm CV.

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
- **Kıdem** — Junior / Mid / Senior / Lead / Manager, **veya Unstated**.
  Çoğu BT başlığı hiçbir şey söylemez: gerçek korpusun %91'i "System Engineer"
  ve benzeriydi, hepsine "Orta" demek başlığın hiç yapmadığı bir iddiaydı.
  Başlık susuyorsa ilanın istediği yıl karar verir (7+ Senior, 4+ Mid, 1+
  Junior); o da yoksa **Unstated**, çünkü bilmemek bir seviye değildir.
- **Çalışma şekli ve ülke** — LinkedIn'in konum metninden çıkarılır
  ("Madrid, Community of Madrid, Spain (Hybrid)" → Spain / Hybrid). `jobs`
  tablosundaki `detected_country` bir yönlendirme kararıdır, coğrafya değil —
  satırların çoğunda "Default/Other" yazar, o yüzden kullanılmaz.
  Kanada ve ABD ilanları ülke yerine eyalet kodunda biter ("Toronto, ON"), ve
  16 Ontario ilanı "ON" adlı bir ülke olarak sayılıyordu; `_SUBDIVISIONS` o
  kodları ülkelerine çevirir, tanımadığı kısaltmayı ise bir ülke uydurmak
  yerine düşürür.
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

## Ölçek

405 ilana çıkınca tam analiz 13 saniye sürüyordu ve bunun üçte ikisi tek bir
yerdeydi: her kayda "senin çapalarından biri bu satırda var mı?" diye sormak,
satır başına 130 kayıt × ~6 çapa = **23 milyon** alt dizi araması. Çapalar düz
metin olduğu için hepsi tek bir taramada bulunabilir:

- `_anchor_index()` bütün çapaları **tek bir trie regex**'ine derler (düz
  `a|b|c` alternasyonuna göre ölçülen hızlanma ~20x) ve yalnızca adı geçen
  birkaç kaydın gerçek deseni çalışır.
- Tarama örtüşmesiz olduğu için "azure devops" içindeki "azure"yi yutuyordu;
  iç içe geçen bir çapa artık kendini içeren her çapaya kayıtlarını devreder,
  o yüzden "Azure DevOps" yazan bir ilan hem Azure hem Pipeline Tools sayılır.
  Bu bir hız değişikliği değil, düzeltilmiş bir hataydı.
- `_SECTION_RULES` bucket başına tek bir derlenmiş alternasyona indi.

Sonuç: **13s → 4s**. Süre korpusla doğrusal büyür, o yüzden ölçüm
`tools/logs.py` değil, `cProfile` ile alınmıştır.

## Test

```
.venv\Scripts\python.exe -m unittest tests.test_tech_analysis
```
