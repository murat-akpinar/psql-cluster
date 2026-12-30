# 004 - Yedek

_Date: 2026-12-31 · Status: accepted_

## Context
Replikasyon yanlış silmeye karşı korumaz; üç makinenin birden kaybı da karşılanmalı.

## Decision
pgBackRest: haftalık tam, günlük fark, sürekli WAL arşivi, AES-256 şifreli, 4 tam yedek saklanır. Depo, düğümlere başka bir makineden bağlanan `BACKUP_DIR`. Yedek yaşına bakıp gerekeni alan küçük bir döngü zamanlar.

## Rationale
Yaşa bakan döngü failover'dan sonra kendiliğinden doğru düğümde devam eder; cron saatini kaçırmak yedeği atlatmaz.

## Alternatives
- S3 — aynı araç destekler, birkaç `PGBACKREST_REPO1_*` değişkeni; nesne depolama varsa daha iyidir (dış lokasyon, silmeye karşı kilit).
- `pg_dump` — zamanda geri dönüş yok.
- cron — imaja paket ekler, failover'ı bilmez.

## Consequences
Üç makine birden giderse en çok yaklaşık bir dakikalık veri kaybolur. Depo düğümlere yazılabilir bağlıdır: bir düğümü ele geçiren yedeği de silebilir; ikinci, salt eklenebilir depo ileride. Geri yüklenmemiş yedek yedek sayılmaz.
