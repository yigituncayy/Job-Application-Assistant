# LinkedIn Apply Assistant v3.2 — Easy Apply + External Apply

Bu sürüm iki çalışma modunu **process seviyesinde ayırır**.

```text
run.bat / start.bat
        |
        v
     main.py                (sadece launcher)
     /     \
    /       \
Easy Apply   External Apply
subprocess    subprocess
    |            |
easy_main.py  external_main.py
    |            |
mevcut app/*  app/external/*
```

## En önemli garanti: Easy Apply korunuyor

`easy_main.py`, yüklediğin çalışan `main.py` dosyasının birebir kopyasıdır. Aşağıdaki Easy Apply çekirdek dosyaları da yüklediğin arşivle SHA-256 olarak birebir aynıdır:

- `app/linkedin.py`
- `app/answer_engine.py`
- `app/question_form.py`
- `app/resume_selector.py`
- `app/browser.py`
- `app/database.py`
- `config.json`

Kontrol için:

```bat
.venv\Scripts\python.exe verify_easy_core.py
```

External modüllerinin hiçbiri Easy Apply subprocess'i tarafından import edilmez. External import/runtime hatası olursa o subprocess kapanır ve launcher menüsüne dönersin; Easy Apply dosyalarına dokunulmaz.

## Başlangıç

Normal şekilde:

```bat
start.bat
```

veya:

```bat
run.bat
```

Menü:

```text
[1] Easy Apply
[2] External Apply
[0] Çıkış
```

Debug/izolasyon için menüyü tamamen atlayabilirsin:

```bat
run_easy_only.bat
run_external_only.bat
```

`run_easy_only.bat` doğrudan yüklediğin eski main mantığının kopyası olan `easy_main.py` dosyasını çalıştırır. Launcher veya External tarafında bir hata olsa bile bu yol bağımsızdır.

### 1 — Easy Apply

Eski çalışan sistem aynen çalışır. Easy Apply filtresi, `currentJobId`, pagination, CV seçimi, soru motoru, 120 sn timeout vb. mevcut `app/linkedin.py` akışındadır ve değiştirilmemiştir.

### 2 — External Apply

External mod:

1. Aynı Brave/CDP oturumunu açar.
2. Sen LinkedIn Jobs'ta keyword/location/date/experience/remote vb. filtreleri ayarlarsın.
3. Eğer Easy Apply filtresi açıksa **yalnızca `f_AL` filtresini** external process içinde kaldırır; diğer filtreleri korur.
4. LinkedIn sonuçlarını mevcut sırayla tarar.
5. `Applied` ilanları atlar.
6. Easy Apply ilanlarını **asla açmaz**; `EASY_APPLY_SKIPPED` olarak external DB'ye yazar.
7. External Apply butonunu ana search sekmesinde tıklamak yerine disposable LinkedIn sekmesinde çözer.
8. Redirect sonrası gerçek ATS URL'sini bulur.
9. ATS router karar verir:
   - Ashby → Shortlist
   - Lever → Shortlist
   - SmartRecruiters → Shortlist
   - Workable → Shortlist
   - Greenhouse / Workday / SuccessFactors / Siemens / diğer ATS → Local fallback
10. Shortlist URL'leri doğrudan MCP queue'ya gönderilir.
11. Prefill sonrası terminalde review/onay vardır.
12. `start_applying` ayrıca sorulur; varsayılan **Hayır**dır.
13. Shortlist dışı ATS'ler istersen ayrı local motorla işlenir.

## Shortlist bağlantısı — Continue/Groq gerekmiyor

Runtime'da Continue veya Groq kullanılmaz. Python subprocess doğrudan:

```text
Python -> npx mcp-remote -> https://shortlist.jobs/mcp
```

şeklinde Shortlist MCP'ye bağlanır.

Bunun sonucu:

- Groq 8K TPM limiti external crawler'ı etkilemez.
- Groq günlük token limiti external crawler'ı etkilemez.
- Continue'ın tool approval UI'si runtime'a dahil değildir.
- İlk Shortlist bağlantısında `mcp-remote` OAuth gerekirse tarayıcı authentication akışı açabilir.

Node/npm/npx sistemde kurulu olmalıdır.

## Shortlist adapter uyumluluğu

Adapter iki API biçimini test eder:

- güncel doğrudan tool isimleri (`add_to_queue`, `prefill_job`, ...)
- daha önce hesabında gördüğümüz aggregate/action tool yapısı (`manage_queue`, `bot_control`, ...)

