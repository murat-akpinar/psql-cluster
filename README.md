<div align="center">

# psql-cluster

A three-node PostgreSQL cluster on Docker Compose with automatic failover, encrypted backups
and node-by-node updates.<br/>When it has to choose, it stops writes rather than lose data.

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
> **Early stage: don't put data in it.** It runs in the single-machine lab, not on three real machines yet.
> Restore is not tested, and WAL archiving can get stuck after several failovers.
> Progress: [docs/todo.md](docs/todo.md).

## How it works

```mermaid
flowchart TD
    C[Client] -->|":5000 primary<br/>:5001 replicas"| H[HAProxy]
    H --> N1
    H -.-> N2
    H -.-> N3
    N1["<b>node1</b> · primary<br/>PostgreSQL + Patroni + etcd"]
    N2["<b>node2</b> · sync<br/>PostgreSQL + Patroni + etcd"]
    N3["<b>node3</b> · async<br/>PostgreSQL + Patroni + etcd"]
    N1 ==>|sync| N2
    N1 -->|async| N3
    N1 -->|backup + WAL| B[("pgBackRest repository<br/>on another machine")]
```

HAProxy runs on every node, so any node's address works. It can be [turned off](#services) if you have a load balancer.

| | |
|---|---|
| **No lost commits** | A commit is confirmed only when a second node has it. With no replica left, writes wait. |
| **Failover** | Patroni promotes the synchronous replica; etcd makes sure there is one primary. 26-34 seconds in the lab. |
| **Backups** | Weekly full, daily differential, continuous WAL archive, AES-256, kept for about four weeks. |
| **Updates** | `scripts/update-node.sh` updates one node and refuses to start if the cluster can't spare it. |
| **Security** | TLS everywhere, client certificates for etcd, no network login for `postgres`, non-root read-only containers. |

## Try it on one Linux machine

Needs Docker with Compose 2.24+ and OpenSSL 3.

```bash
scripts/init-secrets.sh lab/common.env
for i in 1 2 3; do
  COMPOSE_ENV_FILES=.env,lab/common.env,lab/node$i.env docker compose up -d --build
done
docker exec pg1-db-1 patronictl list main   # one Leader, one Sync Standby, one Replica
```

One machine is for trying it out; high availability needs three. For those steps see
[operations](docs/OPERASYON.md) (Turkish).

## Connect

| Port | Goes to | Use it for |
|---|---|---|
| `5000` | primary | reads and writes |
| `5001` | replicas | reads that may be slightly behind |
| `6432` | primary, through PgBouncer | many short connections (planned) |

```
host=node1,node2,node3 port=5000 dbname=app user=app sslmode=verify-full sslrootcert=ca.crt
```

## Turn parts on and off

### Services

| Service | Today | Can be turned off |
|---|---|---|
| PostgreSQL + Patroni, etcd, backup | on | no, the cluster depends on them |
| HAProxy | on by default | yes, for sites that already have a load balancer |
| PgBouncer | not included yet | **planned**: on by default |

> [!NOTE]
> PgBouncer **does not work yet**; it is the next task in [docs/todo.md](docs/todo.md).

One line in `.env`, the same on every node:

```bash
COMPOSE_PROFILES=haproxy   # on (default)
COMPOSE_PROFILES=          # off
```

Then, on each node:

```bash
docker compose up -d haproxy    # after turning it on
docker compose rm -sf haproxy   # after turning it off; "up -d" alone leaves it running
```

An `.env` from before this switch has no such line, which means off: add `COMPOSE_PROFILES=haproxy` to it.

- **Without HAProxy**, your load balancer must check `https://<node>:8008/primary`, not just an open port, or
  writes reach a replica. With no load balancer, libpq clients list all three nodes on port `5432` with
  `target_session_attrs=read-write`. Load balancer settings: [operations](docs/OPERASYON.md).
- **With PgBouncer** (planned), pooling is per transaction. Migrations, `pg_dump`, `LISTEN/NOTIFY`, session-level `SET`
  and advisory locks stay on port `5000`.

### PostgreSQL settings

These work today. Run once, on any node; all three nodes get the change without a restart:

```bash
docker compose exec db patronictl edit-config main --pg log_min_duration_statement=-1
```

| Setting | Default | Off |
|---|---|---|
| `log_min_duration_statement`: log slow queries | `1s` | `-1` |
| `log_autovacuum_min_duration`: log long autovacuum runs | `1min` | `-1` |
| `idle_in_transaction_session_timeout`: close idle open transactions | `5min` | `0` |
| `pg_stat_statements.track`: query statistics | `top` | `none` |

Leave `synchronous_mode` and `synchronous_mode_strict` on: they are what keeps commits from being lost.
Memory settings by RAM and disk are in [operations](docs/OPERASYON.md).

### Extensions

PGDG has about 200 packages for PostgreSQL 18 (pgvector, PostGIS, pg_cron…).

1. Add the package to `EXTENSIONS` in `image/Dockerfile` and raise the image tag in `compose.yaml`.
2. Run `scripts/update-node.sh` on all three nodes, the primary last.
3. Run `CREATE EXTENSION` on the primary. Some, such as pg_cron, must first be added to `shared_preload_libraries`.

To remove one, go backwards: `DROP EXTENSION`, then `shared_preload_libraries`, then the package.

## Documentation

In Turkish: [operations](docs/OPERASYON.md) · [research notes](docs/arastirma.md) · [decisions](docs/decisions/)

## License

[MIT](LICENSE)
