#!/usr/bin/env bash
# Proves on the running cluster that TLS and the access rules refuse what they must. Run it on the primary's node.
# Creates the role and database "access_check" and drops them at the end.
set -euo pipefail
# A core dump would hold the passwords.
ulimit -c 0

ROLE=access_check
CA=/certs/ca.crt
# For the statement that carries a password: no log setting of the cluster may write it to the log.
NO_STATEMENT_LOG='-c log_statement=none -c log_min_duration_statement=-1 -c log_min_duration_sample=-1 -c log_transaction_sample_rate=0 -c log_min_error_statement=panic'
# A firewall between the nodes may drop or reject instead of refusing.
closed='Connection refused|timeout expired|No route to host'
# Seconds. With the connect_timeout of the last try the wait ends within 30.
REPLAY_WAIT=24
failed=0

# statement_timeout does not cover the wait for a synchronous standby at commit.
query() { timeout 30 psql -X "$@"; }

# Each refusal is matched by its reason: a node that is down also "refuses".
expect() {
  local name=$1 pattern=$2 actual=$3
  if [[ $actual =~ $pattern ]]; then
    echo "ok    $name"
  else
    echo "FAIL  $name: expected /$pattern/, got: $actual"
    failed=1
  fi
}

sql() { PGPASSWORD=$1 cleaned query "sslrootcert=$CA connect_timeout=5 $2" -Atqc "$3" || true; }

admin() { query -U postgres -qc "$1"; }

# Prints the HTTP status, or the connection error. The password is always sent, so the certificate can be tested alone.
request() {
  cleaned python3 -c '
import base64, http.client, os, ssl, sys
host, port, method, path, *cert = sys.argv[1:]
context = ssl.create_default_context(cafile="/certs/ca.crt")
if cert:
    context.load_cert_chain(*cert)
login = "{PATRONI_RESTAPI_USERNAME}:{PATRONI_RESTAPI_PASSWORD}".format_map(os.environ)
try:
    connection = http.client.HTTPSConnection(host, int(port), context=context, timeout=5)
    connection.request(method, path, headers={"Authorization": "Basic " + base64.b64encode(login.encode()).decode()})
    print(connection.getresponse().status)
except OSError as error:
    print(error)
' "$@"
}

# --- START FEATURE: drop-access-check ---
# Irreversible, on a running cluster: main arms each drop only after this run created the thing itself.
drop_role() { admin "DROP ROLE $ROLE"; }

drop_all() {
  admin "DROP DATABASE $ROLE WITH (FORCE)"
  drop_role
}
# --- END FEATURE: drop-access-check ---

# The role was created a moment ago, so the write also shows that a new role needs no PgBouncer change.
check_pooler() {
  local ip=$1 user
  local login="host=$ip port=6432 dbname=$ROLE user=$ROLE"
  expect "$ip:6432 without TLS" 'SSL required' "$(sql unused "$login sslmode=disable" 'SELECT 1')"
  expect "$ip:6432 wrong password" 'authentication failed' "$(sql wrong "$login sslmode=verify-full" 'SELECT 1')"
  expect "$ip:6432 superuser" 'no such user' \
    "$(sql "$PATRONI_SUPERUSER_PASSWORD" "host=$ip port=6432 dbname=postgres user=postgres sslmode=verify-full" 'SELECT 1')"
  for user in replicator rewind; do
    expect "$ip:6432 $user" 'no such user' \
      "$(sql unused "host=$ip port=6432 dbname=postgres user=$user sslmode=verify-full" 'SELECT 1')"
  done
  expect "$ip:6432 write with verify-full" "^pooled $ip\$" \
    "$(sql "$password" "$login sslmode=verify-full" "INSERT INTO written VALUES ('pooled $ip') RETURNING node")"
}