Her çalışmada gerçek tool catalog'u okunur. Debug kopyası:

```text
data\external_debug\shortlist_tools.json
```

## External DB izolasyonu

Easy Apply:

```text
data\linkedin_apply.db
```

External tracking:

```text
data\external_apply.db
```

Local fallback cevap/skill hafızası:

```text
data\external_local_memory.db
```

Son iki dosyanın ikisi de yalnız External Apply'e aittir. Easy Apply DB'ye hiçbir external sınıf yazmaz.

External DB durum örnekleri:

```text
DISCOVERED
URL_RESOLVING
EASY_APPLY_SKIPPED
ALREADY_APPLIED
SHORTLIST_QUEUEING
SHORTLIST_QUEUED
SHORTLIST_PREFILLING
SHORTLIST_PREFILLED
SHORTLIST_APPROVED
SHORTLIST_APPLY_STARTED
SHORTLIST_BATCH_FINISHED
LOCAL_PENDING
LOCAL_IN_PROGRESS
LOCAL_SUBMITTED
LOCAL_MANUAL_REQUIRED
MANUAL_REVIEW
FAILED
```

DB görüntüleme:

```bat
.venv\Scripts\python.exe external_manage.py jobs
.venv\Scripts\python.exe external_manage.py pending
```

Belirli ilanı reset:

```bat
.venv\Scripts\python.exe external_manage.py reset LINKEDIN_JOB_ID
```

## Local ATS fallback

Shortlist route'una girmeyen URL'ler çöpe atılmaz. Ayrı ve izole motor şunları tanır:

- Siemens
- Greenhouse
- Lever (normalde Shortlist'e gider, local motor da adapter içerir)
- Workday
- SmartRecruiters (normalde Shortlist'e gider)
- SuccessFactors
- Generic web form fallback

Bu subsystem `app/external/local_engine/` altındadır. Easy Apply modüllerine import bağı yoktur.

Local fallback CV'leri şu sırayla arar:

1. Proje kökü
2. `assets\`
3. `%USERPROFILE%\Desktop`
4. `%USERPROFILE%\OneDrive\Desktop`
5. `external_config.json -> local_fallback.resume_search_paths`

Beklenen dosya adları:

```text
Candidate_CV.pdf
Candidate_CV_International.pdf
```

CV kuralı:

- varsayılan: `Candidate_CV.pdf`
- Netherlands / Belgium / Ireland / United Kingdom: `Candidate_CV_International.pdf`

## Local profile kaynak değerleri

Local fallback için Easy Apply config'i değiştirilmez. Ayrı canonical profile runtime'da hazırlanır:

- English: Professional / C1
- German: Beginner / A1
- total work experience: 3
- notice: 0
- driving licence: Yes
- relocation: Yes
- availability: Immediately
- NORTHWIND: Apr 2025 — May 2026, current = No
- Türkiye dışı work authorization = No
- Türkiye dışı sponsorship = Yes

Bilinmeyen zorunlu soruda mevcut local answer engine terminalden sorar ve External local memory DB'ye kaydeder.

## Güvenlik / hata davranışı

- LinkedIn challenge/checkpoint görülürse bypass denenmez; otomasyon durur.
- CAPTCHA / 2FA / e-posta doğrulaması local fallback'te manuel checkpoint olur.
- Shortlist submit, prefill sonrası ayrıca onaylanır.
- Generic bilinmeyen sitelerde final submit varsayılan olarak otomatik değildir.
- External URL çözümleme ana LinkedIn search sekmesini kullanmaz; geçici sekme açar.
- External hata Easy Apply subprocess'ini etkileyemez.

## Testler

```bat
self_test.bat
```

Self-test:

- Easy Apply SHA-256 integrity
- Python compile
- ATS routing
- External DB isolation
- LinkedIn URL/filter davranışı
- launcher process isolation
- canonical local profile
- generic total experience/current employment
- fake direct Shortlist MCP
- fake aggregate Shortlist MCP

Bu ortamda yeni integration testleri **11/11 geçti**. Ayrıca local fallback'in temelini aldığımız önceki External Apply Pro v0.3.1 test paketi **21/21 geçti**.

Canlı LinkedIn/Shortlist submit testi bu sandbox'ta hesabına erişim olmadığı için yapılmadı. İlk gerçek çalıştırmada önce az sayıda ilanla external mode'u doğrula.
