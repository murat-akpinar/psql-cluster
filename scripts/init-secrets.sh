#!/usr/bin/env bash
# Creates .env (random secrets), the CA and one certificate per node. Existing files are kept.
# Usage: scripts/init-secrets.sh [extra env file, e.g. lab/common.env]
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077

[ -f .env ] || cp .env.example .env
for name in POSTGRES_PASSWORD REPLICATION_PASSWORD REWIND_PASSWORD PATRONI_API_PASSWORD BACKUP_CIPHER_PASS; do
  sed -i "s/^$name=\$/$name=$(openssl rand -hex 32)/" .env
done
set -a
# shellcheck disable=SC1091
. ./.env
# shellcheck disable=SC1090
[ $# -eq 0 ] || . "./$1"
set +a

mkdir -p certs
chmod 755 certs
if [ ! -f certs/ca.key ]; then
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes -days 3650 \
    -subj "/CN=psql-cluster CA" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -keyout certs/ca.key -out certs/ca.crt
  chmod 644 certs/ca.crt
fi

# Every certificate carries all node addresses: through HAProxy a client that dials node2 may reach node1.
san="IP:$NODE1_IP,IP:$NODE2_IP,IP:$NODE3_IP${CERT_EXTRA_SAN:+,$CERT_EXTRA_SAN}"
for node in node1 node2 node3; do
  [ ! -d "certs/$node" ] || continue
  mkdir "certs/$node"
  # etcd uses one certificate as server and as client, so both usages are needed.
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 825 \
    -CA certs/ca.crt -CAkey certs/ca.key -subj "/CN=$node" \
    -addext "basicConstraints=critical,CA:FALSE" -addext "keyUsage=critical,digitalSignature" \
    -addext "extendedKeyUsage=serverAuth,clientAuth" -addext "subjectAltName=$san" \
    -keyout "certs/$node/node.key" -out "certs/$node/node.crt"
done

# uid 999 is postgres in the image; it refuses a key owned by anybody else.
own=(/work/certs/node1 /work/certs/node2 /work/certs/node3)
case $BACKUP_DIR in ./*) mkdir -p "$BACKUP_DIR"; own+=("/work/$BACKUP_DIR") ;; esac
docker run --rm --network none --user 0 --entrypoint chown -v "$PWD:/work" postgres:18.7-trixie -R 999:999 "${own[@]}"

echo "Done. Move certs/ca.key off this machine and store a copy of .env outside the cluster."
