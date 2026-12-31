# 010 - WAL arşive girene kadar replikada da bekler

_Date: 2026-12-31 · Status: accepted_

## Context
`archive_mode=on` iken replika, aldığı her segmenti "arşivlendi" sayar ve siler. Arşiv geride kalmışken primary devredilirse bekleyen WAL'ı kimse göndermez; lab'da üç segment böyle kayboldu. Deneme kümesinde 15 segmentlik kayıp üretildi.

## Decision
`archive_mode=always`: üç düğüm de bir segmenti arşivde görmeden silmez. Göndermek primary'nin işidir; replika bekler, yalnızca arşiv o segmenti atlayıp ilerlediyse kendisi gönderir (`cluster.py archive`).

## Rationale
PostgreSQL'in kendi özelliğidir. Bekleyen WAL her düğümde durduğu için primary makinesi tamamen kaybolsa da arşiv tamamlanır.

## Alternatives
- Yedek döngüsünün bekleyen segmentleri kopyalaması — iki tur arasında silinen segment kaçar.
- Büyük `wal_keep_size` — yalnızca süreyi uzatır, yeni primary yine göndermez.
- Üç düğümün de her segmenti göndermesi — pgBackRest aynı dosyanın iki yerden yazılmasını desteklemez.

## Consequences
- pgBackRest `always` ayarını varsayılan olarak reddeder; `PGBACKREST_ARCHIVE_MODE_CHECK=n` bunu açar. "Tek gönderen" koşulunu artık `cluster.py archive` sağlar.
- `archive_command` içinde `pgbackrest` sözcüğü geçmek zorundadır, yoksa yedek alınmaz (hata 068).
- Arşiv uzun süre kapalı kalırsa yalnızca primary'nin değil, üç düğümün de diski dolar.
- Aynı anda tek düğüm gönderir: depodaki `archive/main/push.lock` kilidi. Kilit alınamıyorsa (ör. kilit servisi olmayan NFSv3) hiçbir düğüm göndermez ve nedeni log'a yazılır; NFSv4 kullan.
- Yanıt vermeyen (hata da döndürmeyen) bir NFS bağı artık replikanın durmasını da geciktirir; eskiden yalnızca primary etkilenirdi.
- `18.7-5` ve öncesine dönmeden önce `archive_mode` yeniden `on` yapılır; eski imaj `always` ile yedek alamaz.
