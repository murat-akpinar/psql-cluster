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

- [x] An answer typed before the question is not taken
  - Why: a `y` typed while `scripts/update-node.sh` builds answers the later question unseen, also when the node is the primary
  - Uses: `confirm` of `scripts/update-node.sh` (reads fd 3), `confirm` of `scripts/check-failover.sh`, `confirm` and `pause` of `scripts/cluster.sh` (`pause` already drops what was typed); `in_terminal(command, typed, env)`, `update_node()`, `FAKE_DOCKER`
  - Produces: `drop_typed [fd]` in `scripts/drop-typed.sh`, sourced by the three scripts and called by `pause` and `confirm`; `update_node(..., answer=[(text, answer), ...])` runs on a terminal, like `menu()`
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first, on a pseudo terminal, as replica and as leader: `y` and Enter during `2/5 build`, then `n` at `Continue?` → no `switchover` and no `up -d` in the calls. Today both roles are touched. The fake build must last long enough for the `y` to arrive first; `sleep` in that test's `PATH` does nothing
  - Acceptance: a `y` without Enter is dropped too; a `y` typed after the question appears still works
  - Acceptance: only a terminal is emptied: an answer from a pipe and a list of nodes in a file arrive as before, `--yes` reads nothing. The existing tests of `update-node.sh` and the menu pass unchanged
  - Acceptance: `scripts/check-failover.sh` has the same gap (its checks run before the question that kills the primary) and gets the same line and a test

- [x] Choice `h` opens "Health and backup" with a full check and a test alert
  - Why: the checks exist, but most are only visible as an alert, and `run` tells only what has lasted for minutes
  - Uses: `frame`, `heading`, `choice`, `run`, `pause`, `printable`, `menu()`; `monitor.py`: `CHECKS`, `look(running)`, `by_one_node(check, ours_in)`, `drill_node(cluster)`, `NOT_ASKED`, `UNKNOWN`, `DRILL_FILE`, `monitor.py test`; `monitor_check()` of the tests
  - Produces: `monitor.py check`: every check once, one line per group, exit 1 if one is `✗`; `health_menu` in `scripts/cluster.sh` with choices 1, 7 and `b`; image tag `psql-cluster:18.7-20`
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: `monitor.main("check")` ends with the usage text, and `h` is an unknown choice
  - Acceptance: 1 shows one line each for cluster (`patroni`, `cluster`), etcd, services, backup (`wal`, `backup`), last drill (`drill`, `drill age`), certificates, disk (`disk`, `backup disk`) and database (`postgres`, `wraparound`). Several problems of a group stand on its one line; one `✗` makes the exit code non-zero
  - Acceptance: `cluster`, `backup`, `backup disk` and `wraparound`, which `run` leaves to the leader, are asked on whichever node the menu runs. The others look at this node, as in `run`. `CHECKS` and the alerts of `run` do not change
  - Acceptance: last drill is `✗` when the last drill on this node failed. On the node whose turn it is, it is `✓` with the date of the last success, `✗` when `drill age` says it is late, `–` when there was none yet. On another node `drill age` is not asked: `–` with this node's last success or "none", and the name of the node that drills now
  - Acceptance: `–` is neutral and does not fail the check. A check that fails, hangs or answers `NOT_ASKED` is `✗` with a text, never `✓`
  - Acceptance: the services line comes from the host: each service of `docker compose config --services` is `✓` only when running and healthy. `starting` is `–` with the service named; `unhealthy`, a missing or stopped container and an invented state are `✗` with the raw text, through `printable`. Confirm the `docker compose ps --format` fields first
  - Acceptance: `drill` gets `start_period: 1m` and `start_interval: 5s` in `compose.yaml`; without a start period its first check comes after 10 minutes. `backup` has a start period of 1 hour, so Docker should check it every 5 seconds until the first success (confirm in the lab; if not, it gets `start_interval` too). On a new cluster it stays `starting` until the first good backup
  - Acceptance: in the lab, after `scripts/update-node.sh` on all three nodes: within 2 minutes no service is `starting` and 1 exits 0 on each node. With one node stopped it exits non-zero and the cluster line is `✗`
  - Acceptance: `monitor.py check` sends nothing, does not touch `ALIVE_FILE` and works with an empty `NTFY_URL`. The screen says first that a hanging backup disk can take 90 seconds
  - Acceptance: when `monitor` is down or runs an older image, one `✗` says so and names choice 3, instead of the usage text; the services line is still shown
  - Acceptance: 7 runs `monitor.py test`; with an empty `NTFY_URL` it fails with that text. `b` returns without the Enter question; the end of the input leaves the whole menu. Both menus fit 24 lines and 80 columns
  - Acceptance: `README.md`, `README_TR.md` and "İzleme ve uyarı" of `docs/OPERASYON.md` name the choice and the command; `docs/MAP.md` lists `monitor.py check` under Shared helpers

- [x] "Health and backup" shows the logs, the connections and the backups
  - Why: after a red line the next look is at a log, the connections or the list of backups, each a command in another container
  - Uses: `health_menu`, `ask_db`, `printable`, `status`, `run`, `menu()` with `STATUS`; `patronictl list main`, `pgbackrest info`
  - Produces: `cleaned COMMAND...` in `scripts/cluster.sh`: output and errors of a command without control characters, its exit code kept; choices 2, 3 and 4 of `health_menu`
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: 2, 3 and 4 are unknown choices, and the status (choice 1 of the main menu) loses the letter `ş`
  - Acceptance: `cleaned` replaces `printable` everywhere, so there is one cleaner. The expectation in `check_menu_frame` stays as it is
  - Acceptance: a test feeds ESC, CR, DEL, a C1 character, a raw `\x9b` and a C1 character that only forms once the byte between its two halves is removed: none arrives; `ş` and `✓` do. A line appears while the command still runs, and Ctrl-C still ends a slow one
  - Acceptance: 2 shows `docker compose ps -a` and the last 10 log lines of each service, also of a stopped one
  - Acceptance: 3 shows the connections per database and role against the limit, without query text (decision 008), and the lag from `patronictl list main`. 4 shows `pgbackrest info`
  - Acceptance: each has a time limit, on the host and inside the container as in `ask_db`; 60 seconds for `pgbackrest info`, which reads over NFS
  - Acceptance: in the lab no secret value of `.env` is in the saved output of 2 to 4 → each is searched for, only the count is printed
  - Acceptance: `README.md`, `README_TR.md`, and "Log ve sorgu istatistikleri" and "Yedek" of `docs/OPERASYON.md` name the choices

