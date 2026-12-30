[![Built with Claude Code](https://img.shields.io/badge/built%20with-Claude%20Code-1e1e2e?style=flat-square&labelColor=1e1e2e&color=fab387)](https://claude.com/claude-code)
[![Status](https://img.shields.io/badge/status-skeleton-1e1e2e?style=flat-square&labelColor=1e1e2e&color=f38ba8)](docs/todo.md)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18.7-1e1e2e?style=flat-square&labelColor=1e1e2e&color=4169E1&logo=postgresql&logoColor=fff)](https://www.postgresql.org)
[![Patroni](https://img.shields.io/badge/Patroni-4.1.6-1e1e2e?style=flat-square&labelColor=1e1e2e&color=a6e3a1)](https://github.com/patroni/patroni)
[![etcd](https://img.shields.io/badge/etcd-3.6.18-1e1e2e?style=flat-square&labelColor=1e1e2e&color=419EDA&logo=etcd&logoColor=fff)](https://etcd.io)
[![HAProxy](https://img.shields.io/badge/HAProxy-3.4%20LTS-1e1e2e?style=flat-square&labelColor=1e1e2e&color=f9e2af)](https://www.haproxy.org)
[![pgBackRest](https://img.shields.io/badge/pgBackRest-2.60.2-1e1e2e?style=flat-square&labelColor=1e1e2e&color=cba6f7)](https://pgbackrest.org)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose-1e1e2e?style=flat-square&labelColor=1e1e2e&color=2496ED&logo=docker&logoColor=fff)](https://docs.docker.com/compose/)

[🇬🇧 English](README.md) | [🇹🇷 Türkçe](README_TR.md)

# psql-cluster

Docker Compose üzerinde üç düğümlü PostgreSQL kümesi: otomatik devralma, şifreli yedek ve düğüm
düğüm güncelleme. Seçmek zorunda kalırsa veri kaybetmek yerine yazmayı durdurur.

> **İskelet.** Dosyalar yazıldı ama küme henüz çalıştırılmadı. İçine veri koymayın.
> İlerleme: [docs/todo.md](docs/todo.md).

## Nasıl çalışır

```
 istemci ──► HAProxy :5000 (primary) / :5001 (replikalar)   her düğümde
               │
     ┌─────────┼─────────┐
   node1     node2     node3      PostgreSQL + Patroni + etcd
  primary ─► senkron ─► replika
     │
     └──► başka bir makinedeki pgBackRest deposu
```

- **Commit kaybolmaz:** commit, ikinci bir düğüm de alınca onaylanır. Hiç replika kalmazsa yazma bekler.
- **Devralma:** Patroni senkron replikayı terfi ettirir; etcd tek primary olmasını sağlar.
- **Yedek:** haftalık tam, günlük fark, sürekli WAL arşivi, AES-256, yaklaşık dört hafta geriye zamanda dönüş.
- **Güncelleme:** `scripts/update-node.sh` tek düğümü günceller; küme o düğümü kaybetmeye hazır değilse başlamaz.
- **Güvenlik:** her yerde TLS, etcd için istemci sertifikası, ağdan superuser girişi yok, root olmayan salt okunur container'lar.

## Tek Linux makinede denemek

Compose 2.24+ içeren Docker ve OpenSSL 3 gerekir.

```bash
scripts/init-secrets.sh lab/common.env
for i in 1 2 3; do
  COMPOSE_ENV_FILES=.env,lab/common.env,lab/node$i.env docker compose up -d --build
done
```

Tek makine yalnızca denemek içindir; yüksek erişilebilirlik üç makine ister.

## Eklentiler

PGDG'de PostgreSQL 18 için yaklaşık 200 paket var (pgvector, PostGIS, pg_cron…). Paketi
`image/Dockerfile` içindeki `EXTENSIONS`'a ekleyin, üç düğümü de güncelleyin, sonra primary'de
`CREATE EXTENSION` çalıştırın.

## Dokümanlar

[Operasyon](docs/OPERASYON.md) · [araştırma notları](docs/arastirma.md) · [kararlar](docs/decisions/)
