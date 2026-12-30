# Araştırma notları

_2026-12-31. Kaynakların indirilmiş kopyaları `tmp/` altında (git'e girmez), bağlantılar en altta._

## Sürümler

| Bileşen | Seçilen | Neden |
|---|---|---|
| PostgreSQL | 18.7 | 19.0 çıkalı 6 hafta oldu. 18 serisi 2030-11'e kadar destekli, 7 düzeltme sürümü almış. |
| Patroni | 4.1.6 | 5.0.0 iki haftalık ve strict modun davranışını değiştiriyor (aşağıda). 4.1.6, PostgreSQL 18.7 ile uyumlu. |
| etcd | 3.6.18 | 3.7 daha yeni bir minor; 3.6 hâlâ yama alıyor. |
| HAProxy | 3.4.11 | LTS, 2031'e kadar destekli. |
| pgBackRest | 2.60.2 | Güncel sürüm; restore ve expire hatalarını düzeltiyor. |

## Veri kaybı

- Patroni'nin varsayılanı asenkron replikasyondur; primary çökerse son commit'ler **kaybolabilir**.
- `synchronous_mode`: yalnızca senkron replika otomatik terfi eder. Ama hiç replika kalmazsa primary tek başına yazmaya devam eder.
- `synchronous_mode_strict`: replika yoksa yazma **durur**. Her commit en az iki makinede olur. Seçilen bu.
- Strict modda bile kalan açıklar (Patroni dokümanı):
  - İstemci beklerken iptal edilirse commit yerelde görünür, replikada olmayabilir.
  - İstemci `synchronous_commit`'i `off` ya da `local` yaparsa garanti kalkar.
  - Primary ve senkron replika **aynı anda** kaybolursa üçüncü düğümde son işlemler eksik olabilir.
  - `patronictl failover` ile elle zorlanan terfi kayba yol açabilir. Normalde `switchover` kullanılır.
- Replikasyon yedek değildir: yanlış `DROP TABLE` anında üç düğüme de gider. Bunun çaresi pgBackRest ile zamanda geri dönüş (PITR).
- `archive-push-queue-max` bilerek ayarlanmadı: sınır aşılınca WAL'ı atar, PITR zinciri kopar. Bedeli: yedek deposu uzun süre erişilemezse `pg_wal` diski doldurur; izlenmeli.
- `failsafe_mode`: etcd tümden çökerse, bütün düğümler birbirini görüyorsa primary çalışmaya devam eder.

## Güvenlik

- Patroni dokümanı ilk korunacak yerin etcd olduğunu söyler: yazabilen kişi PostgreSQL ayarlarını değiştirebilir. İstemci sertifikası zorunlu.
- Patroni etcd'ye gRPC-gateway üzerinden gider; sertifikanın CN alanıyla kullanıcı doğrulama çalışmaz. CA'nın imzaladığı her sertifika etcd'ye girebilir, o yüzden `ca.key` sunucularda durmamalı.
- Patroni REST API'de GET açık kalır (HAProxy kontrolü için); durum değiştiren çağrılar istemci sertifikası ve parola ister.
- TLS istemciden PostgreSQL'e kadar kesintisizdir; HAProxy şifreyi açmaz.

## Güncelleme

- PostgreSQL minor (18.7 → 18.8): veri biçimi değişmez, düğüm düğüm yapılır. Her sürümün notu okunmalı: 18.7 notu bazı indekslerde `REINDEX` ve yeni tam yedek isteyebiliyor (`pg_basebackup` artımlı yedekleri için; pgBackRest'i ayrıca anmıyor).
- PostgreSQL major (18 → 19): düğüm düğüm **yapılamaz**, `pg_upgrade` ve kesinti gerekir. Ayrı bir iş.
- Patroni 5.0: strict modda `*` geri dönüşü kalktı; yalnızca Patroni'nin seçtiği replika commit'i onaylayabilir. Bizim için daha güvenli, ama birkaç düzeltme sürümü beklenmeli.
- etcd'de minor atlanmaz (3.6 → 3.7 → 3.8) ve küme sağlıklıyken üye üye yükseltilir.
- PGDG deposu paketlerin yalnızca son birkaç sürümünü tutar. Eski bir Dockerfile aylar sonra derlenmeyebilir; çalışan imaj saklanmalı (`docker save` ya da registry).

## Eklenti (extension) kurmak kolay mı?

Evet. PGDG deposunda PostgreSQL 18 için 219 paket var; bakılanların hepsi mevcut: pgvector 1.0.0, PostGIS 3.7.1, pg_cron 1.6.8, pgAudit 18.1, TimescaleDB 2.32.0, pg_partman 5.5.1, pg_repack 1.5.3. Adımlar `OPERASYON.md` içinde. Dikkat edilecek üç şey:

1. Paket **önce üç düğüme de** kurulur, sonra `CREATE EXTENSION` yalnızca primary'de çalıştırılır (kendisi replike olur). Kütüphanesi olmayan bir replika terfi ederse o eklentiyi kullanan sorgular hata verir.
2. Bazıları (pg_cron, pgAudit, TimescaleDB) `shared_preload_libraries` ister; bu da PostgreSQL'in yeniden başlatılmasını gerektirir. pgvector ve PostGIS istemez.
3. Eklenti, major yükseltmede yeni sürüm için de hazır olmalıdır; yükseltmeyi en çok bu geciktirir. Superuser yetkisiyle kod çalıştırdığı için yalnızca PGDG'den kurulur.

## Kaynaklar

- Patroni 4.1.6: [replikasyon modları](https://github.com/patroni/patroni/blob/v4.1.6/docs/replication_modes.rst), [güvenlik](https://github.com/patroni/patroni/blob/v4.1.6/docs/security.rst), [YAML ayarları](https://github.com/patroni/patroni/blob/v4.1.6/docs/yaml_configuration.rst), [replika oluşturma](https://github.com/patroni/patroni/blob/v4.1.6/docs/replica_bootstrap.rst), [failsafe](https://github.com/patroni/patroni/blob/v4.1.6/docs/dcs_failsafe_mode.rst), [5.0.0 notları](https://github.com/patroni/patroni/blob/v5.0.0/docs/releases.rst)
- pgBackRest: [kullanım kılavuzu](https://pgbackrest.org/user-guide.html), [ayarlar](https://pgbackrest.org/configuration.html), [sürüm notları](https://pgbackrest.org/release.html)
- etcd 3.6: [TLS](https://etcd.io/docs/v3.6/op-guide/security/), [bakım](https://etcd.io/docs/v3.6/op-guide/maintenance/), [felaket kurtarma](https://etcd.io/docs/v3.6/op-guide/recovery/)
- PostgreSQL 18: [sürekli arşivleme ve PITR](https://www.postgresql.org/docs/18/continuous-archiving.html), [pg_upgrade](https://www.postgresql.org/docs/18/pgupgrade.html), [18.7 notları](https://www.postgresql.org/docs/18/release-18-7.html), [sürüm takvimi](https://www.postgresql.org/support/versioning/)
- HAProxy 3.4: [ayar kılavuzu](https://docs.haproxy.org/3.4/configuration.html)