- [x] "Health and backup" takes a backup and runs a restore drill
  - Why: before risky work a fresh backup is wanted now, and a repaired one has to be proven without waiting a month
  - Uses: `health_menu`, `cleaned`, `confirm`, `run`, `terminal`; `cluster.py`: `is_primary()`, `backup_info()`, `without_abandoned(info)`, `next_backup(info, ours)`, `full_backups(info)`, `newest(taken)`, `take_backup(kind, info)`, `clean(text)`; `drill.py now`; `repository()` and the fake tools of `backup_loop_turn()` in the tests
  - Produces: `cluster.py backup-now`: one backup now, on the primary only; choices 5 and 6 of `health_menu`; image tag `psql-cluster:18.7-21`
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: `cluster.py backup-now` ends with the usage text, and 5 and 6 are unknown choices
  - Acceptance: 5 asks, then runs `cluster.py backup-now` in the container `backup`, through `cleaned`. On a replica it refuses and calls no `pgbackrest backup`
  - Acceptance: the type is diff. It is full when `next_backup` says so or the newest full backup is damaged. An unmounted repository is refused as in `backup-loop`; it expires nothing itself, `backup-loop` does that once it sees the new backup
  - Acceptance: in the lab a second `backup-now` during the first, and one during a backup of `backup-loop`, end non-zero with a clear message, and the first backup finishes. They should share pgBackRest's lock in the `/tmp` of the container `backup` (confirm)
  - Acceptance: the question of 5 says that Ctrl-C leaves the backup running, and that this node must not be updated meanwhile
  - Acceptance: 6 asks and names the cost (a copy of the data + 1 GB, disk load, best on the asynchronous replica), then runs `drill.py now`. On a terminal it runs without `-T`: in the lab Ctrl-C ends the drill and leaves no copy. Without a terminal it runs with `-T < /dev/null`
  - Acceptance: an answer other than `y` calls nothing; a failed backup or drill shows its exit code
  - Acceptance: the three lab nodes get the new tag through `scripts/update-node.sh`; after 5 and 6, 1 of `h` exits 0 on each
  - Acceptance: `README.md`, `README_TR.md`, and "Yedek" and "Geri yükleme tatbikatı" of `docs/OPERASYON.md` name the choices and the command; `docs/MAP.md` lists `cluster.py backup-now` under Shared helpers

- [x] The menu hands the primary over
  - Why: a handover exists only as a part of an update, or as five commands to copy
  - Uses: `choice`, `run`, `cleaned`; `scripts/update-node.sh`: `ready`, `wait_ready`, `confirm`, `drop_typed`, its second look after the question; `cluster.py role`, `cluster.py sync-standby`; `update_node()`, `FAKE_DOCKER`, `in_terminal()`
  - Produces: `scripts/update-node.sh --handover-only [--yes]`; menu choice 9
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: `update_node("--handover-only", role="leader", answer="y\n")` exits 2 as an unknown option, and 9 is an unknown choice
  - Acceptance: it names both nodes, says that all connections to the primary are cut, asks, looks again after the question, switches over to the synchronous standby, waits for a healthy cluster and fails if this node is still the leader
  - Acceptance: it refuses before the question when the cluster or etcd is not healthy, or this node is not the primary. It never builds, restarts a container or asks `backup-check`: a handover is also a step of the cure for a damaged page. With `--no-build` or `--recreate` it exits 2. The existing tests of `update-node.sh` pass unchanged
  - Acceptance: 9 runs it through `cleaned`. Because its errors then go to a pipe, `confirm` of `update-node.sh` prints the question as a whole line when stderr is not a terminal; a prompt without a line end would be held back
  - Acceptance: a test with the real `update-node.sh` behind the menu on a pseudo terminal: what the switchover prints contains ESC and none arrives; the effect and then the question are on the screen before the answer is typed; `n` switches nothing
  - Acceptance: in the lab: hand over and back while a client writes, healthy each time, no acknowledged row is missing
  - Acceptance: `README.md`, `README_TR.md`, and "Güncelleme" and "Yedek bozuk sayfa içeriyor" of `docs/OPERASYON.md` name it; "Parolaları değiştirmek" says that it does not fit step 4, because the old primary cannot return with the old password

- [x] The menu creates the database and roles of an application
  - Why: today it is two long commands, and a wrong option writes a password hash to the log
  - Uses: `choice`, `run`, `confirm`, `terminal`, `cleaned`, `ask_db`, `menu()`; `scripts/create-app.sql` (`-v app=NAME`); `cluster.py role`, `cluster.py healthy`; `NOT_LOGGED`, `has_password()`, `CreateApp`, `check_no_core_dump()`
  - Produces: `create_app` in `scripts/cluster.sh`, menu choice 10; marker `app-passwords`
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: 10 is an unknown choice
  - Acceptance: the name must match `^[A-Za-z_][A-Za-z0-9_-]{0,56}$` in the C locale; an empty name, `a b`, `$(x)`, `dbname=postgres`, `ç` and 58 letters call nothing. Reserved names and `_owner` are still refused by `create-app.sql`
  - Acceptance: it goes on only on the primary of a healthy cluster, and only if no database `NAME` and no role `NAME` or `NAME_owner` exists: a second run would set the connection limit back to 60 and ask for new passwords. A failed look is a refusal
  - Acceptance: the question names the database, both roles, the limit of 60, and that the first run closes `postgres` and `template1` to other roles; without `y` nothing is created
  - Acceptance: `create-app.sql` runs with a time limit and through `cleaned`; a test puts ESC into its output and none arrives. The questions of the menu and the prompts of psql do not go through the pipe and are seen on a pseudo terminal
  - Acceptance: both passwords are typed at psql's own prompt: `\password "NAME"` and `\password "NAME_owner"`, with the double quotes, because psql folds an unquoted name to lower case (confirm on 18.7). `PGOPTIONS` is checked against `NOT_LOGGED`
  - Acceptance: a mixed-case test in `throwaway_postgres()`: with a role `My-Shop` beside a role `my-shop`, the quoted form sets the password of `My-Shop` only (`has_password`); the menu test finds the same quoted form in its call for `My-Shop`
  - Acceptance: without a terminal the password step is skipped. Skipped or failed, the menu says which step is missing and prints the command with the quoted names and without a password
  - Acceptance: in the lab neither a typed password nor `SCRAM-SHA-256` is in `docker compose logs db`, nor a password in the process list; `cluster.sh` is in the list of `check_no_core_dump`
  - Acceptance: in the lab the role `NAME` writes a row through port 5000 into a table of `NAME_owner` and cannot drop that table
  - Acceptance: the password step carries the marker `app-passwords`, listed in `docs/MAP.md`. The main menu still fits 24 lines and 80 columns
  - Acceptance: `README.md`, `README_TR.md` and "Bağlanmak" of `docs/OPERASYON.md` name the choice, and their `\password` commands get the quotes

