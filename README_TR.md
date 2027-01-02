<div align="center">

# psql-cluster

Docker Compose üzerinde üç düğümlü PostgreSQL kümesi: otomatik devralma, şifreli yedek
ve düğüm düğüm güncelleme.<br/>Seçmek zorunda kalırsa veri kaybetmek yerine yazmayı durdurur.

[![License](https://img.shields.io/badge/license-MIT-1e1e2e?style=flat-square&labelColor=1e1e2e&color=94e2d5)](LICENSE)
[![Release](https://img.shields.io/github/v/release/murat-akpinar/psql-cluster?style=flat-square&labelColor=1e1e2e&color=f38ba8)](https://github.com/murat-akpinar/psql-cluster/releases/latest)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18.7-1e1e2e?style=flat-square&labelColor=1e1e2e&color=4169E1&logo=postgresql&logoColor=fff)](https://www.postgresql.org)
[![Patroni](https://img.shields.io/badge/Patroni-4.1.6-1e1e2e?style=flat-square&labelColor=1e1e2e&color=a6e3a1)](https://github.com/patroni/patroni)
[![etcd](https://img.shields.io/badge/etcd-3.6.18-1e1e2e?style=flat-square&labelColor=1e1e2e&color=419EDA&logo=etcd&logoColor=fff)](https://etcd.io)
[![HAProxy](https://img.shields.io/badge/HAProxy-3.4%20LTS-1e1e2e?style=flat-square&labelColor=1e1e2e&color=f9e2af)](https://www.haproxy.org)
[![pgBackRest](https://img.shields.io/badge/pgBackRest-2.60.2-1e1e2e?style=flat-square&labelColor=1e1e2e&color=cba6f7)](https://pgbackrest.org)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose-1e1e2e?style=flat-square&labelColor=1e1e2e&color=2496ED&logo=docker&logoColor=fff)](https://docs.docker.com/compose/)

[🇬🇧 English](README.md) | [🇹🇷 Türkçe](README_TR.md)

</div>

> [!WARNING]
> [v1.0.0](https://github.com/murat-akpinar/psql-cluster/releases/tag/v1.0.0) yayında. Uzun süreli yük altında ve büyük veriyle geri yükleme denenmedi; önemli veri koymadan önce kendi ortamınızda deneyin.
> Değişiklikler: [CHANGELOG.md](CHANGELOG.md).

## Nasıl çalışır

```mermaid
flowchart TD
    C[İstemci] -->|":5000 primary<br/>:5001 replikalar"| H[HAProxy]
    C -->|":6432 havuz"| P[PgBouncer] --> H
    H --> N1
    H -.-> N2
    H -.-> N3
    N1["<b>node1</b> · primary<br/>PostgreSQL + Patroni + etcd"]
    N2["<b>node2</b> · senkron<br/>PostgreSQL + Patroni + etcd"]
    N3["<b>node3</b> · asenkron<br/>PostgreSQL + Patroni + etcd"]
    N1 ==>|senkron| N2
    N1 -->|asenkron| N3
    N1 -->|yedek + WAL| B[("pgBackRest deposu<br/>başka bir makinede")]
```

HAProxy ve PgBouncer her düğümde çalışır; hangi düğümün adresi verilirse verilsin bağlanılır. İkisi de
[kapatılabilir](#servisler).

| | |
|---|---|
| **Commit kaybolmaz** | Commit, ikinci bir düğüm de alınca onaylanır. Hiç replika kalmazsa yazma bekler. |
| **Devralma** | Patroni senkron replikayı terfi ettirir; etcd tek primary olmasını sağlar. Lab'da 26-34 saniye sürdü. |
| **Yedek** | Haftalık tam, günlük fark, sürekli WAL arşivi, AES-256, yaklaşık dört hafta saklanır. |
| **Geri yükleme tatbikatı** | Ayda bir, bir replika son yedeği ayrı bir volume'a geri yükler, açar ve `pg_amcheck` çalıştırır. Başarısız olursa ya da gecikirse uyarı gelir. |
| **Düğümün silemediği yedek** | Deponun durduğu makine salt okunur snapshot alır (`scripts/snapshot-backup.sh`, Btrfs). Ele geçirilen bir düğüm depoyu boşaltabilir, snapshot'ları silemez. |
| **Uyarı** | Takılan arşiv, eski yedek, dolan disk, kayıp düğüm, replikasyon gecikmesi ve başkaları [ntfy](https://ntfy.sh) ile telefonunuza gelir. `.env`'de `NTFY_URL`'i doldurun: [izleme ve uyarı](docs/OPERASYON.md#i̇zleme-ve-uyarı). |
| **Güncelleme** | `scripts/update-node.sh` tek düğümü günceller; küme o düğümü kaybetmeye hazır değilse başlamaz. `--no-build` eski imaja döner. `--handover-only` yalnızca primary'yi senkron replikaya devreder. |
| **Menü** | `scripts/cluster.sh` işletim betiklerini numaralı tek bir menüden açar; üstünde kümenin sağlığı, primary ve çalışan PostgreSQL sürümü yazar. Her biri tek başına da çalışır. `9` primary'yi devreder, `10` bir uygulamanın veritabanını ve rollerini açar. `e` eklentileri listeler (`1`), kurar (`2`) ve günceller (`3`). `h` seçeneği ("Health and backup") her şeyi bir kez denetler (`monitor.py check`), konteynerleri ve son log satırlarını (`2`), bağlantıları ve replikasyon gecikmesini (`3`), yedekleri (`4`) gösterir, hemen yedek alır (`5`, `cluster.py backup-now`), geri yükleme tatbikatı yapar (`6`, `drill.py now`) ve deneme bildirimi yollar. |
| **Major yükseltme ön kontrolü** | `scripts/update/check-upgrade.sh`, PostgreSQL 14'ten 16 üzerinden 18'e `pg_upgrade`'i neyin durduracağını ve hangi işlerin kalacağını, nedeni ve çaresiyle listeler; bir engelin hangi adımı durdurduğunu da yazar (`stops the step to 16`, `stops only the step to 18`). Terminalde sonunda veritabanı başına bir satır yazar, 16 ve 18 için ayrı ayrı `ready`, `2 blockers` ya da `not checked`: `✗ sales      1 blocker     2 blockers`. Tek bir engel bütün sunucu için hayır demektir, çünkü `pg_upgrade` bütün veritabanlarını birlikte taşır. `ready`, bilinen bir engel bulunmadığı anlamına gelir: yine de yedek al ve `pg_upgrade --check` çalıştır. Denetle, düzelt, yeniden denetle; son satır yükseltmeyi durduran bir şey kalmadığını söyleyene kadar. Terminalde bir listedir: `✗ sales    view: public.monitor       function pg_is_in_backup() does not exist`, altında çaresi; `✗` engel, `!` kalan iştir, örneğin `postgresql.conf`'un taşınmayan bir ayarı (`work_mem = 64MB`). Boruya ya da dosyaya bulgu başına sekmeyle ayrılmış bir satır yazar. Her veritabanını iki sürümde de dener; bu, tek sürümün yaklaşık iki katı sürer ve 16'nın imajını ister: `docker pull postgres:16.16-trixie`. İmaj yoksa yalnızca 18'e olan adım denetlenir ve çıktı bunu söyler. Argüman olarak bir imaj verirseniz (`scripts/update/check-upgrade.sh postgres:16.16-trixie`) yalnızca o sürüme olan adımı denetler; resmi imajda olmayan eklentiler için kendi imajınızı verin. Salt okunur. |
| **Major yükseltme provası** | `scripts/update/test-upgrade.sh`, örnek veriyi geçici konteynerlerde 14'ten 16 üzerinden 18'e taşır ve her tabloyu karşılaştırır. |
| **Gözle bakılan major yükseltme** | `scripts/cluster.sh`, seçenek `11` (`scripts/update/sample-upgrade.sh`), beş dolu örnek veritabanını 14'ten 16 üzerinden 18'e taşır, her sürümden sonra karşılaştırır ve PostgreSQL 18'i bakmanız için açık bırakır. `12` hepsini siler. Kümeye dokunmaz. |
| **Güvenlik** | Her yerde TLS, etcd için istemci sertifikası, `postgres` ağdan giremez, root olmayan salt okunur container'lar. |

## Tek Linux makinede denemek

Compose 2.24+ içeren Docker ve OpenSSL 3 gerekir.

```bash
scripts/init-secrets.sh lab/common.env
for i in 1 2 3; do
  COMPOSE_ENV_FILES=.env,lab/common.env,lab/node$i.env docker compose up -d --build
done
docker exec pg1-db-1 patronictl list main   # bir Leader, bir Sync Standby, bir Replica
```

Tek makine yalnızca denemek içindir; yüksek erişilebilirlik üç makine ister. Adımları
[üç makineye kurulum](docs/OPERASYON.md#üretim-üç-makine) bölümünde.

## Bağlanmak

| Port | Nereye gider | Ne için |
|---|---|---|
| `5000` | primary | okuma ve yazma |
| `5001` | replikalar | biraz geriden gelebilen okumalar |
| `6432` | PgBouncer üzerinden primary | çok sayıda istemci ya da kısa bağlantı |

Her uygulamaya kendi veritabanını ve iki rol açın: primary'nin düğümünde `scripts/cluster.sh`, seçenek `10`. Var olan bir adı
reddeder. Menüsüz, adı `app` olan uygulama için:

```bash
docker compose exec -T db psql -U postgres -X -v app=app < scripts/create-app.sql
docker compose exec -e PGOPTIONS='-c log_statement=none -c log_min_duration_statement=-1 -c log_min_duration_sample=-1 -c log_transaction_sample_rate=0 -c log_min_error_statement=panic' \
  db psql -U postgres -c '\password "app"' -c '\password "app_owner"'   # özetler log'a düşmez
```

Uygulama `app` ile bağlanır; satır okur ve yazar, ama tablo silemez, başka bir uygulamanın böyle açılmış
veritabanına giremez ve 60'tan çok bağlantı açamaz. Migration'lar `app_owner` ile çalışır. Düz `CREATE DATABASE` ile açılan
veritabanı ise her role açıktır.

```
host=node1,node2,node3 port=5000 dbname=app user=app sslmode=verify-full sslrootcert=ca.crt
```

Aynı satır `port=6432` ile de çalışır. PgBouncer havuzu transaction düzeyindedir: migration, `pg_dump`,
`LISTEN/NOTIFY`, oturum düzeyinde `SET` ve advisory lock `5000` portunda kalır.

Devralmada bağlantılar kopar ve yazma yarım dakika kadar durur: yeniden bağlanıp tekrar deneyin. Yanıtı gelmeyen `COMMIT`
**yazılmış olabilir**; her yazmaya tekrarı zararsız kılan bir kimlik verin: [`lab/sample_client.py`](lab/sample_client.py).
HAProxy 24 saat sessiz kalan bağlantıyı keser.

## Parçaları açıp kapatmak

### Servisler

| Servis | Bugün | Kapatılabilir mi |
|---|---|---|
| PostgreSQL + Patroni, etcd, yedek | açık | hayır, küme bunlara dayanır |
| Geri yükleme tatbikatı (`drill`) | açık | hayır; ayda bir, tek bir replika dışında bekler |
| İzleme (`monitor`) | açık | hayır; `NTFY_URL` boşsa yalnızca log'una yazar |
| HAProxy | varsayılan açık | evet, load balancer'ı zaten olanlar için |
| PgBouncer | varsayılan açık | evet, bağlantı havuzunu kendisi tutan uygulamalar için |

`.env` dosyasında tek satır, her düğümde aynı:

```bash
COMPOSE_PROFILES=haproxy,pgbouncer   # ikisi de açık (varsayılan)
COMPOSE_PROFILES=haproxy             # PgBouncer kapalı
COMPOSE_PROFILES=                    # ikisi de kapalı
```

Sonra her düğümde:

```bash
docker compose up -d pgbouncer    # açtıktan sonra
docker compose rm -sf pgbouncer   # kapattıktan sonra; tek başına "up -d" onu çalışır bırakır
```

Bu anahtardan önceki bir `.env`'de satır yoktur, bu da kapalı demektir. Kurulu bir kümeye PgBouncer eklemek için önce
bir parola ve bir veritabanı rolü gerekir: [PgBouncer eklemek](docs/OPERASYON.md#önceden-kurulmuş-kümeye-eklemek).

- **HAProxy kapalıyken** load balancer'ınız yalnızca portun açık olduğuna değil, `https://<düğüm>:8008/primary`
  adresine bakmalı; yoksa yazmalar replikaya gider. Load balancer da yoksa libpq istemcileri üç düğümü `5432`
  portuyla ve `target_session_attrs=read-write` ile yazar. [Load balancer ayarları](docs/OPERASYON.md#haproxy-yerine-load-balancer).
- **HAProxy'siz PgBouncer** load balancer'ın adresini `PGBOUNCER_TARGET`'ta ister; yoksa durur ve nedenini yazar.
  HAProxy'yi kaldırmadan önce adresi yazıp `docker compose up -d --no-deps pgbouncer` çalıştırın.
- **Havuz boyutu** `PGBOUNCER_POOL_SIZE`'dır (20): her düğümde kullanıcı ve veritabanı başına. Bir uygulama 200 bağlantının
  en çok 60'ını kullanır. Üç uygulama sınırı neredeyse doldurur; fazlası için boyutu düşürün ya da `max_connections`'ı artırın.

### PostgreSQL ayarları

Bunlar bugün çalışır. Herhangi bir düğümde bir kez çalıştırın; üç düğüm de değişikliği restart olmadan alır:

```bash
docker compose exec db patronictl edit-config main --pg log_min_duration_statement=-1
```

| Ayar | Varsayılan | Kapalı |
|---|---|---|
| `log_min_duration_statement`: yavaş sorguları yazar | `1s` | `-1` |
| `log_autovacuum_min_duration`: uzun autovacuum'u yazar | `1min` | `-1` |
| `idle_in_transaction_session_timeout`: boş bekleyen açık işlemi kapatır | `5min` | `0` |
| `pg_stat_statements.track`: sorgu istatistikleri | `top` | `none` |

`synchronous_mode` ve `synchronous_mode_strict` açık kalsın: commit'lerin kaybolmamasını bunlar sağlar.
RAM ve diske göre bellek ayarları [donanıma göre ayarlar](docs/OPERASYON.md#donanıma-göre-ayarlar) bölümünde.

### Eklentiler

pgvector imajda hazır: onun ve PostgreSQL'le gelenlerin (pg_trgm, hstore…) kurulumu için yalnızca 3. adım yeter. PGDG'de PostgreSQL 18 için yaklaşık 200 paket daha var (PostGIS, pg_cron…).

1. `scripts/cluster.sh`, seçenek `e`, sonra `4` paketi bulur; `docker/Dockerfile` için yeni `EXTENSIONS` satırını ve `compose.yaml` için yeni imaj etiketini yazar. İkisini dosyalara siz işleyin; menü dosya değiştirmez.
2. Üç düğümde de `scripts/update-node.sh` çalıştırın, primary en son.
3. Primary'nin düğümünde: `scripts/cluster.sh`, seçenek `e`, sonra `2`. Veritabanını ve eklentiyi sorar; bir düğümde aynı sürüm yoksa kurmaz. pg_cron gibi bazıları önce `shared_preload_libraries`'e eklenmeli.

`e` → `1`, her veritabanında kurulu olanları ve imajda bulunanları listeler. Daha yeni sürüm getiren bir imajdan sonra `e` → `3` günceller. Menü eklenti kaldırmaz, çünkü kolonları da silebilir.

Kaldırmak için ters sırayla: `DROP EXTENSION`, sonra `shared_preload_libraries`, en son paket.

## Dokümanlar

[Operasyon](docs/OPERASYON.md) · [araştırma notları](docs/arastirma.md) · [kararlar](docs/PROJECT.md#decisions)

[Değişiklikler](CHANGELOG.md) · [Sürümler](https://github.com/murat-akpinar/psql-cluster/releases)

## Lisans

[MIT](LICENSE)
