# Project Map

Bookmarks, read in every session: one line per directory, no file or function lists. Updated in the same commit when a directory, a feature marker or a shared helper is added, moved or removed.

## Directories
- `image/` → PostgreSQL, Patroni, etcd, pgBackRest ve PgBouncer imajı; küme kontrolü, yedek döngüsü, geri yükleme tatbikatı, izleme ve uyarı, PgBouncer ayarı ve rolü
- `haproxy/` → istemci yönlendirme ayarı
- `scripts/` → host'ta çalışan betikler: ilk kurulum, uygulama veritabanı ve rolleri, düğüm güncelleme, erişim denetimi, lab'da devralma denemesi; yedek makinesinde çalışan depo snapshot'ı; betiklerin lint'i; `update/` → major yükseltme ön kontrolü ve provası
- `lab/` → tek makinede üç düğüm için ortam dosyaları, devralmaya dayanan örnek istemci
- `docs/` → araştırma, operasyon, kararlar, görevler

## Feature index
`git grep --untracked -n "FEATURE: <name>" -- . ':!.claude' ':!docs' ':!CLAUDE.md' ':!CHANGELOG.md'`

| Feature | Where |
|---|---|

## Shared helpers
| What it does | Where |
|---|---|
| Küme bir düğümü kaybetmeye hazır mı | `image/cluster.py healthy` |
| Son yedek yeterince yeni mi, sonrasında WAL boşluğu var mı | `image/cluster.py backup-check` |
| Son yedek gerçekten açılıyor mu | `image/drill.py now` |
