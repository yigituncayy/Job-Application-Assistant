# LinkedIn Apply Assistant v3.1

Bu sürüm önceki karmaşık ilan kuyruğu ve kart-tıklama mantığının yerine sıfırdan yazılmış sade akışı kullanır.

## Temel davranış

- Brave gerçek remote-debugging modunda açılır.
- Kullanıcı LinkedIn Jobs aramasını ve Easy Apply filtresini ayarlar.
- Program yalnızca adresi `https://www.linkedin.com/jobs/search/` ile başlayan sekmeyi kullanır.
- İlan kartına, başlık bağlantısına veya sağdaki `X` düğmesine tıklanmaz.
- Seçilecek iş yalnızca aynı arama adresindeki `currentJobId` parametresi değiştirilerek sağ panelde açılır.
- Böylece tarayıcı `/jobs/view/` sayfasına gitmez ve filtreli arama sayfasından ayrılmaz.
- Soldaki ilanlar yukarıdan aşağı tek tek işlenir; önceden bütün liste çıkarılmaz.

## Easy Apply sırası

1. **Contact info:** Alanlara ve CV ayarlarına dokunulmadan yalnızca görünür `Next` tıklanır. Alt aksiyon çubuğu form gövdesinden ayrı olsa da bulunur.
2. **Resume:** CV kararı yalnızca bu ekran açıldıktan sonra verilir. Ülkeye göre doğru PDF tam dosya adıyla seçilir ve ardından `Next` tıklanır.
3. **Additional Questions:** Kayıtlı cevaplar kullanılır. Yeni soruda terminalde beklenir ve cevap veritabanına yazılır.
4. **Review:** `Follow company` işareti kaldırılır.
5. **Submit:** Başvuru gönderilir ve başarı mesajı doğrulanır.

## v3.1 düzeltmesi

- CV seçimi Contact ekranından önce yapılmaz ve terminale yazılmaz.
- Başvuru panelinin yalnızca iç formu değil, alt footer/aksiyon çubuğu da kapsanır.
- `Next`, `Review` ve `Submit application` düğmeleri form gövdesinin kardeş elemanı olsa bile bütün aktif modal içinde aranır.
- Uzun ve kendi içinde kaydırılan sayfalarda düğme görünür alana getirilir.
- İlan kartındaki Dublin/İrlanda gibi konumlar daha sağlam okunur.

## CV seçimi

- Varsayılan: `Candidate_CV.pdf`
- Hollanda, Birleşik Krallık, İrlanda ve Belçika: `Candidate_CV_International.pdf`

Dosya adı tam olarak eşleşmezse otomasyon yanlış CV seçmek yerine durur.

## Kurulum

1. ZIP'i tamamen `C:\linkedin_apply_assistant_v31` gibi ayrı bir klasöre çıkar.
2. Eski otomasyon CMD ve Brave pencerelerini kapat.
3. `install.bat` çalıştır.
4. `start.bat` çalıştır.
5. Açılan Brave penceresinde LinkedIn'e giriş yap.
6. Jobs aramasını ve Easy Apply filtresini ayarla.
7. Terminalde `ENTER` tuşuna bas.

Yeni klasörde veritabanı yoksa, aynı üst klasörde bulunan önceki sürümler arasından en güncel `data\linkedin_apply.db` otomatik kopyalanır. LinkedIn oturumu için ilk çalıştırmada tekrar giriş gerekebilir.

## Yönetim

```bat
manage.bat jobs
manage.bat questions
manage.bat skills
manage.bat set-skill "VMware" 2
manage.bat reset-job 4445034203
```

## Güvenlik durdurmaları

CAPTCHA, kimlik doğrulama, hesap kısıtlaması veya başvuru limiti görülürse otomasyon durur. Bu kontrolleri aşmaya çalışmaz.

## Hata kayıtları

Bir başvuru adımı tamamlanamazsa aşağıdaki klasöre PNG, HTML ve JSON bırakılır:

```text
data\debug
```
