EXTERNAL V96 - FORM LANGUAGE, SQLITE RECOVERY, MODE-2 TAB PRESERVATION
=====================================================================

Bu paket V95 uzerine uygulanacak DELTA pakettir.
Yalniz V96'da degisen dosyalari icerir.

KOK DUZELTMELER
---------------
1. Form cevap dili artik ilan ulkesinden secilmez.
   - Turkiye'deki Ingilizce forma Ingilizce cevap verilir.
   - Dil, canli soru/etiket/form metni ve gorunen seceneklerden belirlenir.
   - Ikamet, vatandaslik ve is lokasyonu yalniz veri olarak kullanilir.

2. SQLite bozulmasi bir Mode-2 sekme zincirini durdurmaz.
   - linkedin_apply.db
   - external_apply.db
   - external_local_memory.db
   - ai_repair.db
   Pozitif bozulma kanitinda DB, WAL ve SHM birlikte data/corrupt_db altina
   karantinaya alinir; temiz sema acilarak siradaki ilana devam edilir.
   Kilit/izin gibi normal hatalar bozulma sanilip silinmez.

3. Kapali React/SME combobox dogrulamasi duzeltildi.
   - Popup kapandiktan sonra aria-selected dugumu kaybolsa bile widget'in
     committed canli degeri dogrulama kanitidir.
   - Sadece yazilmis ama secilmemis metin committed degilse kabul edilmez.
   - Turkey/Turkiye gibi ulke esdegerleri dogru karsilastirilir.

4. Telefon dogrulamasi duzeltildi.
   - Ayri +90 secici ile E.164 yazilmis numara, profildeki ayni milli numarayla
     eslesir.
   - Yanlis ulke kodu ayni abone rakamlarini tasisa bile reddedilir.

5. Mode 2 Ctrl+C davranisi degistirildi.
   - Yalniz Mode 2 acik-sekme akisi icinde mevcut ilan atlanir.
   - Kullanici tarafindan acilmis root sekme kapatilmaz.
   - Sistem siradaki root sekmeye gecer.
   - Ctrl+Alt+P manuel duraklat/devam kisayolu aynen korunur.

KURULUM
-------
ZIP'i V95 kurulumunun kokune cikartin ve dosyalarin ustune yazilmasina izin
verin. Veritabani dosyalari bu pakete dahil degildir. Mevcut saglikli DB'ler
korunur; bozukluk calisma aninda otomatik ve kayipsiz karantinaya alinir.

DOGRULAMA
---------
- V96 hedefli senaryolar: 6/6
- V90-V95 capraz regresyon: 37/37
- Eski yapisal dogrulama sozlesmeleri: 2/2
- Python compile kontrolu: 159 dosya, 0 hata