- [x] Choice `e` lists, installs and updates extensions
  - Why: `CREATE EXTENSION` reaches the replicas by itself, the files of the extension do not; a node without them cannot run queries that use it after it is promoted
  - Uses: `heading`, `choice`, `run`, `confirm`, `ask_db`, `cleaned`, `pause`, `menu()`; `cluster.py role`, `cluster.py healthy`; `patronictl list` for the nodes; "Eklenti kurmak" of `docs/OPERASYON.md`
  - Produces: `extension_menu` in `scripts/cluster.sh` with choices 1 to 3 and `b`
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: `e` is an unknown choice
  - Acceptance: 1 shows per database the installed extensions with their version, marks those for which the image has a newer one, and lists what is ready to install. It works on every node
  - Acceptance: 2 asks for the database and the extension, 3 for the database; both only on the primary of a healthy cluster. The names must be in the lists of the server and reach SQL only as quoted psql variables; `a b`, `$(x)`, `"; DROP`, an empty and an unknown name change nothing
  - Acceptance: 2 asks every node for the extension and its version before the question. A node that lacks it, has another version or does not answer is named and nothing is installed
  - Acceptance: an extension that needs `shared_preload_libraries` and is not loaded (pg_cron) is refused with PostgreSQL's own reason and the section of `docs/OPERASYON.md`
  - Acceptance: 3 runs `ALTER EXTENSION ... UPDATE` only for those with a newer version in the image, after a question that names them
  - Acceptance: there is no choice that drops an extension: `DROP EXTENSION` can take columns with it
  - Acceptance: in the lab `pg_trgm` installed through the menu answers on all three nodes
  - Acceptance: `README.md`, `README_TR.md` and "Eklenti kurmak" of `docs/OPERASYON.md` name the choices

- [x] The menu finds the package of a new extension, and pgvector is in the image
  - Why: an extension that is not in the image needs an exact package version in `docker/Dockerfile` and a new tag, the same on every node. The user chose pgvector as the example
  - Uses: `extension_menu`, `run`, `cleaned`, `ARG EXTENSIONS` of `docker/Dockerfile`, `scripts/update-node.sh`
  - Produces: choice 4 of `extension_menu`; `EXTENSIONS` with pgvector; the next image tag
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: 4 is an unknown choice
  - Acceptance: 4 asks for a name of `[a-z0-9-]` only, looks it up in a throwaway container of the base image with a time limit, and prints the exact `EXTENSIONS` line, the tag to raise and the order of the nodes. It changes no file: the Dockerfile comes from git and must be the same on every node. An unknown name or no network says so
  - Acceptance: the image builds with pgvector at a fixed version; the three lab nodes get it through `scripts/update-node.sh` and stay healthy
  - Acceptance: between the first and the last node, choice 2 refuses `vector` and names the nodes that lack it. Afterwards it installs it, and a distance query gives the same answer on all three nodes, also after a failover
  - Acceptance: update with extensions in use: `pg_trgm` and `vector` are installed in a lab database with filled tables and an index of each. `scripts/update-node.sh --recreate` then runs on all three nodes, the primary last. Afterwards both versions, the row counts and the answers of a search through each index are as before, on every node
  - Acceptance: Trivy on the new image as in the phase closure
  - Acceptance: `README.md`, `README_TR.md` and `docs/OPERASYON.md` name choice 4 and that pgvector is included

- [x] The menu upgrades five filled sample databases from 14 to 18, to look at
  - Why: `test-upgrade.sh` uses data it plants itself and removes everything at the end; the user wants to see real databases after each version. The user asked for this as the last work of the phase
  - Uses: `scripts/update/test-upgrade.sh` (its steps, images and comparison), `scripts/update/check-upgrade.sh`, `choice`, `run`, `confirm`, `cleaned`, `menu()`; decision 007 (only in throwaway containers)
  - Produces: a menu choice under "MAJOR UPGRADE" that runs the upgrade with sample data and keeps the result, and one that removes it
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: the choice is unknown in the menu test
  - Acceptance: five different filled databases are loaded into PostgreSQL 14. Public samples (candidates: Pagila, Chinook, Northwind; confirm source, licence and that they load into 14) come from a fixed version and are checked against a SHA-256 in the repo; a wrong sum stops before anything is loaded. What cannot be found is generated. No dump is committed
  - Acceptance: two extensions go along: `pg_trgm` (in the image) and `vector` (a package of its own for 14, 16 and 18), each with a filled table and an index in one of the databases. After each version the extension loads, a search through its index gives the same rows as in 14, and `ALTER EXTENSION ... UPDATE` brings it to the version of the new server
  - Acceptance: a run without the `vector` package on the new side shows that the upgrade stops, names the extension and the database, and leaves the old server usable
  - Acceptance: a dump is code from outside: it is loaded in a container without a published port, without a mount of the project and without a secret of `.env`; the network is only used for the download
  - Acceptance: after 14 → 16 and again after 16 → 18 the screen shows one line per database with its version, tables, rows and `✓`/`✗`. Checked each time: every table has the same rows and content as in 14, `pg_amcheck` is clean, every index is valid, sequences go on, extensions, views and functions work, and a write succeeds
  - Acceptance: a test changes one row between two versions, and that database is `✗` with a non-zero exit code
  - Acceptance: a blocker that `check-upgrade.sh` reports is shown with its database; the upgrade does not go on over it
  - Acceptance: at the end the server of 18 keeps running, and the menu prints the command that opens `psql` in it. The choice that removes it asks first and deletes only what carries the label of this run; a second start while one is there refuses
  - Acceptance: the running cluster, its volumes and its images are not touched: its containers are the same before and after
  - Acceptance: `README.md`, `README_TR.md` and the upgrade section of `docs/OPERASYON.md` name both choices; a deletion marker goes to `docs/MAP.md`

- [x] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: the gates of the phase 3 closure box, with the previous `chore: close phase` commit as the start; `image/` is `docker/` in its commands
  - Acceptance: smoke run of the menu in the lab, on a terminal and through a pipe: `h` 1 exits 0 on all three nodes once no service is `starting`, and non-zero while one node is stopped; handover and back; the application made for the test is dropped again
  - Acceptance: no secret value of `.env` is in the saved output of every choice of `h` → only the count is printed

