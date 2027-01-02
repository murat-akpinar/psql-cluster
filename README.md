<div align="center">

# psql-cluster

A three-node PostgreSQL cluster on Docker Compose with automatic failover, encrypted backups
and node-by-node updates.<br/>When it has to choose, it stops writes rather than lose data.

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
> [v1.0.0](https://github.com/murat-akpinar/psql-cluster/releases/tag/v1.0.0) is out. It has not run under long load, and restore has not been tried with large data: try both in your own environment before you put important data in it.
> What changed: [CHANGELOG.md](CHANGELOG.md).

## How it works

```mermaid
flowchart TD
    C[Client] -->|":5000 primary<br/>:5001 replicas"| H[HAProxy]
    C -->|":6432 pooled"| P[PgBouncer] --> H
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

HAProxy and PgBouncer run on every node, so any node's address works. Both can be [turned off](#services).

| | |
|---|---|
| **No lost commits** | A commit is confirmed only when a second node has it. With no replica left, writes wait. |
| **Failover** | Patroni promotes the synchronous replica; etcd makes sure there is one primary. 26-34 seconds in the lab. |
| **Backups** | Weekly full, daily differential, continuous WAL archive, AES-256, kept for about four weeks. |
| **Restore drill** | Once a month a replica restores the last backup into a volume of its own, starts it and runs `pg_amcheck`. An alert comes when it fails or is overdue. |
| **Backups a node can't delete** | The machine that holds the repository takes read-only snapshots of it (`scripts/snapshot-backup.sh`, Btrfs). A taken-over node can empty the repository, not the snapshots. |
| **Alerts** | A failing archive, an old backup, a filling disk, a missing node, replication lag and more reach your phone through [ntfy](https://ntfy.sh). Set `NTFY_URL` in `.env`: [monitoring and alerts](docs/OPERASYON.md#i̇zleme-ve-uyarı). |
| **Updates** | `scripts/update-node.sh` updates one node and refuses to start if the cluster can't spare it. `--no-build` goes back to the old image. `--handover-only` only hands the primary over to the synchronous standby. |
| **Menu** | `scripts/cluster.sh` opens the operation scripts from one numbered menu, under a line that shows the health, the primary and the running PostgreSQL version of the cluster. Each also runs on its own. Choice `9` hands the primary over, `10` creates the database and roles of an application. Choice `e` lists the extensions (`1`), installs one (`2`) and updates them (`3`). Choice `h`, "Health and backup", checks everything once (`monitor.py check`), shows the containers and their last log lines (`2`), the connections and the replication lag (`3`) and the backups (`4`), takes a backup now (`5`, `cluster.py backup-now`), runs a restore drill (`6`, `drill.py now`) and sends a test alert. |
| **Major upgrade check** | `scripts/update/check-upgrade.sh` lists what would stop or follow a `pg_upgrade` from PostgreSQL 14 over 16 to 18, why, how to fix it, and which step a blocker stops (`stops the step to 16`, `stops only the step to 18`). On a terminal it ends with a line per database, `ready`, `2 blockers` or `not checked` for 16 and for 18: `✗ sales      1 blocker     2 blockers`. One blocker anywhere means no for the whole server, because `pg_upgrade` moves all databases together. `ready` means that no known blocker was found: take a backup and run `pg_upgrade --check` all the same. Check, fix, check again, until its last line says that nothing stops the upgrade. On a terminal it is a list, such as `✗ sales    view: public.monitor       function pg_is_in_backup() does not exist` with the fix below it; `✗` blocks, `!` is work that is left, such as a setting of `postgresql.conf` that does not come over (`work_mem = 64MB`). A pipe or a file gets one line per finding, separated by tabs. It tries each database in both versions, which takes about twice as long as one, and needs the image of 16: `docker pull postgres:16.16-trixie`. Without it only the step to 18 is checked, and the output says so. With an image as argument (`scripts/update/check-upgrade.sh postgres:16.16-trixie`) it checks the step to that version alone; for extensions that the official image does not have, give an image of your own. Read-only. |
| **Major upgrade rehearsal** | `scripts/update/test-upgrade.sh` takes planted data from 14 over 16 to 18 in throwaway containers and compares every table. |
| **Major upgrade to look at** | `scripts/cluster.sh`, choice `11` (`scripts/update/sample-upgrade.sh`), takes five filled sample databases from 14 over 16 to 18, compares them after each version and leaves PostgreSQL 18 running for you to open. Choice `12` removes them. It doesn't touch the cluster. |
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
[installing on three machines](docs/OPERASYON.md#üretim-üç-makine) (Turkish).

## Connect

| Port | Goes to | Use it for |
|---|---|---|
| `5000` | primary | reads and writes |
| `5001` | replicas | reads that may be slightly behind |
| `6432` | primary, through PgBouncer | many clients or many short connections |

Give each application its own database and two roles: `scripts/cluster.sh`, choice `10`, on the primary's node. It
refuses a name that exists already. Without the menu, for an application called `app`:

```bash
docker compose exec -T db psql -U postgres -X -v app=app < scripts/create-app.sql
docker compose exec -e PGOPTIONS='-c log_statement=none -c log_min_duration_statement=-1 -c log_min_duration_sample=-1 -c log_transaction_sample_rate=0 -c log_min_error_statement=panic' \
  db psql -U postgres -c '\password "app"' -c '\password "app_owner"'   # keeps the hashes out of the log
```

The application connects as `app`, which reads and writes rows but cannot drop a table, open a database made this way
for another application, or hold more than 60 connections. Migrations run as `app_owner`. A database made with a plain
`CREATE DATABASE` is open to every role.

```
host=node1,node2,node3 port=5000 dbname=app user=app sslmode=verify-full sslrootcert=ca.crt
```

The same line works with `port=6432`. PgBouncer pools per transaction: migrations, `pg_dump`, `LISTEN/NOTIFY`,
session-level `SET` and advisory locks stay on `5000`.

In a failover, connections break and writes stop for about half a minute: reconnect and retry. A `COMMIT` that got no
reply **may have been written**, so give each write an id that makes the retry harmless:
[`lab/sample_client.py`](lab/sample_client.py). HAProxy cuts a connection that is silent for 24 hours.

## Turn parts on and off

### Services

| Service | Today | Can be turned off |
|---|---|---|
| PostgreSQL + Patroni, etcd, backup | on | no, the cluster depends on them |
| Restore drill (`drill`) | on | no; it waits, except on one replica once a month |
| Monitor | on | no; without `NTFY_URL` it only writes to its log |
| HAProxy | on by default | yes, for sites that already have a load balancer |
| PgBouncer | on by default | yes, for applications that pool their own connections |

One line in `.env`, the same on every node:

```bash
COMPOSE_PROFILES=haproxy,pgbouncer   # both on (default)
COMPOSE_PROFILES=haproxy             # PgBouncer off
COMPOSE_PROFILES=                    # both off
```

Then, on each node:

```bash
docker compose up -d pgbouncer    # after turning it on
docker compose rm -sf pgbouncer   # after turning it off; "up -d" alone leaves it running
```

An `.env` from before this switch has no such line, which means off. Adding PgBouncer to a cluster that is already
set up takes a password and a database role first: [adding PgBouncer](docs/OPERASYON.md#önceden-kurulmuş-kümeye-eklemek).

- **Without HAProxy**, your load balancer must check `https://<node>:8008/primary`, not just an open port, or
  writes reach a replica. With no load balancer, libpq clients list all three nodes on port `5432` with
  `target_session_attrs=read-write`. [Load balancer settings](docs/OPERASYON.md#haproxy-yerine-load-balancer).
- **PgBouncer without HAProxy** needs the load balancer's address in `PGBOUNCER_TARGET`; without one it stops and says so.
  Set it and run `docker compose up -d --no-deps pgbouncer` before you remove HAProxy.
- **Pool size** is `PGBOUNCER_POOL_SIZE` (20) per user and database on each node, so one application uses at most 60 of
  the 200 connections. Three applications nearly fill it; for more, lower the size or raise `max_connections`.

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
Memory settings by RAM and disk are in [settings by hardware](docs/OPERASYON.md#donanıma-göre-ayarlar).

### Extensions

pgvector is included: for it and for what comes with PostgreSQL (pg_trgm, hstore…) only step 3 is needed. PGDG has about 200 more packages for PostgreSQL 18 (PostGIS, pg_cron…).

1. `scripts/cluster.sh`, choice `e`, then `4`, finds the package and prints the new `EXTENSIONS` line for `docker/Dockerfile` and the new image tag for `compose.yaml`. Write both into the files; the menu changes neither.
2. Run `scripts/update-node.sh` on all three nodes, the primary last.
3. On the primary's node: `scripts/cluster.sh`, choice `e`, then `2`. It asks for the database and the extension, and refuses if a node does not have the same version. Some, such as pg_cron, must first be added to `shared_preload_libraries`.

`e` → `1` lists what is installed in each database and what the image has. After an image with a newer version, `e` → `3` updates them. The menu drops none, because that can take columns with it.

To remove one, go backwards: `DROP EXTENSION`, then `shared_preload_libraries`, then the package.

## Documentation

In Turkish: [operations](docs/OPERASYON.md) · [research notes](docs/arastirma.md) · [decisions](docs/PROJECT.md#decisions)

[Changelog](CHANGELOG.md) · [Releases](https://github.com/murat-akpinar/psql-cluster/releases)

## License

[MIT](LICENSE)
