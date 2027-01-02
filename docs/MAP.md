# Project Map

Bookmarks, read in every session: one line per directory, no file or function lists. Updated in the same commit when a directory, a feature marker or a shared helper is added, moved or removed.

## Directories
- `docker/` → küme imajı: veritabanı düğümünün servisleri, yedek, tatbikat ve izleme
- `haproxy/` → istemci yönlendirme ayarı
- `scripts/` → host'ta ve yedek makinesinde çalışan işletim betikleri, lint; `update/` → major yükseltme ön kontrolü ve provası
- `lab/` → tek makinede üç düğüm için ortam dosyaları, devralmaya dayanan örnek istemci
- `docs/` → araştırma, operasyon, kararlar, görevler

## Feature index
`git grep --untracked -n "FEATURE: <name>" -- . ':!.claude' ':!docs' ':!CLAUDE.md' ':!CHANGELOG.md'`

| Feature | Where |
|---|---|
| `drill-clean-up` | `docker/drill.py` |
| `backup-retention` | `docker/cluster.py` |
| `unfinished-push` | `docker/cluster.py` |
| `client-access` | `docker/patroni.yml.tmpl` |
| `replica-from-backup` | `docker/patroni.yml.tmpl` |
| `pooler-lookup` | `docker/pgbouncer-role.sql` |
| `close-databases` | `scripts/create-app.sql` |
| `app-rights` | `scripts/create-app.sql` |
| `app-passwords` | `scripts/cluster.sh` |
| `snapshot-retention` | `scripts/snapshot-backup.sh` |
| `drop-failover-check` | `scripts/check-failover.sh` |
| `drop-access-check` | `scripts/check-access.sh` |
| `change-passwords` | `scripts/change-passwords.sql` |
| `rehearsal-clean-up` | `scripts/update/test-upgrade.sh` |
| `sample-removal` | `scripts/update/sample-upgrade.sh` |

## Shared helpers
| What it does | Where |
|---|---|
| 14 ve 16'nın imaj adları, hedef imajın 18 olduğunun denetimi; provalar için `pg_upgrade` adımları ve tablo özeti | `scripts/update/steps.sh` |
| Küme bir düğümü kaybetmeye hazır mı | `docker/cluster.py healthy` |
| Son yedek yeterince yeni mi, sonrasında WAL boşluğu var mı | `docker/cluster.py backup-check` |
| Primary'de hemen bir yedek al, türünü kendi seçer | `docker/cluster.py backup-now` |
| Bütün izleme denetimlerinin şu anki sonucu, grup başına bir satır | `docker/monitor.py check` |
| Son yedek gerçekten açılıyor mu | `docker/drill.py now` |
| Onay sorar: önceden yazılanı atar, yalnızca `y` kabul eder, `--yes`'e uyar | `scripts/confirm.sh` |
| Bir komutun çıktısını kontrol karakterlerinden arındırır, çıkış kodunu korur; görünmeyen ve yazı yönünü çeviren karakterlerin `sed` ifadesi (`unseen`) | `scripts/cleaned.sh` |
