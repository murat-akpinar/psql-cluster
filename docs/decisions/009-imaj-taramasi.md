# 009 - İmaj taraması kapısı

_Date: 2026-12-31 · Status: accepted_

## Context
Trivy, `psql-cluster:18.7-2` için 124 Debian paketi ve 30 `gosu` bulgusu, `haproxy:3.4.11-alpine` için 3 bulgu verdi (CRITICAL, HIGH). Debian bulgularının hiçbirinin yayımlanmış düzeltmesi yok; "temiz" kapısı bizim yapabileceğimiz bir şeyle geçmiyordu.

## Decision
Kapı `--ignore-unfixed` ile çalışır. Düzeltmesi olan bulgu ya giderilir ya da burada gerekçesiyle durur.

## Rationale
Kapı, elimizde yapacak bir iş varken kırmızı olmalı. `gosu` yalnızca root olarak başlatmada kullanılır, imaj hep `postgres` ile çalışır; bu yüzden silindi.

## Alternatives
- Her bulguyu engel saymak — Debian düzeltene kadar hiçbir faz kapanmaz.
- `.trivyignore` — bugün yalnızca bir istisna var, gerekçesi burada daha iyi görünür.

## Consequences
- `--ignore-unfixed` düzeltmesiz kritik açığı da gizler; faz kapanışında seçeneksiz tarama da okunur.
- PgBouncer: CVE-2026-145678…145686 yanlış alarm. Sürüm notlarına göre 1.26.2'de düzeltildi, imajdaki sürüm 1.26.2; Trivy PGDG paketini Debian kaydıyla karşılaştırıyor.
- İstisna: HAProxy imajındaki `busybox`, CVE-2026-124747 (`wget` ile FTP indirme). Hiçbir yerde `wget` çalıştırmıyoruz ve 2026-12-31'de daha yeni 3.4 imajı yok. Yeni HAProxy imajında kalkar.
