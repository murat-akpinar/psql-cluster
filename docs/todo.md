# Tasks

Rules:
- Every box is finished in one session and one commit. If it's big, split it.
- Every box has at least one measurable acceptance criterion.
- A box that builds on or is used by other boxes says so: `Uses:` names and signatures it relies on, `Produces:` the ones it creates. Each box starts in a fresh session, so this is how it learns its neighbours' names.
- Every box has `Run: <model>/<effort>` (main session) and `Agents:` (who checks it: `∥` parallel, `→` in order, optional `model/effort` override). `architect` picks them per box; see its rules.
- **The last box of every phase is the security and test closure.** It cannot be skipped; the next phase doesn't start until it passes.
- Acceptance commands are bash; run them with the Bash tool (Git Bash on Windows).

## Phase 1: The cluster comes up

- [x] The image builds and three nodes start in the lab
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: when `scripts/init-secrets.sh lab/common.env` runs twice, the second run changes no secret and no certificate
  - Acceptance: on all three nodes `docker compose exec db cluster.py healthy` → 0
  - Acceptance: `patronictl list main`: 1 Leader, 1 Sync Standby, 1 Replica

- [x] TLS and the access rules really refuse
  - Produces: `scripts/check-access.sh` (runs on the primary's node; returns 1 if any rule is loose)
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: a connection without TLS, a superuser from the network, etcd without a certificate and a Patroni POST without a certificate are refused
  - Acceptance: writes with `sslmode=verify-full` succeed through port 5000 of all three HAProxies

- [x] A failover loses no data
  - Produces: `scripts/check-failover.sh` (lab only; kills the primary, returns 1 if an acknowledged row is missing)
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: the primary is killed with `docker kill` during continuous writes → every acknowledged row is on the new primary
  - Acceptance: writes wait while both replicas are down and continue when one is back
  - Acceptance: the old primary returns as a replica by `pg_rewind`

- [x] Settings to fix before the first data goes in
  - Why: `bootstrap.dcs` and `initdb` are read only at the first setup; changing them later needs a restart or reloading the data
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: `pg_stat_statements` is loaded; `SHOW shared_preload_libraries` lists it on all three nodes and its view can be queried on the primary
  - Acceptance: log lines carry the user, database and application name; slow queries and long autovacuum runs are logged
  - Acceptance: a session left idle in an open transaction is closed at the time limit
  - Acceptance: sorting with `COLLATE "tr-x-icu"` is correct for ç, ğ, ı, ö, ş, ü; `docs/OPERASYON.md` says that the default C.UTF-8 does not do this, and when it is needed
  - Acceptance: a short table of `shared_buffers`, `effective_cache_size`, `max_wal_size`, `random_page_cost` by RAM and disk is in `docs/OPERASYON.md`

- [x] HAProxy can be turned off from `.env`
  - Uses: `docs/decisions/006-haproxy-istege-bagli.md`; `scripts/check-access.sh`, `scripts/update-node.sh`
  - Produces: the `haproxy` compose profile, `COMPOSE_PROFILES` in `.env.example`
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: HAProxy starts with `.env.example`; with the profile removed from the list it does not start, and `cluster.py healthy` still returns 0 on all three nodes
  - Acceptance: with HAProxy off, `host=<three nodes> port=5432 target_session_attrs=read-write sslmode=verify-full` writes to the primary
  - Acceptance: HTTPS `8008/primary` returns 200 only on the primary, `8008/replica` only on the replicas
  - Acceptance: `scripts/check-access.sh` and `scripts/update-node.sh` also work with HAProxy off; the first one says that it skips 5000 and 5001
  - Acceptance: `docs/OPERASYON.md` has the load balancer settings, how to turn HAProxy off in a running installation and the step that adds `COMPOSE_PROFILES` to an old `.env`; the READMEs are up to date

- [x] PgBouncer is added and can be turned off from `.env`
  - Uses: `docs/decisions/005-pgbouncer.md`, `docs/decisions/006-haproxy-istege-bagli.md`; HAProxy port 5000, `COMPOSE_PROFILES`
  - Produces: the `pgbouncer` compose profile, `NODE_IP:6432`
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: with `COMPOSE_PROFILES=haproxy,pgbouncer` the service is healthy on all three nodes; without `pgbouncer` in the list it does not start and `cluster.py healthy` still returns 0
  - Acceptance: with HAProxy off, PgBouncer connects to the target given in `.env`; with no target either, it stops with a clear error
  - Acceptance: 500 clients connect to 6432 and run queries; the three pools together stay below `max_connections`
  - Acceptance: 6432 refuses a connection without TLS, a wrong password and a superuser; writes with `sslmode=verify-full` succeed
  - Acceptance: a newly created role connects without a change to the PgBouncer settings
  - Acceptance: after the primary is shut down, clients on 6432 write to the new primary when they retry
  - Acceptance: `.env.example`, `scripts/init-secrets.sh`, the READMEs and `docs/OPERASYON.md` (which work goes to 5000 and which to 6432) are up to date

- [x] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: tests pass → `python3 -B image/test_cluster.py`
  - Acceptance: smoke run in the lab: set up, shut the primary down, bring it back → `cluster.py healthy` on all three nodes
  - Acceptance: format and lint clean → `shellcheck scripts/*.sh image/entrypoint.sh`
  - Acceptance: image scan clean → `trivy image --ignore-unfixed --severity CRITICAL,HIGH <image>` for both images; exceptions are in `docs/decisions/009-imaj-taramasi.md`
  - Acceptance: no secret leaks → every match is looked at and none is a real value (code such as `password=payload.password` matches too; name the matches in **Verification**, a secret's value is never printed there) (Phase 1 scans the whole history, later phases start at the previous `chore: close phase` commit):
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log -p $r -- . ':!.env.example' | grep -nEi "^\+.*(password|secret|token|api[_-]?key)[a-z_]*[[:space:]]*[:=][[:space:]]*[\"']?[^\$\"'[:space:]<{][^[:space:]]{5,}" | grep -vE 'environ|getenv|process\.env'`
  - Acceptance: `security-reviewer` returns PASS on the files changed in this phase (all of `security.md`, and `web.md` and `scripts.md` if present); findings are fixed or written to a decision record. Files:
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log --name-only --format= $r | sort -u`
  - Acceptance: the re-check of the `close-phase` skill is done: review findings fixed or boxed, recurring kinds proposed as mechanisms
  - Acceptance: `.env.example` (if the project reads env variables) and `docs/MAP.md` up to date; a `MAP.md` directory line that has grown into a file list is cut back to its purpose
  - Acceptance: every `TODO` in code is done or turned into a box → `git grep --untracked -n "TODO" -- . ':!.claude' ':!docs' ':!*.md'`

## Phase 2: Backup and updates

- [x] Backups are taken and continue after a failover
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: `pgbackrest info` shows a full backup and an unbroken WAL range
  - Acceptance: a new replica is built from the backup
  - Acceptance: after a failover the new primary takes the next backup
  - Acceptance: on a new cluster the first backup starts within 2 minutes after PostgreSQL is up (now `backup_loop` fails before the database is up and waits 10 minutes; WAL archiving fails during that time too)

- [x] WAL archiving does not get stuck after a failover
  - Why: seen in the lab on 2026-12-31. After several failovers node1 held `.ready` files for old timelines (`000000040000000000000014`, `000000050000000000000014`); from its next restart as primary, `archive-push` failed on the first one with error 045 (already in the archive with a different checksum) and nothing newer was archived. Until it is fixed there is no point-in-time recovery for new data and `pg_wal` grows
  - Uses: `scripts/check-failover.sh`; the lab is left in this state, `pg_stat_archiver` on node1 shows it
  - Seen later: the lab's archive has no `0000000A000000000000001D`, `1E` and `1F` (written 07:06-07:23 UTC, while node1's archiving was stuck), and no node has them any more; the segments after them are there. So the stuck WAL was lost, not only late: nothing after 07:06 can be restored in the lab until a new backup. `pgbackrest verify` still says `ok`; only listing the segment numbers (`pgbackrest repo-ls --recurse archive/main/18-1`) shows the gap
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: the cause is shown by a command that reproduces it, before anything is fixed; which copy of the segment is the right one is proven, not assumed
  - Acceptance: after three failovers in a row and a restart of the primary, `pg_stat_archiver` shows new segments archived and no new failure
  - Acceptance: a segment of the current timeline that differs from the archive is still an error; no WAL is dropped silently
  - Acceptance: how the three segments were lost is explained, and after the same failovers the archive has no gap in the segment numbers
  - Acceptance: `docs/OPERASYON.md` says how to notice a stuck archive and what to do

- [x] A handover while archiving is behind loses no WAL
  - Why: this is how the lab lost `1D` to `1F`. After a clean switchover the old primary becomes a replica and its checkpoints remove segments still marked `.ready` once they are older than `wal_keep_size` (128MB); Patroni archives them only before a `pg_rewind`. The new primary has the same segments marked `.done`, so nobody sends them. Stale segments no longer block the archiver, but an unreachable `BACKUP_DIR` followed by a switchover still leaves a gap
  - Uses: `backup_loop` and `archive_failed` in `image/cluster.py`
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: on a throwaway cluster the archive is made unwritable, more than 8 segments are written, the primary is switched over and the archive comes back → no gap in the segment numbers
  - Acceptance: a gap that cannot be filled any more is logged and `cluster.py backup-check` returns non-zero until a newer backup exists

- [x] An unmounted backup disk is noticed
  - Why: the directory still exists when NFS is not mounted; `backup_loop` sees an empty repository, runs `stanza-create` and silently starts backing up to the local disk (`image/cluster.py`)
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: when `BACKUP_DIR` of an existing cluster is pointed at an empty directory, no new stanza is created, no backup is taken, the error is logged and `cluster.py backup-check` returns non-zero
  - Acceptance: when the right repository is back, backups and WAL archiving continue without manual work
  - Acceptance: creating the first stanza on a new cluster still works

- [x] A damaged full backup is replaced without losing the good ones
  - Why: `due` in `image/cluster.py` counts a full backup with page checksum errors as taken, so the next one comes a week later and the diffs in between build on it. Retrying daily is not enough: damaged fulls may count toward `PGBACKREST_REPO1_RETENTION_FULL` (4) and expire the clean ones within days
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: on a throwaway cluster with a corrupted page, `pgbackrest info` shows how a full and a diff backup are marked and whether expire counts the damaged full
  - Acceptance: a damaged full is retried within a day, and the last clean full with its WAL is still there after more damaged ones than the retention
  - Acceptance: `cluster.py backup-check` returns non-zero while the newest usable backup is too old, also when a diff builds on a damaged full

- [x] Restore is tested and written down
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: a dropped table comes back by restoring to the moment before it was dropped
  - Acceptance: after a restore to an earlier moment, `cluster.py backup-check` returns non-zero until there is a backup of the new timeline, and that backup is taken right away: `due` and `wal_gap` in `image/cluster.py` go by the backup's age and segment number and do not see that the newest backup is on the abandoned timeline
  - Acceptance: with all three nodes gone, the cluster is rebuilt from only the repository and `.env`
  - Acceptance: the exact steps are in `docs/OPERASYON.md`

- [x] A permanently dead machine is replaced
  - Why: `ETCD_CLUSTER_STATE` is in the compose file but not in `.env.example` or the docs; a node that returns with an empty disk cannot join etcd by itself
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Note: one node's volumes will be deleted in the lab; `docker compose down -v` needs approval first
  - Acceptance: during continuous writes one node's data is deleted and its etcd member is removed and added again → `cluster.py healthy` on all three nodes, no acknowledged row is lost
  - Acceptance: if two nodes are gone for good, the cluster is rebuilt from the one that is left; which rows are at risk is written down
  - Acceptance: the exact steps for both cases are in `docs/OPERASYON.md`

- [x] Node-by-node update
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: during continuous writes all three nodes are updated with `update-node.sh`, no acknowledged row is lost
  - Acceptance: with one replica down the script stops without touching anything
  - Acceptance: with an etcd member removed and not added again (`member list` shows two) the script stops too: `etcdctl endpoint health --cluster` asks only the listed members and returns 0 today, and restarting one of the two stops etcd
  - Acceptance: going back to the old tag works, also when PGDG no longer has the old package versions: `update-node.sh` always rebuilds, so the good image on disk is not used today

- [x] Adding an extension
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: pgvector is installed; after a failover a query works on the new primary
  - Acceptance: `EXTENSIONS` takes pinned versions and `docs/OPERASYON.md` shows them so; two nodes built on different days cannot get different versions under one image tag

- [x] Find what would break a PG14 to PG18 upgrade
  - Why: objects that stop `pg_upgrade` must be known before the downtime starts, not during it
  - Uses: `docs/decisions/007-major-yukseltme.md`
  - Produces: `scripts/update/check-upgrade.sh` (read-only; connects with the libpq `PG*` variables; returns 1 if something blocks the upgrade)
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Note: take the list of checks from the PostgreSQL 15-18 release notes ("Migration to Version") and from `src/bin/pg_upgrade/check.c` of 18, not from memory. `WITH OIDS`, postfix operators and the old polymorphic array functions matter only for a source older than 14. Not known yet: whether an unlogged partitioned table (refused by 18) stops the restore; try it and class it by the result
  - Acceptance: it scans every database that accepts connections and prints each finding with database, schema and object name, as BLOCKS (stops `pg_upgrade`) or ACTION (work before or after it)
  - Acceptance: on a throwaway PG14 it finds each planted BLOCKS case: a table column of a `reg*` type that `pg_upgrade` refuses (`regclass`, `regrole` and `regtype` are fine), an `aclitem` column, a prepared transaction, a not-null constraint missing on a child table, an extension that is not available for 18
  - Acceptance: it finds each planted ACTION case: data checksums off (18 turns them on by default and `pg_upgrade` needs both to match), an `md5` password, a logical replication slot (not carried over from before 17), an index or materialized view whose function relies on `search_path` (17)
  - Acceptance: a clean PG14 gives no finding and returns 0; a database it cannot read is an error, not a clean result
  - Acceptance: it writes nothing: every session is read-only

- [x] Rehearse the PG14 → 16 → 18 upgrade
  - Uses: `scripts/update/check-upgrade.sh`
  - Produces: `scripts/update/test-upgrade.sh` (throwaway containers and volumes only; never touches pg1 to pg3)
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: it starts a PG14 with several databases and the planted problem objects; `check-upgrade.sh` reports them, and `pg_upgrade --check` refuses the same BLOCKS cases
  - Acceptance: after the problems are fixed, the upgrade goes 14 → 16 → 18 with `pg_upgrade`; row counts and content checksums of every table are equal before and after each step
  - Acceptance: after each step `pg_amcheck` is clean, sequences continue from the right value and the extensions work
  - Acceptance: a text index built under another glibc than the target image's (`pg_collation_actual_version`) is reported as ACTION with `REINDEX`: `pg_upgrade` copies such an index as it is and its order may be wrong. `check-upgrade.sh` does not look at this yet
  - Acceptance: a failed step leaves the old data directory usable: the old version starts again from it
  - Acceptance: it removes only the containers and volumes it created, also after Ctrl-C
  - Acceptance: `docs/OPERASYON.md` has the steps, the measured time and the work after the upgrade (`vacuumdb --analyze`, `REINDEX` where the check says so); the lint command in `CLAUDE.md` and the closure boxes covers `scripts/update/*.sh`

- [x] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: tests pass → `python3 -B image/test_cluster.py`
  - Acceptance: the upgrade check passes against real servers → `python3 -B scripts/update/test_check_upgrade.py`
  - Acceptance: smoke run in the lab: set up, shut the primary down, bring it back → `cluster.py healthy` on all three nodes
  - Acceptance: format and lint clean → `shellcheck scripts/*.sh scripts/update/*.sh image/entrypoint.sh`
  - Acceptance: image scan clean → `trivy image --ignore-unfixed --severity CRITICAL,HIGH <image>` for both images; exceptions are in `docs/decisions/009-imaj-taramasi.md`
  - Acceptance: no secret leaks → every match is looked at and none is a real value (code such as `password=payload.password` matches too; name the matches in **Verification**, a secret's value is never printed there) (Phase 1 scans the whole history, later phases start at the previous `chore: close phase` commit):
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log -p $r -- . ':!.env.example' | grep -nEi "^\+.*(password|secret|token|api[_-]?key)[a-z_]*[[:space:]]*[:=][[:space:]]*[\"']?[^\$\"'[:space:]<{][^[:space:]]{5,}" | grep -vE 'environ|getenv|process\.env'`
  - Acceptance: `security-reviewer` returns PASS on the files changed in this phase (all of `security.md`, and `web.md` and `scripts.md` if present); findings are fixed or written to a decision record. Files:
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log --name-only --format= $r | sort -u`
  - Acceptance: the re-check of the `close-phase` skill is done: review findings fixed or boxed, recurring kinds proposed as mechanisms
  - Acceptance: `.env.example` (if the project reads env variables) and `docs/MAP.md` up to date; a `MAP.md` directory line that has grown into a file list is cut back to its purpose
  - Acceptance: every `TODO` in code is done or turned into a box → `git grep --untracked -n "TODO" -- . ':!.claude' ':!docs' ':!*.md'`

## Phase 3: Production readiness

- [x] Monitoring and alerting decision
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: failed WAL archiving, an old backup, a filling disk and a missing node raise an alert
  - Acceptance: growing replication lag, a long-running transaction, getting close to the `max_connections` limit, transaction ID age (wraparound) and a checksum failure raise an alert
  - Acceptance: an alert comes at least 30 days before the certificates expire (all three nodes' expire on the same day)

- [x] How the application connects
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: the owner of the tables and the application's role are separate; the application role cannot drop a table, connect to another database or go over its connection limit
  - Acceptance: a silent query longer than 30 minutes and an idle pool connection are tried through HAProxy; `timeout client/server` is set to match, or the limit is documented
  - Acceptance: a sample client reconnects during a failover; `docs/OPERASYON.md` says that a transaction whose `COMMIT` got no reply may have been written, and how to handle it

- [x] The restore drill is regular and automatic
  - Uses: the steps written in the restore box
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: one command restores the last backup into a separate temporary directory, starts PostgreSQL, runs `pg_amcheck` and returns the result; it writes nothing to the running cluster or the archive
  - Acceptance: when a file in the repository is corrupted, `pgbackrest verify` or the drill catches it
  - Acceptance: it runs monthly; an alert comes when the last successful drill is older than 40 days

- [x] Decision on a second backup that cannot be deleted
  - Why: 004 says that whoever takes over a node can delete the backup too
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: the choice between S3 object lock, a separate pgBackRest server and snapshots on the storage side is in a decision record
  - Acceptance: the second copy cannot be deleted with the permissions the nodes have; the cluster is rebuilt from it alone

- [x] Installation on three real machines (VMs)
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: a primary whose network cable is pulled stops writing and a new one is promoted
  - Acceptance: the certificate renewal steps are tested and written down; the watchdog decision is made
  - Acceptance: the certificate alert of `image/monitor.py` stays until the services present the new certificate (5432, 8008), not only until the file is new
  - Acceptance: the repository is a Btrfs subvolume shared over NFS (`docs/OPERASYON.md`, Silinemeyen ikinci yedek); `/srv/pgbackup` is a filesystem of its own; root on a node cannot delete or change a snapshot, the timer takes one, and a missed heartbeat raises the alarm

- [x] Stability under load
  - Uses: the VMs in `~/POC/psql-cluster` (`tofu apply` starts them; the project is in `/opt/psql-cluster` on each node; shut the nodes down before `psql-backup`, a node waits for its NFS mount)
  - Why: etcd and PostgreSQL share a disk; a slowing disk can start a needless failover
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: on the VMs, one hour of `pgbench` with data larger than RAM and a full backup at the same time → the leader does not change and WAL archiving does not fall behind
  - Acceptance: TPS and p95 latency are written down together with the cost of synchronous replication; whether etcd needs its own disk is decided

- [x] The certificate check of `monitor` leaves no errors in the log of `db`
  - Why: it closes the TLS connection without a request, so once a minute Patroni logs a traceback (`no attribute 'requestline'`) and PostgreSQL an `SSL error: unexpected eof` on every node; real errors get lost in it (seen in the load test, 2027-01-01)
  - Uses: `image/monitor.py` (`served_certificates`)
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: in the lab, five minutes of the `db` log have neither line; the alert for a service that still presents the old certificate works as before

- [x] The CA can be replaced
  - Why: `docs/OPERASYON.md` renews only the node certificates; a stolen `ca.key` opens etcd, and a new CA today means every node and client at once
  - Uses: `Sertifikaları yenilemek` in `docs/OPERASYON.md`; the VMs in `~/POC/psql-cluster`
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: on the VMs, nodes and a client move to a new CA one by one while a client writes; no acknowledged row is lost, and at the end a certificate of the old CA is refused by etcd and Patroni
  - Acceptance: `scripts/init-secrets.sh` still refuses to replace a CA by accident; the steps are in `docs/OPERASYON.md`

- [x] The passwords in `.env` can be changed
  - Why: whoever steals `ca.key` often has the `.env` stored beside it; `REPLICATION_PASSWORD` alone copies the whole database through port 5000, and only the change of `PGBOUNCER_PASSWORD` is written down
  - Uses: `CA'yı değiştirmek` and `PgBouncer` in `docs/OPERASYON.md`; the VMs in `~/POC/psql-cluster`
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: on the VMs, `POSTGRES_PASSWORD`, `REPLICATION_PASSWORD`, `REWIND_PASSWORD` and `PATRONI_API_PASSWORD` are changed while a client writes; no acknowledged row is lost and the old passwords are refused
  - Acceptance: what a stolen `BACKUP_CIPHER_PASS` means for the backups that exist, and how to move to a new one, is written down
  - Acceptance: the steps are in `docs/OPERASYON.md`

- [x] A node update notices a monitor that does not run
  - Why: a wrong `NTFY_URL` makes `monitor` restart for ever, and `scripts/update-node.sh` still says "Done. Next node."
  - Run: sonnet/medium
  - Agents: test-runner
  - Acceptance: with a refused setting the script stops and names `monitor`; an ntfy server that cannot be reached does not stop the update

- [x] Lint catches a `docker exec` that reads the caller's input
  - Why: `docker exec -T` and `-i` read standard input to the end; this bug was found and fixed in more than one script in Phase 2
  - Run: sonnet/medium
  - Agents: test-runner
  - Acceptance: a `docker exec` or `docker compose exec` with `-T` or `-i` and no stated input (`<`, `<<`, a pipe, or an `exec < /dev/null` before it) in `scripts/` fails the lint command, with its file and line
  - Acceptance: today's scripts pass; a planted bad call in a test fails

- [x] The health check of HAProxy leaves no errors in the log of `db`
  - Why: `nc -z` on port 5000 is passed on to the primary and closed at once, so PostgreSQL logs `could not receive data from client: Connection reset by peer` there: 60 lines in five minutes in the lab, 22 for 30 tries by hand (2027-01-01)
  - Uses: `compose.yaml` (`healthcheck` of `haproxy`), `haproxy/haproxy.cfg`
  - Run: sonnet/medium
  - Agents: test-runner
  - Acceptance: in the lab, five minutes of the primary's `db` log have no such line; a HAProxy that does not listen is still unhealthy

- [x] The tests leave no core dumps behind
  - Why: the drill tests stop a stand-in for `postgres` with SIGQUIT, and each run leaves about 15 `core.*` files in the current directory (541 in the repository root on 2027-01-01); run from `image/`, they make `check_passwords_not_logged` fail with a `UnicodeDecodeError` until they are deleted
  - Uses: `image/test_cluster.py` (`check_drill` and `Drill`)
  - Run: sonnet/medium
  - Agents: test-runner
  - Acceptance: a test run leaves no new `core.*` file, from the repository root and from `image/`; the test still sends SIGQUIT

- [x] The upgrade tests do not depend on how busy the machine is
  - Run: sonnet/medium
  - Agents: test-runner
  - Acceptance: `check_interrupted` in `test_check_upgrade.py` tells a check that waits for the lock (10 s) from a slow `docker rm` (up to 7.5 s measured at load 33; the limit is 8 s for both together, and it went red once at 8.7 s). Changing its limit needs the user's approval
  - Acceptance: the other checks of `test_check_upgrade.py` also tell a busy machine from a real failure: at load 26-33 on 12 cores (2027-01-01) `check_planted`, `check_wrong_target`, `check_code_against_others`, `check_loud_icu` and `check_many_lines` went over their 60 s in turn, and `check_rehearsal` over 300 s

- [x] The upgrade tests see a Ctrl-C that lands while the reader container is created
  - Run: sonnet/low
  - Agents: test-runner
  - Acceptance: with `setsid -w` taken out of `start_reader` in a copy of `check-upgrade.sh`, `check_interrupted` goes red every time. Today its first signal comes after the container exists, so it stays green; 0.1 s after the temporary directory appears it was red in 1 of 3 runs (2027-01-01)

- [x] check-upgrade.sh does not lose a blocker whose error message starts with a line break
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer
  - Acceptance: a partition key whose function runs `RAISE EXCEPTION '%', E'\nx'` on 18 is a BLOCKS finding and the exit code is 1. Today the answer is `0 BLOCKS, 0 ACTION` and 0 (tried 2027-01-01; with `'x'` it is found): `try_schema` takes an empty `reason` for "no error seen" but counts it, so the load also looks understood to the end

- [x] check-upgrade.sh does not lose a blocker whose error message imitates what the script passes over
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer
  - Acceptance: a partition key whose function raises on 18 is a BLOCKS finding and the exit code is 1 for both messages: `could not access file "x"`, and `x does not exist` followed by a line `Command was: ALTER TABLE x OWNER TO y`. Today each answers `0 BLOCKS, 0 ACTION` and 0 (tried 2027-01-01): `failed_statement` drops the first as a missing library and takes the second for a statement that only follows from an earlier one. A line of a message that starts with `ALTER`, `CREATE` and the like is taken for the statement, with or without `Command was:` (code review, 2027-01-01). The loop that reads the messages is split out of `try_schema`, which is over the complexity limit (security review)

- [x] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: tests pass → `python3 -B image/test_cluster.py`
  - Acceptance: smoke run in the lab: set up, shut the primary down, bring it back → `cluster.py healthy` on all three nodes
  - Acceptance: format and lint clean → `shellcheck scripts/*.sh scripts/update/*.sh image/entrypoint.sh && scripts/lint-exec-input.py scripts/*.sh scripts/update/*.sh image/entrypoint.sh`
  - Acceptance: image scan clean → `trivy image --ignore-unfixed --severity CRITICAL,HIGH <image>` for both images; exceptions are in `docs/decisions/009-imaj-taramasi.md`
  - Acceptance: no secret leaks → every match is looked at and none is a real value (code such as `password=payload.password` matches too; name the matches in **Verification**, a secret's value is never printed there) (Phase 1 scans the whole history, later phases start at the previous `chore: close phase` commit):
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log -p $r -- . ':!.env.example' | grep -nEi "^\+.*(password|secret|token|api[_-]?key)[a-z_]*[[:space:]]*[:=][[:space:]]*[\"']?[^\$\"'[:space:]<{][^[:space:]]{5,}" | grep -vE 'environ|getenv|process\.env'`
  - Acceptance: `security-reviewer` returns PASS on the files changed in this phase (all of `security.md`, and `web.md` and `scripts.md` if present); findings are fixed or written to a decision record. Files:
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log --name-only --format= $r | sort -u`
  - Acceptance: the re-check of the `close-phase` skill is done: review findings fixed or boxed, recurring kinds proposed as mechanisms
  - Acceptance: `.env.example` (if the project reads env variables) and `docs/MAP.md` up to date; a `MAP.md` directory line that has grown into a file list is cut back to its purpose
  - Acceptance: every `TODO` in code is done or turned into a box → `git grep --untracked -n "TODO" -- . ':!.claude' ':!docs' ':!*.md'`

## Phase 4: Follow-ups

- [x] Important blocks carry their feature markers
  - Why: `CLAUDE.md` asks for markers on blocks for authorization and data deletion; there is none in the project and the feature index of `docs/MAP.md` is empty (phase 3 code review)
  - Uses: `image/drill.py` (`clean_up`), `scripts/create-app.sql`, `docs/MAP.md`
  - Run: sonnet/low
  - Agents: test-runner
  - Acceptance: the marked blocks of the three phases that delete data or grant access are in the feature index of `docs/MAP.md`, and the grep of `CLAUDE.md` step 4 finds the same names; `compose.yaml` has a new image tag if a file of the image changed

- [x] The test functions keep the length limit
  - Why: `.claude/rules/security.md` allows 50 lines; `check_init_secrets`, `check_snapshot_backup` and `check_exec_lint` of `image/test_cluster.py` are longer (phase 3 security review)
  - Run: sonnet/low
  - Agents: test-runner
  - Acceptance: no function in `image/` or `scripts/` is longer than 50 lines (exceptions: decision 018); every assertion of the three functions is still there

- [x] One list of hostile texts for the upgrade check
  - Why: three fixes of phase 3 (`9c5e8cc`, `9d38acf`, `a342ea5`) are of one kind: a name or a message of the old server was tried in one place only, with one example
  - Uses: `scripts/update/test_check_upgrade.py`
  - Run: opus/medium
  - Agents: test-runner
  - Acceptance: every text of one list is tried as the name of a database, role, table, view, subscription and prepared transaction, and as an error message; the report shows each finding on one line of its own, loses none and lets no control character through
  - Acceptance: the check goes red when the cleaning of a name or the distrust of an error message is taken out of `check-upgrade.sh`

- [x] One menu with a logo opens the operation scripts
  - Why: the user does not want to remember the commands; the scripts themselves stay as they are
  - Uses: `scripts/*.sh`, `scripts/update/*.sh`, `README.md`, `README_TR.md`
  - Run: opus/medium
  - Agents: test-runner → security-reviewer
  - Acceptance: `scripts/cluster.sh` shows the logo and numbered choices, each with the machine it belongs on; the lab-only choices have a section of their own
  - Acceptance: a choice runs the existing script unchanged; where a script writes without asking, the menu asks first; an unknown choice runs nothing; a failed script shows its exit code and the menu goes on
  - Acceptance: `q` and the end of the input leave the menu; no colour codes reach a file or a pipe

- [x] The folder `image/` is called `docker/`
  - Why: the user read `image` as pictures
  - Uses: `image/`, `compose.yaml`, `scripts/`, `README.md`, `README_TR.md`, `docs/MAP.md`, `docs/OPERASYON.md`, `CLAUDE.md`, `.claude/`
  - Run: sonnet/medium
  - Agents: test-runner
  - Acceptance: moved with `git mv`; `docker compose build` works and the lab's three nodes stay healthy
  - Acceptance: no live file names the old path; decision records and finished boxes keep it, they are history
  - Acceptance: the Test and lint commands of `CLAUDE.md`, the hooks and the phase closure box use the new path

- [x] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: the gates of the phase 3 closure box, with the previous `chore: close phase` commit as the start; `image/` is `docker/` in its commands

## Phase 5: A better menu

- [x] The menu shows the state of the cluster and keeps each result on the screen
  - Why: the user wants to see at a glance whether the cluster is healthy and which node is the primary, and to read a result before the menu returns
  - Uses: `scripts/cluster.sh`, `cluster.py healthy`, `patronictl list main -f tsv`, `menu()` and `check_menu()` of `docker/test_cluster.py`, `README.md`, `README_TR.md`
  - Produces: in `scripts/cluster.sh`: `frame`, `plain NAME`, `heading TITLE [NOTE]`, `choice KEY LABEL NOTE [COLOR]`, `run COMMAND...`, `confirm QUESTION`, `pause`, `terminal` (yes/no); in `docker/test_cluster.py`: `menu(typed, ...)`, where a list of `(text to wait for, answer)` runs it on a terminal, and `in_terminal(command, typed, env)`
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: `check_menu_frame` and `check_menu_terminal` fail on the old menu because the frame and the pause are missing
  - Acceptance: the frame has a green dot only when `cluster.py healthy` exits 0; otherwise red with `not healthy`, or `not reachable` when the `db` container gives no answer. Every choice still works then
  - Acceptance: the menu appears within 10 seconds when the query hangs, and no process of the query is left in the container: the limit is inside the container too
  - Acceptance: a node name with an escape sequence is shown as `unknown`; every line of the frame has the same width and fits 80 columns
  - Acceptance: choices 1 to 8 keep number, action and questions: what `check_menu` expects is unchanged, the query of the frame is only kept out of its `calls`. Choice 8 is red with a warning
  - Acceptance: on a terminal `✓ Done.` (green), `✗ Failed: exit code N.` (red), `Nothing was done.` and an unknown choice stay until Enter; then the screen is cleared
  - Acceptance: without a terminal there is no colour, no clearing and no wait; a redirected stdout or stderr gets no colour code, and `NO_COLOR` is honoured. `q` and the end of the input leave with 0, the latter also at the Enter question
  - Acceptance: Enter pressed while a script runs does not clear its result; Ctrl-C leaves while choice 1 waits for a slow cluster
  - Acceptance: a terminal under 40 lines hides the logo, so that the frame and the choices fit 24 lines
  - Acceptance: the menu row of `README.md` and `README_TR.md` names the status line