check_node() {
  local ip=$1 port user primary=503 replica=200
  local login="host=$ip dbname=$ROLE user=$ROLE"
  local no_tls='no pg_hba.conf entry .*no encryption'
  for port in "${client_ports[@]}"; do
    expect "$ip:$port without TLS" "$no_tls" \
      "$(sql "$password" "$login port=$port sslmode=disable" 'SELECT 1')"
    expect "$ip:$port superuser" 'pg_hba.conf rejects connection .*user "postgres"' \
      "$(sql "$PATRONI_SUPERUSER_PASSWORD" "host=$ip port=$port dbname=postgres user=postgres sslmode=verify-full" 'SELECT 1')"
    expect "$ip:$port wrong password" 'password authentication failed' \
      "$(sql wrong "$login port=$port sslmode=verify-full" 'SELECT 1')"
    # A dummy password: the refusal comes before it is asked for, and a real one must not travel without TLS.
    for user in "postgres dbname=postgres" "replicator replication=true"; do
      expect "$ip:$port ${user%% *} without TLS" "$no_tls" \
        "$(sql unused "host=$ip port=$port user=$user sslmode=disable" 'SELECT 1')"
    done
  done
  if [ "$WITH_HAPROXY" = on ]; then
    expect "$ip:5000 write with verify-full" "^$ip\$" \
      "$(sql "$password" "$login port=5000 sslmode=verify-full" "INSERT INTO written VALUES ('$ip') RETURNING node")"
  else
    # Compose leaves a running HAProxy alone when its profile is removed, and it would hide client addresses from pg_hba.
    for port in 5000 5001; do
      expect "$ip:$port closed (if not: docker compose rm -sf haproxy)" "$closed" \
        "$(sql unused "host=$ip port=$port dbname=postgres user=postgres sslmode=verify-full" 'SELECT 1')"
    done
  fi
  if [ "$WITH_PGBOUNCER" = on ]; then
    check_pooler "$ip"
  else
    expect "$ip:6432 closed (if not: docker compose rm -sf pgbouncer)" "$closed" \
      "$(sql unused "host=$ip port=6432 dbname=postgres user=postgres sslmode=verify-full" 'SELECT 1')"
  fi
  # A load balancer in place of HAProxy finds the primary by these two.
  if [ "$ip" = "$NODE_IP" ]; then primary=200 replica=503; fi
  expect "$ip:8008/primary" "^$primary\$" "$(request "$ip" 8008 GET /primary)"
  expect "$ip:8008/replica" "^$replica\$" "$(request "$ip" 8008 GET /replica)"
  for port in 2379 2380; do
    expect "$ip:$port etcd without certificate" 'certificate required' "$(request "$ip" "$port" GET /version)"
    expect "$ip:$port etcd with certificate" '^200$' \
      "$(request "$ip" "$port" GET /version /certs/node/node.crt /certs/node/node.key)"
  done
  expect "$ip:8008 Patroni POST without certificate" '^403$' "$(request "$ip" 8008 POST /reload)"
  expect "$ip:8008 Patroni POST with a wrong password" '^401$' \
    "$(PATRONI_RESTAPI_PASSWORD=wrong request "$ip" 8008 POST /reload /certs/node/node.crt /certs/node/node.key)"
}

# libpq tries the next host when one is unreachable, but not when a replica answers that the database does not exist.
# Only the last line counts: a node may send a warning first, as about another glibc.
wait_for_replicas() {
  local deadline=$((SECONDS + REPLAY_WAIT)) node ip_name ip answer
  for node in 1 2 3; do
    ip_name=NODE${node}_IP
    ip=${!ip_name}
    until answer=$(sql "$password" "host=$ip port=5432 dbname=$ROLE user=$ROLE sslmode=verify-full" 'SELECT count(*) FROM written'); [ "${answer##*$'\n'}" = 0 ]; do
      if [ "$SECONDS" -ge "$deadline" ]; then
        echo "node$node ($ip) did not show the new database in time, so no access rule was tried. Its last answer: $answer" >&2
        return 1
      fi
      sleep 0.5
    done
  done
}

main() {
  [ "$(cluster.py role)" = leader ] || { echo "This node is not the primary. Run it on the primary's node." >&2; exit 1; }
  # Without a synchronous standby every write below would wait.
  cleaned cluster.py healthy >&2
  password=$(openssl rand -hex 32)
  # On standard input: an argument would show in the process list.
  PGOPTIONS=$NO_STATEMENT_LOG query -U postgres -q -v ON_ERROR_STOP=1 <<< "CREATE ROLE $ROLE LOGIN PASSWORD '$password'"
  # In two steps: a database of this name that somebody else created must survive.
  trap drop_role EXIT
  admin "CREATE DATABASE $ROLE OWNER $ROLE"
  trap drop_all EXIT
  PGPASSWORD=$password query "host=$NODE_IP dbname=$ROLE user=$ROLE sslmode=verify-full sslrootcert=$CA" \
    -qc 'CREATE TABLE written (node text)'
  wait_for_replicas
  client_ports=(5432)
  if [ "$WITH_HAPROXY" = on ]; then
    client_ports+=(5000 5001)
  else
    echo "skip  access rules on 5000 and 5001: haproxy is not in COMPOSE_PROFILES"
  fi
  if [ "$WITH_PGBOUNCER" = off ]; then echo "skip  access rules on 6432: pgbouncer is not in COMPOSE_PROFILES"; fi
  expect "5432 write with target_session_attrs" '^direct$' \
    "$(sql "$password" "host=$NODE1_IP,$NODE2_IP,$NODE3_IP port=5432 dbname=$ROLE user=$ROLE target_session_attrs=read-write sslmode=verify-full" \
      "INSERT INTO written VALUES ('direct') RETURNING node")"
  local ip
  for ip in "$NODE1_IP" "$NODE2_IP" "$NODE3_IP"; do check_node "$ip"; done
  [ "$failed" -eq 0 ] || { echo "Access rules are NOT as expected." >&2; exit 1; }
  echo "All access rules hold."
}

# On the host the script sends itself into the db container: the node key and the passwords are only readable there.
if [ -n "${PATRONICTL_CONFIG_FILE:-}" ]; then
  main
else
  cd "$(dirname "$0")/.."
  # From the settings, not from an open port: a service that should run but is down must fail the check.
  services=$(docker compose config --services)
  enabled() { if grep -qx "$1" <<< "$services"; then echo on; else echo off; fi; }
  exec docker compose exec -T -e WITH_HAPROXY="$(enabled haproxy)" -e WITH_PGBOUNCER="$(enabled pgbouncer)" db bash -s < <(cat scripts/cleaned.sh scripts/check-access.sh)
fi
