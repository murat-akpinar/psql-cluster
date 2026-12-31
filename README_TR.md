<div align="center">

# psql-cluster

Docker Compose üzerinde üç düğümlü PostgreSQL kümesi: otomatik devralma, şifreli yedek
ve düğüm düğüm güncelleme.<br/>Seçmek zorunda kalırsa veri kaybetmek yerine yazmayı durdurur.

[![License](https://img.shields.io/badge/license-MIT-1e1e2e?style=flat-square&labelColor=1e1e2e&color=94e2d5)](LICENSE)
[![Status](https://img.shields.io/badge/status-early%20stage-1e1e2e?style=flat-square&labelColor=1e1e2e&color=f38ba8)](docs/todo.md)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18.7-1e1e2e?style=flat-square&labelColor=1e1e2e&color=4169E1&logo=postgresql&logoColor=fff)](https://www.postgresql.org)
[![Patroni](https://img.shields.io/badge/Patroni-4.1.6-1e1e2e?style=flat-square&labelColor=1e1e2e&color=a6e3a1)](https://github.com/patroni/patroni)
[![etcd](https://img.shields.io/badge/etcd-3.6.18-1e1e2e?style=flat-square&labelColor=1e1e2e&color=419EDA&logo=etcd&logoColor=fff)](https://etcd.io)
[![HAProxy](https://img.shields.io/badge/HAProxy-3.4%20LTS-1e1e2e?style=flat-square&labelColor=1e1e2e&color=f9e2af)](https://www.haproxy.org)
[![pgBackRest](https://img.shields.io/badge/pgBackRest-2.60.2-1e1e2e?style=flat-square&labelColor=1e1e2e&color=cba6f7)](https://pgbackrest.org)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose-1e1e2e?style=flat-square&labelColor=1e1e2e&color=2496ED&logo=docker&logoColor=fff)](https://docs.docker.com/compose/)

[🇬🇧 English](README.md) | [🇹🇷 Türkçe](README_TR.md)

</div>

> [!WARNING]
> **Erken aşama: içine veri koymayın.** Tek makinelik lab'da çalışıyor, üç gerçek makinede henüz denenmedi.
> Geri yükleme denenmedi; WAL arşivleme birkaç devralmadan sonra takılabiliyor.
> İlerleme: [docs/todo.md](docs/todo.md).

## Nasıl çalışır

```mermaid
flowchart TD
    C[İstemci] -->|":5000 primary<br/>:5001 replikalar"| H[HAProxy]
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

HAProxy her düğümde çalışır; hangi düğümün adresi verilirse verilsin bağlanılır. Load balancer'ınız varsa
[kapatılabilir](#servisler).

| | |
|---|---|
| **Commit kaybolmaz** | Commit, ikinci bir düğüm de alınca onaylanır. Hiç replika kalmazsa yazma bekler. |
| **Devralma** | Patroni senkron replikayı terfi ettirir; etcd tek primary olmasını sağlar. Lab'da 26-34 saniye sürdü. |
| **Yedek** | Haftalık tam, günlük fark, sürekli WAL arşivi, AES-256, yaklaşık dört hafta saklanır. |
| **Güncelleme** | `scripts/update-node.sh` tek düğümü günceller; küme o düğümü kaybetmeye hazır değilse başlamaz. |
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
[operasyon](docs/OPERASYON.md) dokümanında.

## Bağlanmak

| Port | Nereye gider | Ne için |
|---|---|---|
| `5000` | primary | okuma ve yazma |
| `5001` | replikalar | biraz geriden gelebilen okumalar |
| `6432` | PgBouncer üzerinden primary | çok sayıda kısa bağlantı (planlandı) |

```
host=node1,node2,node3 port=5000 dbname=app user=app sslmode=verify-full sslrootcert=ca.crt
```

## Parçaları açıp kapatmak

### Servisler

| Servis | Bugün | Kapatılabilir mi |
|---|---|---|
| PostgreSQL + Patroni, etcd, yedek | açık | hayır, küme bunlara dayanır |
| HAProxy | varsayılan açık | evet, load balancer'ı zaten olanlar için |
| PgBouncer | henüz yok | **planlandı**: varsayılan açık gelecek |

> [!NOTE]
> PgBouncer **henüz çalışmıyor**; [docs/todo.md](docs/todo.md)'deki sıradaki iş.

`.env` dosyasında tek satır, her düğümde aynı:

```bash
COMPOSE_PROFILES=haproxy   # açık (varsayılan)
COMPOSE_PROFILES=          # kapalı
```

Sonra her düğümde:

```bash
docker compose up -d haproxy    # açtıktan sonra
docker compose rm -sf haproxy   # kapattıktan sonra; tek başına "up -d" onu çalışır bırakır
```

Bu anahtardan önceki bir `.env`'de satır yoktur, bu da kapalı demektir: `COMPOSE_PROFILES=haproxy` ekleyin.

- **HAProxy kapalıyken** load balancer'ınız yalnızca portun açık olduğuna değil, `https://<düğüm>:8008/primary`
  adresine bakmalı; yoksa yazmalar replikaya gider. Load balancer da yoksa libpq istemcileri üç düğümü `5432`
  portuyla ve `target_session_attrs=read-write` ile yazar. Load balancer ayarları: [operasyon](docs/OPERASYON.md).
- **PgBouncer açıkken** (planlandı) havuz transaction düzeyindedir. Migration, `pg_dump`, `LISTEN/NOTIFY`, oturum düzeyinde
  `SET` ve advisory lock `5000` portunda kalır.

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
RAM ve diske göre bellek ayarları [operasyon](docs/OPERASYON.md) dokümanında.

### Eklentiler

PGDG'de PostgreSQL 18 için yaklaşık 200 paket var (pgvector, PostGIS, pg_cron…).

1. Paketi `image/Dockerfile` içindeki `EXTENSIONS`'a ekleyin, `compose.yaml`'da imaj etiketini artırın.
2. Üç düğümde de `scripts/update-node.sh` çalıştırın, primary en son.
3. Primary'de `CREATE EXTENSION` çalıştırın. pg_cron gibi bazıları önce `shared_preload_libraries`'e eklenmeli.

Kaldırmak için ters sırayla: `DROP EXTENSION`, sonra `shared_preload_libraries`, en son paket.

## Dokümanlar

[Operasyon](docs/OPERASYON.md) · [araştırma notları](docs/arastirma.md) · [kararlar](docs/decisions/)

## Lisans

[MIT](LICENSE)
