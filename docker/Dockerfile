# All versions live here. Changing one: bump the tag in compose.yaml too, then run
# scripts/update-node.sh on every node (docs/OPERASYON.md).
FROM gcr.io/etcd-development/etcd:v3.6.18 AS etcd

FROM postgres:18.7-trixie
# Space separated PGDG packages with their exact version, found with scripts/cluster.sh, choice e, then 4.
# Must be the same on every node: a promoted replica without the library is broken.
ARG EXTENSIONS="postgresql-18-pgvector=1.0.0-1.pgdg13+1"
# EXTENSIONS is unquoted on purpose: it is a word list. The server is named again so that no extension can upgrade it.
# gosu is only for a start as root, which never happens here.
RUN for extension in ${EXTENSIONS}; do \
      case "${extension#*=}" in "$extension"|""|*[!A-Za-z0-9.+:~-]*) \
        echo "EXTENSIONS: $extension has no exact version (docs/OPERASYON.md)" >&2; exit 1 ;; \
      esac; \
    done \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      "patroni=4.1.6-*" python3-etcd "pgbackrest=2.60.2-*" "pgbouncer=1.26.2-*" ca-certificates \
 && allowed=$(dpkg-query -W -f '${Package}=${Version}\n'; printf '%s\n' ${EXTENSIONS}) \
 && apt-get install -y --no-install-recommends "postgresql-$PG_MAJOR=$PG_VERSION" ${EXTENSIONS} \
 && installed=$(dpkg-query -W -f '${Package}=${Version}\n') \
 && if printf '%s\n' "$installed" | grep -F .pgdg | grep -vxF -e "$allowed" >&2; then \
      echo "EXTENSIONS: the PGDG packages above came along without a fixed version (docs/OPERASYON.md)" >&2; exit 1; \
    fi \
 && rm -rf /var/lib/apt/lists/* /usr/local/bin/gosu \
 && install -d -o postgres -g postgres -m 0700 /var/lib/etcd
COPY --from=etcd /usr/local/bin/etcd /usr/local/bin/etcdctl /usr/local/bin/etcdutl /usr/local/bin/
COPY patroni.yml.tmpl /etc/patroni/patroni.yml.tmpl
COPY pgbouncer.ini.tmpl pgbouncer-role.sql /etc/pgbouncer/
COPY --chmod=0755 entrypoint.sh cluster.py drill.py monitor.py /usr/local/bin/
USER postgres
# The base image sets SIGINT, which is for a bare postgres; Patroni shuts down on SIGTERM.
STOPSIGNAL SIGTERM
ENTRYPOINT []
CMD ["entrypoint.sh"]