## Phase 6: One confirmation

- [x] Every confirmation goes through one shared function
  - Why: twice in phase 5 a confirmation was wrong: an early `y` was accepted, and `--remove` did not ask. The question is written four times, so a fix in one place misses the others; `.claude/rules/scripts.md` asks for one confirm function
  - Uses: `drop_typed [fd]` of `scripts/drop-typed.sh`; `confirm` of `scripts/cluster.sh`, `scripts/update-node.sh` (reads fd 3) and `scripts/check-failover.sh`; the question of `--remove` at the end of `scripts/update/sample-upgrade.sh`; `in_terminal(command, typed, env, arguments)`, `menu()`, `update_node()`, `FAKE_LAB`, `check_no_core_dump()` of `docker/test_cluster.py`; `samples_removed()` of `scripts/update/test_check_upgrade.py`
  - Produces: `scripts/confirm.sh`, sourced by the four scripts, with `drop_typed [fd]` (moved, unchanged) and `confirm QUESTION [fd]`: 0 only for `y` or when `assume_yes` is `yes`, otherwise 1, and no text of its own after the answer. Sourcing it sets `assume_yes=no`; only the `--yes` of a script changes that. `scripts/drop-typed.sh` is gone
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: no red first, the behaviour stays. What no test covers yet is pinned before the change, green before and after: on a terminal, `sample-upgrade.sh --remove` with `y` typed before the question and `n` at it calls no `docker` (a fake one, in `docker/test_cluster.py`); `check-failover.sh` takes a `y` from a pipe, refuses `yes` and an empty input, and asks nothing with `--yes`; `assume_yes=yes` in the environment skips no question of the four scripts
  - Acceptance: `check_menu`, `check_menu_terminal`, `check_update_node`, `check_update_typed_early`, `check_failover_typed_early`, `check_handover`, `check_handover_in_menu` and `samples_removed` pass with their expectations unchanged. Only the file lists in `menu()` and `check_no_core_dump()` name `confirm.sh` instead of `drop-typed.sh`
  - Acceptance: with the call of `drop_typed` taken out of `confirm` in a copy, the early `y` tests of all four scripts go red
  - Acceptance: one place asks → `git grep -nF '[y/N]' -- scripts` finds only `scripts/confirm.sh`, and `git grep -n 'drop-typed' -- . ':!docs/todo.md' ':!CHANGELOG.md'` finds nothing
  - Acceptance: each script keeps its own text after a no: `Nothing was done.` (menu), `Nothing was changed on the running node.`, `Nothing was changed.` and `Nothing was deleted.`, with the same exit codes. In the menu one small wrapper around `confirm` prints it for all its questions. `--yes` exists where it does today and nowhere else
  - Acceptance: when stderr is not a terminal, `update-node.sh` still prints the question as a whole line, after `drop_typed`. Ask the user before writing code: with one rule for all, the other three would print that line too when their errors go to a pipe or a file, the only visible change. Without a yes only `update-node.sh` does it
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py check_samples` ends with `ok`; it is not part of the Test command and needs a machine without sample databases
  - Acceptance: in the lab `scripts/check-failover.sh` changes nothing after `n`, and after `y` ends with `No acknowledged row was lost.`
  - Acceptance: the lint command of `CLAUDE.md` is clean without a new suppression
  - Acceptance: "Shared helpers" of `docs/MAP.md` lists `scripts/confirm.sh` (asks, drops what was typed before the question, honours `--yes`) in place of the line of `scripts/drop-typed.sh`

- [x] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: the gates of the phase 3 closure box, with the previous `chore: close phase` commit as the start; `image/` is `docker/` in its commands

## Phase 7: The upgrade check says what to fix

- [x] The access test waits until each replica has its new database
  - Why: when the primary is not node1, `check-access.sh` can fail although every rule holds. It creates the database and at once connects through all three nodes, and libpq stops at the first replica that says "database does not exist". Seen on 14, not yet tried on 18
  - Uses: `main()`, `sql PASSWORD CONNINFO SQL`, `failed` of `scripts/check-access.sh`; `update-node.sh --handover-only`; `executable()` of `docker/test_cluster.py`
  - Produces: `wait_for_replicas` in `scripts/check-access.sh`, called after `CREATE TABLE written`; `check_access_waits` in `docker/test_cluster.py`
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first in the lab on 18: hand over until node1 is a replica, run `SELECT pg_wal_replay_pause()` on it and start the script → `FAIL  5432 write with target_session_attrs` with "does not exist". Confirm that the pause does not block the commits of the primary. If this is not red on 18, stop and tell the user
  - Acceptance: red first in `docker/test_cluster.py`: with fake programs in `PATH`, a replica lacks the database for its first two answers, and the multi-host connection comes too early
  - Acceptance: the wait asks each node for the table `written`, as the role `access_check` with `sslmode=verify-full`. It does not use the candidate in `~/app/psql-cluster`: `count(*) = 2` breaks with any other WAL receiver, `pg_current_wal_lsn()` moves on while others write, and after the loop it goes on silently
  - Acceptance: in the lab, resumed after 3 seconds → `All access rules hold.` Never resumed → after at most 30 seconds the script names node1, returns 1 and drops its role and database. Patroni resumes a paused replay by itself within `loop_wait`, so this was tried with `SIGSTOP` on the startup process of node1. Replay is resumed at the end and `cluster.py healthy` is 0 on all three nodes
  - Acceptance: 10 runs in a row with node2 or node3 as the primary pass
  - Acceptance: "Erişim kurallarını denemek" of `docs/OPERASYON.md` names the wait and its failure

- [x] Every finding says how to fix it, and the end says whether the upgrade may start
  - Why: the user fixes by hand and runs the check again, so each line needs a short reason, its cure and a plain answer at the end
  - Uses: `cluster_sql`, `database_sql`, `collation_sql`, `report`, `load_globals`, `failed_statement`, `finding`, `die`, `main` of `scripts/update/check-upgrade.sh`; `check_planted` of `scripts/update/test_check_upgrade.py`
  - Produces: `finding LEVEL DATABASE NAME REASON FIX`; the SQL rules return the fix as a fifth column. The fourth field of a line is `REASON: FIX`, each cleaned and cut on its own, so a long reason cannot push the fix out; `check_fixes` in the tests
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: the user approved (2027-01-01) that tests of earlier boxes change; the summary shows old and new: `check_silent_error` (2 reasons), `check_imitating_error` and `shown_for_hostile` expect `MESSAGE: FIX` instead of `MESSAGE; pg_upgrade --check does not see it`, and `check_planted_code` looks for `planted: ran: ` instead of `planted: ran;`
  - Acceptance: red first: `check_fixes` has one hand-written reason and cure per kind of finding. Without a cure today: database closed to connections, `template0` open, refused column type, missing library, extension not in the target image, failed role statement, failed schema statement
  - Acceptance: a reason is short and the same for every output: at most 60 characters apart from names, versions and the message of the server. Missing library: `not in 18: library NAME`. Extension without its files: `not in 18, cannot be updated`. Failed statement: only the message of the server. What was advice in a reason is now the fix
  - Acceptance: what others search for stays: `library`, `md5 password`, both glibc versions, and `: REINDEX after the upgrade` for `test-upgrade.sh`
  - Acceptance: the missing library and the missing extension offer both ways: install the package in the target image, or `DROP EXTENSION name;` only if nothing uses it, because it can take columns along
  - Acceptance: a failed schema statement says: drop or rewrite the object (a view on a removed column: drop it, create it again without the column). A failed `ALTER ROLE ... SET` says `RESET`, a failed `GRANT` says `REVOKE`, a failed `CREATE DATABASE` names the locale
  - Acceptance: a name in a command of a fix is quoted by the server (`%I`). If cleaning or cutting changed the name, the fix has no command with it: pasted, it would hit another object
  - Acceptance: after the line `N BLOCKS, M ACTION` comes `The upgrade must not start. Fix the blockers and run this again.`; with 0 blocks, that nothing found stops it and which work is left. With exit code 2 the last line says that the answer is not complete and the upgrade must not start
  - Acceptance: exit codes 0, 1 and 2, the first three fields and the number of four fields stay → `scripts/update/test-upgrade.sh` passes and `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`
  - Acceptance: `README.md`, `README_TR.md` and "Major yükseltme ön kontrolü" of `docs/OPERASYON.md` describe the loop: check, fix, check again. The latter says, in place of the old mark, that `pg_upgrade --check` does not see a failed statement

- [x] The status frame of the menu shows the running PostgreSQL version
  - Why: asked by the user (2027-01-01): before an upgrade the menu should say which version runs now
  - Uses: `frame` of `scripts/cluster.sh`; `menu()`, `check_menu_frame` of `docker/test_cluster.py`
  - Produces: `╭─ psql-cluster ─ PostgreSQL 18.7 ─…╮`, the version of this node as its server tells it
  - Run: sonnet/medium
  - Agents: test-runner
  - Acceptance: red first: the frame has no version. No answer or an unexpected one leaves the title as it was; the frame keeps its width, also in the C locale

- [x] The upgrade check does not print the value of a setting
  - Why: all settings of a database are loaded as one command and the report names its first line, so `ALTER DATABASE shop SET "app.jwt_secret" TO '...'` is printed with its value when any later setting fails. Found by the security review of the box before; older than that box
  - Uses: `take_statement`, `load_globals` of `scripts/update/check-upgrade.sh`; `CLUSTER`, `EXPECTED`, `FIXES` of `scripts/update/test_check_upgrade.py`
  - Produces: the third field of a failed `ALTER ROLE ... SET` or `ALTER DATABASE ... SET` ends before ` TO `
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: a database with a secret as its first setting and a removed setting after it prints the secret
  - Acceptance: `EXPECTED` and `FIXES` expect `ALTER ROLE tuned SET force_parallel_mode` without its value. This changes tests of earlier boxes: ask the user before the commit
  - Acceptance: a setting whose name or role has ` TO ` inside quotes is not cut there
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`

