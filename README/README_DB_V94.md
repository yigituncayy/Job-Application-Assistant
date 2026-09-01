# V94 temiz veritabanları

Bu paketi yalnız program tamamen kapalıyken proje köküne çıkar.

1. Mevcut `data/external_local_memory.db` ve `data/ai_repair.db` dosyalarının
   yedeğini al.
2. Programın kapalı olduğundan emin ol.
3. Bu ZIP'i proje köküne çıkarıp iki DB dosyasının üzerine yaz.
4. Eski DB'lere ait `-wal` ve `-shm` dosyaları kaldıysa program kapalıyken
   yedek klasörüne taşı; yeni DB'lerle eski WAL dosyalarını karıştırma.

## Yapılan temizlik

- `external_local_memory.db`: 115 doğrulanmamış/kirli cevap kaldırıldı.
- 238 ilan, 32 başvuru, 1.276 alan olayı ve 15 skill kaydı korundu.
- Yalnız kullanıcı tarafından doğrulanan üç Türkiye kuralı eklendi:
  çalışma hakkı `Evet`, çalışma izni gereksinimi `Hayır`, Türkiye sponsorluğu
  gereksinimi `Hayır`.
- `ai_repair.db`: 14 kanıtsız knowledge rule ve 287 kanıtsız field-feedback
  kaydı temizlendi; 215 incident ve 474 model-usage telemetrisi korundu.
- `linkedin_apply.db` ve `external_apply.db` değiştirilmedi.

Her iki SQLite dosyası da `PRAGMA integrity_check = ok` sonucu verdi ve bağımsız
dosya haline getirildi; pakette WAL/SHM bulunmaz.
