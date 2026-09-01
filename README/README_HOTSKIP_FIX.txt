HOT-SKIP + LOCAL ROUTING FIX
============================

KURULUM
-------
ZIP'i proje köküne (C:\linkedin_apply_assistant_v31\) çıkart, üzerine yaz.
Başka hiçbir dosya değişmiyor. Easy Apply'a dokunulmadı.

Değişen 4 dosya:
    app/external/local_engine/exceptions.py   <- HotSkip(BaseException)
    app/external/local_fallback.py            <- watchdog + sinyal + timeout
    app/external/linkedin_scanner.py          <- URL çözme kaldırıldı
    app/external/ats_router.py                <- Shortlist fail-safe

Yeni dosya:
    tests/test_hotskip_routing.py

DOĞRULAMA
---------
    python verify_easy_core.py
    python -m pytest tests/test_hotskip_routing.py -q
        -> 22 passed

1. HOT-SKIP NEDEN ÇALIŞMIYORDU
------------------------------
İki ayrı bug aynı anda:

a) İptal sinyali (SkipCurrentJob) Exception alt sınıfıydı. Fill yolunda 61
   adet savunma amaçlı `except Exception` var (bozuk ATS DOM'u için gerekli).
   Bunlar iptali de yutuyordu. En net örnek form_engine.py:1149 — telefon/ülke
   dropdown döngüsü, try@1128 ... except Exception@1187 arasında.
   Sonuç: ekranda mesaj çıkıyor, döngü devam ediyordu.

   Çözüm: HotSkip artık BaseException'dan türüyor. KeyboardInterrupt gibi;
   hiçbir `except Exception` yakalayamaz. SkipCurrentJob normal iş akışı
   atlamaları için Exception olarak kaldı.

b) SIGINT handler'ı `raise KeyboardInterrupt` yapıyordu. Playwright sync API
   greenlet kullanır; sinyal dispatcher greenlet'i içindeyken exception yanlış
   frame'e teslim edilir ve Playwright'ın kendi hata yönetimi onu yutar.

   Çözüm: handler artık HİÇ raise etmiyor, sadece Event set ediyor. Ayrı bir
   watchdog thread'i Event'i görünce o işe ait sayfaları kapatır — bloke
   Playwright çağrısı anında TargetClosedError ile düşer. Bloke bir sync
   çağrıyı sinyalle kesemezsin, ama hedefini kapatarak düşürebilirsin.

Ek olarak:
- navigation_timeout_ms 60s -> 15s. Eskiden page.goto sırasında Ctrl+C bir
  dakika ölüydü.
- cancel_check artık page.goto'dan ÖNCE bağlanıyor (eskiden sonra bağlanıyordu,
  yani işin en uzun bekleme anı korumasızdı).
- Dış handler'lar da HotSkip yakalıyor; hot-skip'lenen ilan artık yanlışlıkla
  LOCAL_FAILED değil LOCAL_SKIPPED oluyor.

2. URL ÇÖZME KALDIRILDI
-----------------------
ExternalUrlResolver import'u, örneği ve tek çağrı noktası silindi. Her ilan
artık doğrudan LinkedIn detay sayfasından LinkedInHandoffAdapter ile Local
ATS'e gidiyor.

Kazanç: ilan başına bir sekme açma/kapama daha az, taramanın en kırılgan adımı
yok oldu. url_resolver.py dosyası projede duruyor ama artık hiç import edilmiyor
- istersen silebilirsin.

3. SHORTLIST
------------
Devre dışı, ama silinmedi — tekrar açmak istediğinde duruyor.

Eklenen fail-safe: route() artık `shortlist_enabled AND ats in
shortlist_supported` istiyor. Eskiden supported-set tek başına yeterliydi,
yani eski/bayat bir set ilanı sessizce Local ATS'ten kaçırabilirdi.

Tekrar açmak için ATSRouter.__init__ içinde:
    self.shortlist_enabled = True
    self.shortlist_supported = {"lever", "greenhouse", ...}
İkisi birden gerekli.

4. TEST EDERKEN NE BEKLEMELİSİN
-------------------------------
Ctrl+C bastığında:
    [HOT-SKIP] Ctrl+C alındı — mevcut ilan iptal ediliyor...
    [HOT-SKIP] ... external sekme kapatıldı, LinkedIn'e dönüldü; sıradaki ilana

İkinci satır eskiden hiç gelmiyordu. Gelmiyorsa bana söyle.

En kötü senaryo artık ~1-2 saniye (watchdog poll aralığı 0.2s + sayfa kapanma).
