# Changelog

## Unreleased

### Documentation

- Announce v1.0.0 and link the READMEs to the exact sections
- Plan phase 7, the upgrade check says what to fix
- Plan the upgrade check's summary per database

### Features

- Say how to fix each finding of the upgrade check and whether it may start
- Show the running PostgreSQL version in the menu
- Show the upgrade check as a readable list on a terminal
- List the server settings that do not come over in the upgrade check
- Point at functions that name something removed in the upgrade check
- Check the step to PostgreSQL 16 alone in the upgrade check
- Say which step a blocker stops in the upgrade check
- Show a missing extension as one blocker in the upgrade check
- End the upgrade check with one line per database

### Fixes

- Wait until every replica has the new database in the access test
- Keep the value of a setting out of the upgrade check's report
- Keep strings of a failed statement out of the upgrade check's report

### Tests

- Show the errors when the upgrade check's time is missing

## 1.0.0 — 2027-01-01

### Documentation

- PgBouncer kararı ve kutucuğu
- Lisans ribbonu ve güncel durum
- HAProxy'yi kapatma kararı ve kutucuğu
- Translate the task list to English
- Bring the major upgrade rehearsal into v1 scope
- Redesign the READMEs and explain what can be turned on and off
- Record the load test and keep etcd on the disk of PostgreSQL
- Record that the certificate check asks the services, and which hosts an alert address may name
- Mark the blocks that delete data or grant access
- Mark the block that removes old backups
- Mark the remaining blocks and record the limits' exceptions
- Plan the health, backup and handover menus
- Plan the upgrade of five sample databases
- Plan the extension menu and pgvector
- Plan extensions in the update and upgrade tests

### Features

- Erişim kurallarını deneyen betik
- Add a lab script that proves failover loses no data
- Log slow queries and load pg_stat_statements from the first setup
- Let HAProxy be turned off from .env
- Add PgBouncer, which can be turned off from .env
- Restore the cluster to a chosen moment or from the repository alone
- Replace dead machines, also when only one is left
- Go back to an old image without a build, and stop an update when etcd lacks a member
- Accept extensions only with an exact version
- Find what would stop a PostgreSQL 14 to 18 upgrade
- Rehearse the PostgreSQL 14 to 16 to 18 upgrade and find indexes to rebuild
- Tell a person when the cluster needs one
- Give each application its own roles and let quiet connections live
- Restore the last backup once a month and tell when that fails
- Keep snapshots of the backup that a node cannot delete
- Keep the certificate alert until the services present the new one
- Replace the CA node by node without an outage
- Change the passwords and the backup cipher without an outage
- Stop a node update when the monitor does not keep running
- Fail the lint on a docker exec that reads the caller's input
- Open the operation scripts from one menu
- Show the state of the cluster in the menu
- Add a health menu with a full check and a test alert
- Show logs, connections and backups in the health menu
- Take a backup and run a restore drill from the health menu
- Hand the primary over from the menu
- Create the database and roles of an application from the menu
- List, install and update extensions from the menu
- Find the package of an extension from the menu and include pgvector
- Upgrade five sample databases from 14 to 18 from the menu

### Fixes

- Sır betiği CA'yı korur, lab'da üç düğüm açılır
- Close the gaps found in the phase 1 review
- Start the first backup within two minutes on a new cluster
- Keep archiving when a stale WAL segment is left after a failover
- Lose no WAL when the primary changes while archiving is behind
- Refuse an empty backup repository on a cluster that has archived before
- Keep the clean backups when full backups are damaged
- Let the database start after a reboot that follows a certificate renewal
- Let the certificate check close its connections without an error in the log
- Check HAProxy's health without a connection to the primary
- Report a failed statement whose error message starts with a line break
- Keep a blocker whose error message imitates what the upgrade check passes over
- Keep a name with an invalid byte from carrying a control sequence to the terminal
- Let create-app.sql run again while the application holds a temporary table
- Keep the heartbeat address of the snapshots out of the process list
- Do not take an answer typed before the question
- Stop when the primary comes back to this node during a handover
- Ask before the sample databases are deleted without the menu

### Maintenance

- Project skeleton
- Yerel geliştirme dosyaları git takibinden çıkar
- Rename the image folder to docker

### Refactoring

- Ask every confirmation through one shared function

### Tests

- Fail when a password can reach PostgreSQL's log
- Leave no core dumps behind
- Tell a busy machine from a real failure in the upgrade tests
- Hold the reader's creation open so that a Ctrl-C always lands in it
- Split the three test functions over the length limit
- Try one list of hostile names and messages everywhere in the upgrade check