- [x] The upgrade check does not print a string of any failed statement
  - Why: the box before cuts only `ALTER ROLE/DATABASE ... SET`. pg_dump writes a trigger with its `WHEN` and arguments on one line, so `... WHEN (pg_is_in_backup()) EXECUTE FUNCTION hook('Bearer ...')` is printed with its token; so is a default of a function argument. Found by the security review of the box before; older than that box
  - Uses: `without_value`, `take_statement`, `load_globals` of `scripts/update/check-upgrade.sh`; `check_setting_values`, `EXPECTED`, `FIXES`, `check_imitating_error`, `HOSTILE` of `scripts/update/test_check_upgrade.py`
  - Produces: the third field of a failed statement ends before its first `'` outside a quoted name
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: a trigger with a secret argument and a function with a secret default, both refused by 18, print the secret
  - Acceptance: a `'` inside a quoted name does not cut; a name with a line break, whose quotes cannot be told apart, prints no string either
  - Acceptance: if a test of an earlier box expects a string, ask the user before the commit
  - Acceptance: "Major yükseltme ön kontrolü" of `docs/OPERASYON.md` says that planted code can read the settings and connection strings that are stored in the schema of its own database and put them into its error message; today it says that such code reaches no password
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`

- [x] `check_control_characters` says what it got when the measured time is missing
  - Why: on 2027-01-01 one of four full runs failed with `'NoneType' object is not subscriptable`: the exit code and the finding were right, but the errors had no line `user N`. Not seen again in 52 runs, 25 of them next to the full suite, so the cause is not known, and the failure does not show the text
  - Uses: `check_control_characters` of `scripts/update/test_check_upgrade.py`
  - Produces: an assertion that prints the errors of the script when they have no such line; no expectation changes
  - Run: sonnet/medium
  - Agents: test-runner
  - Acceptance: with a `TIMEFORMAT` without `user` the failure shows the whole errors
  - Acceptance: if the text then shows a cause in `check-upgrade.sh`, that is fixed too, red first

- [x] On a terminal the upgrade check is a readable list
  - Why: the user confirmed this layout (the real text is English): one line with mark, database, object and short reason, and below it what to do
    `✗ sales    extension: adminpack       not in 18: library $libdir/adminpack`
    `           Fix: if nothing uses it: DROP EXTENSION adminpack;`
    `! server   work_mem = 64MB            does not come over`
    `           Set it in the new cluster after the upgrade`
  - Uses: `finding`, `clean`, `report`, `failed_statement`, the last lines of `main`; `scripts/cleaned.sh`; the colour rule at the top of `scripts/cluster.sh`; `HOSTILE` of the tests
  - Produces: `blocker` and `action`, each `DATABASE NAME REASON FIX [OBJECT]`, in place of `finding` (five parameters are the limit). `OBJECT` is what the terminal shows, such as `view: public.monitor`, otherwise `NAME`; the SQL rules return it as a sixth column. `show_row` prints for a terminal or a pipe; `check_terminal` in the tests
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: on a pseudo terminal the planted server of `check_terminal` gives tab separated lines. The expected screen is written by hand for 80 columns
  - Acceptance: `✗` is BLOCKS, `!` is ACTION, the database `-` is shown as `server`. A heading names the versions; at the end stand the number of blockers and the answer of the box before
  - Acceptance: only the second line of a blocker starts with `Fix:`; that of an action has no prefix. Reason and fix are the texts of the piped line; there is none that only the terminal has
  - Acceptance: a failed statement is shown by kind and name if it is a plain `CREATE` of a view, table, function or index, otherwise as the statement itself
  - Acceptance: only a stdout that is a terminal gets this layout; the exit codes are the same in both
  - Acceptance: `clean` also removes the characters that turn the reading direction, break a line or are invisible, for both outputs, with the expression of `scripts/cleaned.sh`, which both scripts take from one place. Red first: a text with U+202E in `HOSTILE` arrives as it is. Afterwards it is gone from the piped line and from the terminal
  - Acceptance: apart from these characters the piped output is byte for byte as before this box
  - Acceptance: every text of `HOSTILE` is shown on the terminal without a control character, and none can start a line with a mark
  - Acceptance: red and yellow marks follow the rule of `cluster.sh`: none with `NO_COLOR` or when stdout or stderr is no terminal. `NO_COLOR` keeps the layout
  - Acceptance: at 80 and at 40 columns no line is longer than the terminal. A name too long for its column pushes the reason to the next line; names and fixes are wrapped and indented, never cut to fit. An unknown width counts as 80
  - Acceptance: choice 5 shows the layout without a change, because `cluster.sh` starts the script directly → a test runs the real script behind the menu on a pseudo terminal
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`; the Test command does not run it
  - Acceptance: both READMEs and "Major yükseltme ön kontrolü" of `docs/OPERASYON.md` show the layout and say that a pipe gets the tab separated lines

