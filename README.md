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

A three-node PostgreSQL cluster on Docker Compose with automatic failover, encrypted backups
and node-by-node updates. When it has to choose, it stops writes rather than lose data.

> **Skeleton.** The files are written but the cluster has not been run yet. Don't put data in it.
> Progress: [docs/todo.md](docs/todo.md).

## How it works

```
 client ──► HAProxy :5000 (primary) / :5001 (replicas)      on every node
               │
     ┌─────────┼─────────┐
   node1     node2     node3      PostgreSQL + Patroni + etcd
  primary ──► sync ───► replica
     │
     └──► pgBackRest repository on another machine
```

- **No lost commits:** a commit is confirmed only when a second node has it. With no replica left, writes wait.
- **Failover:** Patroni promotes the synchronous replica; etcd makes sure there is one primary.
- **Backups:** weekly full, daily differential, continuous WAL archive, AES-256, about four weeks of point-in-time recovery.
- **Updates:** `scripts/update-node.sh` updates one node and refuses to start if the cluster can't spare it.
- **Security:** TLS everywhere, client certificates for etcd, no superuser over the network, non-root read-only containers.

## Try it on one Linux machine

Needs Docker with Compose 2.24+ and OpenSSL 3.

```bash
scripts/init-secrets.sh lab/common.env
for i in 1 2 3; do
  COMPOSE_ENV_FILES=.env,lab/common.env,lab/node$i.env docker compose up -d --build
done
```

One machine is for trying it out; high availability needs three.

## Extensions

PGDG has about 200 packages for PostgreSQL 18 (pgvector, PostGIS, pg_cron…). Add the package to
`EXTENSIONS` in `image/Dockerfile`, update all three nodes, then run `CREATE EXTENSION` on the primary.

## Documentation

In Turkish: [operations](docs/OPERASYON.md) · [research notes](docs/arastirma.md) · [decisions](docs/decisions/)
