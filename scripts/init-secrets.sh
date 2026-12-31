#!/usr/bin/env bash
# Creates .env (random secrets), the CA and one certificate per node. Existing files are kept.
# Usage: scripts/init-secrets.sh [extra env file, e.g. lab/common.env]
set -euo pipefail
# A core dump would hold the passwords.
ulimit -c 0
cd "$(dirname "$0")/.."
umask 077

[ -f .env ] || cp .env.example .env
chmod 600 .env
for name in POSTGRES_PASSWORD REPLICATION_PASSWORD REWIND_PASSWORD PATRONI_API_PASSWORD BACKUP_CIPHER_PASS PGBOUNCER_PASSWORD; do
  # An .env from before a secret was introduced has no line for it.
  grep -q "^$name=" .env || printf '\n%s=\n' "$name" >> .env
  # On standard input: an argument would show in the process list.
  sed -i -f - .env <<< "s/^$name=\$/$name=$(openssl rand -hex 32)/"
done
set -a
# shellcheck disable=SC1091
. ./.env
# shellcheck disable=SC1090
[ $# -eq 0 ] || . "./$1"
set +a

mkdir -p certs
chmod 755 certs
# ca.key is moved away after setup, so ca.crt decides: a new CA would break trust in every existing certificate.
if [ ! -f certs/ca.crt ]; then
  for old in certs/ca.key certs/node1 certs/node2 certs/node3; do
    [ ! -e "$old" ] || { echo "$old exists but certs/ca.crt is missing. Copy ca.crt from a node. For a new CA on purpose: docs/OPERASYON.md. Delete ca.key only if the first setup never finished." >&2; exit 1; }
  done
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes -days 3650 \
    -subj "/CN=psql-cluster CA" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -keyout certs/ca.key -out certs/ca.crt
  chmod 644 certs/ca.crt
fi

# Every certificate carries all node names and addresses: through HAProxy a client that dials node2 may reach node1.
san="DNS:node1,DNS:node2,DNS:node3,IP:$NODE1_IP,IP:$NODE2_IP,IP:$NODE3_IP${CERT_EXTRA_SAN:+,$CERT_EXTRA_SAN}"
for node in node1 node2 node3; do
  [ ! -d "certs/$node" ] || continue
  [ -f certs/ca.key ] || { echo "certs/ca.key is needed to issue a certificate for $node. Bring it back first." >&2; exit 1; }
  # Renamed only when complete: an existing directory is taken as done.
  mkdir -p "certs/$node.new"
  # etcd uses one certificate as server and as client, so both usages are needed.
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 825 \
    -CA certs/ca.crt -CAkey certs/ca.key -subj "/CN=$node" \
    -addext "basicConstraints=critical,CA:FALSE" -addext "keyUsage=critical,digitalSignature" \
    -addext "extendedKeyUsage=serverAuth,clientAuth" -addext "subjectAltName=$san" \
    -keyout "certs/$node.new/node.key" -out "certs/$node.new/node.crt"
  mv "certs/$node.new" "certs/$node"
done

# uid 999 is postgres in the image; it refuses a key owned by anybody else.
own=(/work/certs/node1 /work/certs/node2 /work/certs/node3)
case $BACKUP_DIR in ./*) mkdir -p "$BACKUP_DIR"; own+=("/work/$BACKUP_DIR") ;; esac
docker run --rm --network none --user 0 --entrypoint chown -v "$PWD:/work" postgres:18.7-trixie -R 999:999 "${own[@]}"

echo "Done. Move certs/ca.key off this machine and store a copy of .env outside the cluster."