- [x] The upgrade check lists the server settings that do not come over
  - Why: `pg_upgrade` does not copy `postgresql.conf`; a lost `work_mem = 64MB` shows only later as a slow server, and a removed setting keeps the new one from starting
  - Uses: `action`, `query`, `start_trial`, `check_database`, the once-only pattern of `globals_shown`; `SETTINGS`, `server()`, `findings()`, `check_terminal` of the tests
  - Produces: `settings_sql` and `settings_shown` in `scripts/update/check-upgrade.sh`; rows `ACTION`, `-`, `work_mem = 64MB`, or the name alone when the value is not shown; `check_settings` in the tests
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: approved by the user (2027-01-01), the summary shows old and new: every test server starts with the five settings of `SETTINGS`, so the tests that expect an exact list of findings get exactly these five lines more
  - Acceptance: red first: `work_mem = 64MB` in `postgresql.conf` gives no line. Then one ACTION `does not come over` with the fix "set it in the new cluster after the upgrade"
  - Acceptance: listed is what the file, `ALTER SYSTEM` or the command line sets to another value than the default of the target. Names and defaults of the target come from the empty trial server, read before any schema is loaded into it
  - Acceptance: a setting that the target does not have says to leave it out, because the server does not start with it: `old_snapshot_threshold`, `vacuum_defer_cleanup_age`. A renamed one gives the new name: `force_parallel_mode`, `ssl_ecdh_curve`. Confirm the renames in the source of 18. An extension parameter is not called removed: its library may just not be loaded
  - Acceptance: a value is shown only for the types bool, integer, real and enum and a name without a dot, and for `TimeZone`; all others show the name only. A test sets a marker as value of `primary_conninfo`, `ssl_passphrase_command`, `archive_command` and `my_ext.token`: it is nowhere in the output or the errors, piped or on a terminal
  - Acceptance: the session of the check hides nothing: `statement_timeout`, `lock_timeout`, `jit` and `default_transaction_read_only` in the file are listed, and so is the `work_mem` of the file when `ALTER DATABASE` sets another one for the database that is asked
  - Acceptance: no line for what initdb, the OS or Patroni sets: a fresh `postgres:14.25` with locale `en_US.UTF-8`, `cluster_name`, `hot_standby`, `port`, `listen_addresses` and the file paths gives none. Limits such as `max_connections = 500` are listed, also when Patroni sets them
  - Acceptance: `TimeZone` is the one exception, decided by the user: initdb sets it, but it is listed with its value when it differs from the one of the target, because times would be shown differently
  - Acceptance: `ALTER DATABASE` and `ALTER ROLE` settings are not listed; one that 18 does not have stays a BLOCKS of the trial load. A test pins this for a database, `check_planted` has it for a role
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`; the Test command does not run it
  - Acceptance: "Ayarlar taşınmaz" of `docs/OPERASYON.md` and the upgrade check row of both READMEs say so

- [x] The upgrade check points at functions that name something removed
  - Why: the body of a function is text, so the trial load does not see `pg_start_backup` in it; it fails at the first call after the upgrade
  - Uses: `database_sql`, `action`; `PLANTED`, `HARMLESS` of the tests
  - Produces: a list of removed names, each with its release and replacement, in `scripts/update/check-upgrade.sh`; rows `ACTION`, database, function with its arguments; on a terminal `function: NAME`; `check_function_hints` in the tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: functions in SQL and PL/pgSQL that name `pg_start_backup`, `pg_stop_backup` and `buffers_backend` give no line. Then one ACTION each, with the name and the release that removed it and, as the fix, what replaces it
  - Acceptance: the reason starts with "look at this" and says that it is a name search and no proof. It never makes the exit code 1
  - Acceptance: the list comes from the release notes of 15 to 18 ("Migration to Version"), not from memory
  - Acceptance: only whole words count: `buffers_backend_like` gives nothing. Functions of an extension, C functions and `BEGIN ATOMIC` bodies, which the trial load tests, are left out. The body itself is never printed
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`; the Test command does not run it
  - Acceptance: "Metin olarak saklanan fonksiyon gövdeleri denenmez" of `docs/OPERASYON.md` names the hint, and that no hint does not mean the function is fine

- [x] The upgrade check can look at the step to 16 alone
  - Why: the user goes 14 → 16 → 18, and today only 18 can be the target
  - Uses: `TARGET`, `main`, `cluster_sql`, `database_sql`, the settings and the list of removed names of `scripts/update/check-upgrade.sh`; `BINARIES_16` of `scripts/update/steps.sh` (`postgres:16.16-trixie`); `upgrade`, `new_directory`, `fix_blockers` of `scripts/update/test-upgrade.sh`
  - Produces: `check-upgrade.sh IMAGE` checks the one step from 14 to the major of that image, 16 or 18; `check_step_to_16` in the tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: with the image of 16 the script ends with "The target image is not PostgreSQL 18."
  - Acceptance: the target comes from the image; another major than 16 or 18 exits 2. Reasons and heading name the version that was checked
  - Acceptance: with 16, a view on `pg_is_in_backup()` and an `aclitem` column are BLOCKS, a view on `buffers_backend` is not. Rules of a later release stay silent: checksums that are off and md5 (18), `search_path` (17), names removed after 16. Checksums that are on are an ACTION (decided 2027-01-02: `initdb` of 16 creates none, and `pg_upgrade` refuses the difference). NOT NULL of a child table is BLOCKS here too (decided 2027-01-02: `pg_upgrade` 16.16 refuses it). Settings are compared with the defaults of 16
  - Acceptance: `pg_upgrade` itself agrees → `scripts/update/test-upgrade.sh` also runs `upgrade 14 16 16-check --check` three times within `fix_blockers`: with the `aclitem` column left it is refused, with the NOT NULL case left too, and with only `adminpack` left it is accepted. It still ends with `The rehearsal passed.`
  - Acceptance: with the image of 18 the piped output is byte for byte as before this box
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`; the Test command does not run it
  - Acceptance: both READMEs and "Major yükseltme ön kontrolü" of `docs/OPERASYON.md` name this form, and an own image of 16 for extensions that the official one does not have

- [x] Without an argument the upgrade check says which step a blocker stops
  - Why: the user wants to know in one run what must be fixed before the step to 16 and what only before the one to 18. Each database is tried in two server versions, which about doubles the time
  - Uses: `check-upgrade.sh IMAGE`, `main`, `show_row`, `blocker`, `action`; `BINARIES_16` of `scripts/update/steps.sh`; the cases of `check_step_to_16`
  - Produces: `check-upgrade.sh` without an argument checks the steps to 16 and to the image of `compose.yaml`; `check_both_steps` in the tests
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: without an argument a view on `pg_is_in_backup()` and one on `buffers_backend` get no word about the step
  - Acceptance: each image is checked in a subshell that hands over its rows with reason, fix and object still apart. A variable of the environment cannot switch this inner format on
  - Acceptance: rows are compared by their first three fields, an ACTION also by its reason (decided 2027-01-02). When both runs have a row, the one of 18 is shown, with what 16 says if that is another reason. Each run compares the settings with the defaults of its own target
  - Acceptance: the reason of each blocker ends with the step, in both outputs: `stops the step to 16` when the run of 16 has it, `stops only the step to 18` when only the run of 18 has it and the run of 16 checked that database to the end. Otherwise, also without the image of 16, no step is named and the reason ends with `step not known`, so that a message of the server cannot claim one. An ACTION that only one run has says so too (decided 2027-01-02: the name of a setting in 18 keeps 16 from starting). One found only for 16, such as an extension missing in that image, is listed too and says that going straight to 18 avoids it
  - Acceptance: no finding of either run is lost, the last count covers both, and the exit code is 2 if one run was incomplete, else 1 if anything blocks
  - Acceptance: on a terminal the heading is `14 → 16 → 18`, and one line, `Checking the step to 16 first, the list comes after it`, stays until the list begins. Reason: today findings appear one by one, but the rows of 16 have to wait for the comparison, and with many databases the screen would be silent for minutes. Piped output does not get this line
  - Acceptance: the user needs the image of 16 on the machine. The script downloads nothing: without it, it checks the step to 18, says that the step to 16 was not checked and prints `docker pull postgres:16.16-trixie`. Having run `test-upgrade.sh` may not be enough, a build does not have to leave the image behind (confirm)
  - Acceptance: with an image as argument nothing changes: `test-upgrade.sh` passes. Ctrl-C in either run leaves no container
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`; the Test command does not run it
  - Acceptance: both READMEs and "Major yükseltme ön kontrolü" of `docs/OPERASYON.md` name this form, the pull and the longer time

- [x] An extension that the image lacks is one blocker in the upgrade check, not sixty
  - Why: when the library of an extension with a type is missing, its operators, casts and operator classes fail in the trial load too. `hstore` missing in the image of 16 gave 59 BLOCKS for one cause. The official image of 16 has no pgvector, so without an argument everybody who uses it gets such a list
  - Uses: `failed_statement`, `try_schema`, the `library` and `extension` rules of `database_sql` in `scripts/update/check-upgrade.sh`; `image_with`, `script_with`, `check_imitating_error` of the tests
  - Produces: `check_missing_extension` in the tests
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: with an image of 16 without `hstore` a database with the extension and nothing else gives more than one BLOCKS row
  - Acceptance: then it gives one, `public.hstore`, for the step to 16. A table with a column of its type is still named, once, or the row of the extension says that what uses it follows
  - Acceptance: what belongs to the extension is told by the catalog of the old server (`pg_depend`, `deptype = 'e'`), not by the words of a message, which code in the old database can choose: `check_imitating_error` stays green, and a view of the user that fails for another reason in the same database is still a blocker
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`; the Test command does not run it
  - Acceptance: "Major yükseltme ön kontrolü" of `docs/OPERASYON.md` says what one row for an extension stands for

- [x] The upgrade check ends with one line per database: ready or not, for 16 and for 18
  - Why: the user wants a plain yes or no before the upgrade, and which database is in the way. Today only databases with a finding are named, so a clean one and a forgotten one look the same. Decided 2027-01-01: the check says no, it does not run or lock the real upgrade (decision 007)
  - Uses: `main`, `answer`, `check_database`, `show_row` and the joined rows of both steps in `scripts/update/check-upgrade.sh`; `run` and choice 5 of `scripts/cluster.sh`; `check_both_steps`, `check_terminal` of the tests; `menu()` of `docker/test_cluster.py`
  - Produces: `summary` in `scripts/update/check-upgrade.sh`, printed on a terminal between the findings and the last lines; `check_summary` in the tests; choice 5 tells "blockers found" from "the check failed"
  - Layout: `             16            18`
    `✓ crm        ready         ready`
    `✗ sales      1 blocker     2 blockers`
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: a server with one clean database, one with a blocker for 16 only and one with a blocker for 18 only gives no line for the clean one. Then each has its line with the right count under each version
  - Acceptance: every database of the server is listed, also one closed to connections; `template0` only if it has a blocker. Blockers with the database `-` stand in a line `server`, which is left out when there are none
  - Acceptance: a database that could not be checked to the end says `not checked` under that version, never `ready`. Without the image of 16 the whole column says `not checked`, and the last line does not say yes for 16
  - Acceptance: an extension that the image of 16 or of 18 lacks counts as a blocker of its database under that version only
  - Acceptance: the last line names the databases to fix, at most three and then `and N more`. One blocker anywhere means no for the whole server, because `pg_upgrade` moves all databases together
  - Acceptance: ACTION lines do not change `ready`; they are counted below as today. With an image as argument there is one column
  - Acceptance: names are cleaned; at 40 columns no line is longer than the terminal; the piped output and the exit codes stay as before this box
  - Acceptance: after choice 5 the menu does not say `✗ Failed: exit code 1.` when the check worked and found blockers; exit code 2 still counts as failed, and every other choice stays as it is
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`; the Test command does not run it
  - Acceptance: both READMEs and "Major yükseltme ön kontrolü" of `docs/OPERASYON.md` show the summary and say that `ready` means no known blocker was found: take a backup and run `pg_upgrade --check` all the same

- [ ] Choice 5 asks for the old server, and the password does not travel without TLS unnoticed
  - Why: today choice 5 works only if `PGHOST`, `PGUSER` and `PGPASSWORD` were exported before the menu started. libpq's default `prefer` falls back to a connection without TLS and says nothing
  - Uses: `run`, `choice`, `drop_typed` of the menu; `start_reader` and `main` of `scripts/update/check-upgrade.sh`; `menu()`, `in_terminal()`, `check_menu`, `check_no_core_dump` of `docker/test_cluster.py`; `check_wrong_target` of `scripts/update/test_check_upgrade.py`
  - Produces: `ask_old_server` in `scripts/cluster.sh`, marker `old-server-login`; `PGSSLMODE=require` as the default of `check-upgrade.sh` for a server on the network; `check_menu_old_server` and `check_unencrypted` in the tests
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: approved by the user (2027-01-01), the summary shows old and new: `check_menu` sets `PGHOST`, `PGUSER` and `PGPASSWORD` for choice 5, and the service file of `check_wrong_target` gets `sslmode=disable`; what both expect stays
  - Acceptance: red first: choice 5 without `PG*` starts the script without a question, and a server without TLS on a bridge address is checked without a word
  - Acceptance: it asks for host, port (empty: 5432), user (empty: `postgres`) and password. `PGHOST`, `PGHOSTADDR`, `PGUSER`, `PGPASSWORD` and `PGPASSFILE` are used without asking; the port is asked only together with the host; with `PGSERVICE` nothing is asked. An empty password is passed on as none
  - Acceptance: host and port are checked first: an empty host, `a b`, `$(x)`, `host=x`, port 0, 65536 and `x` start nothing. A user with a control character or more than 63 bytes neither
  - Acceptance: on a pseudo terminal the password is not shown, and after Ctrl-C at its question the terminal echoes again. Spaces and backslashes in it arrive unchanged
  - Acceptance: text typed before a question is dropped; from a pipe each line answers its question. The end of the input leaves the menu with 0 at each of the four questions
  - Acceptance: the password is in no argument: a test reads the process list while the check runs. No other choice gets the password that was typed, and a second choice 5 asks again. One that was exported before the menu started stays in the environment as today
  - Acceptance: with `PGSSLMODE` unset, a server on the network gets `require`. What counts is the address that libpq connects to: `PGHOSTADDR` if it is set, whatever `PGHOST` says, otherwise `PGHOST`. A socket, `localhost`, `127.*` and `::1` are not on the network, nor is an unset host; in a list every entry has to be local
  - Acceptance: with `PGSERVICE` the script does not know the host, so it always sets `require`, also when `PGHOST` is set; an `sslmode` in the service file wins over it (confirm on 18). A set `PGSSLMODE` is never changed
  - Acceptance: if the server has no TLS the check ends with 2 before the password is sent, and says that `PGSSLMODE=disable` goes on without encryption
  - Acceptance: the docs say that `require` encrypts but does not prove who the server is; `verify-full` with `PGSSLROOTCERT` does
  - Acceptance: both menus still fit 24 lines and 80 columns
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`; the Test command does not run it
  - Acceptance: `README.md`, `README_TR.md` and "Major yükseltme ön kontrolü" of `docs/OPERASYON.md` name the choice; the marker is in `docs/MAP.md`

- [ ] The upgrade check says when a name has bytes that are not UTF-8
  - Why: in an SQL_ASCII database a name can have any bytes, such as `müşteri` in LATIN1. They are lost before the script gets the name, so the transaction `p\xffay` is shown as `pay`, and the fix would end another one. Found by the security review of the terminal layout; older than that box
  - Uses: `cluster_sql`, `database_sql`, `collation_sql`, `UNSEEN_NOTE`, `show_row` of `scripts/update/check-upgrade.sh`; `HOSTILE_BYTES`, `UNSEEN_IN_NAME`, `check_broken_names` of the tests
  - Produces: the note `(the name has invisible characters)` also for such a name
  - Run: sonnet/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: red first: prepared transactions `pay` and `p\xffay`, and a role and a database with such a name, give lines without a note. Then only the ones with the byte have it. The server has to tell, psql drops the byte
  - Acceptance: a fix for such a name has no command. Today an interrupted `DROP DATABASE` of `sales\xff` gives `finish it: DROP DATABASE sales;`, and pasting that drops the real `sales`; a closed one says `or drop the database`. Found by the security review of the summary; do this box before the fix lines are used on a real server
  - Acceptance: a blocker of `sales\xff` no longer counts for `sales` in the summary (`list_databases` already tells the two apart by their length in bytes)
  - Acceptance: the piped output of all other lines is byte for byte as before this box
  - Acceptance: `python3 -B scripts/update/test_check_upgrade.py` ends with `ok`; the Test command does not run it

- [ ] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: the gates of the phase 3 closure box, with the previous `chore: close phase` commit as the start; `image/` is `docker/` in its commands
  - Acceptance: the upgrade check passes against real servers → `python3 -B scripts/update/test_check_upgrade.py`
  - Acceptance: smoke run of choice 5 on a terminal of 80 columns, against a throwaway PG14 with one blocker for 16, one for 18 and `work_mem = 64MB`: the list has the confirmed layout, both steps are named, exit code 1. Both are fixed by hand as their fix lines say; the second run shows 0 blockers and still the setting
  - Acceptance: each run leaves the server as it was: a `pg_dumpall` before and after it is equal apart from the `\restrict` and `\unrestrict` lines, whose key is random in every dump
