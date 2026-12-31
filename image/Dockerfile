# All versions live here. Changing one: bump the tag in compose.yaml too, then run
# scripts/update-node.sh on every node (docs/OPERASYON.md).
FROM gcr.io/etcd-development/etcd:v3.6.18 AS etcd

FROM postgres:18.7-trixie
# Space separated PGDG packages, e.g. "postgresql-18-pgvector postgresql-18-cron".
# Must be the same on every node: a promoted replica without the library is broken.
ARG EXTENSIONS=""
# EXTENSIONS is unquoted on purpose: it is a word list. gosu is only for a start as root, which never happens here.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      "patroni=4.1.6-*" python3-etcd "pgbackrest=2.60.2-*" "pgbouncer=1.26.2-*" ${EXTENSIONS} \
 && rm -rf /var/lib/apt/lists/* /usr/local/bin/gosu \
 && install -d -o postgres -g postgres -m 0700 /var/lib/etcd
COPY --from=etcd /usr/local/bin/etcd /usr/local/bin/etcdctl /usr/local/bin/etcdutl /usr/local/bin/
COPY patroni.yml.tmpl /etc/patroni/patroni.yml.tmpl
COPY pgbouncer.ini.tmpl pgbouncer-role.sql /etc/pgbouncer/
COPY --chmod=0755 entrypoint.sh cluster.py /usr/local/bin/
USER postgres
# The base image sets SIGINT, which is for a bare postgres; Patroni shuts down on SIGTERM.
STOPSIGNAL SIGTERM
ENTRYPOINT []
CMD ["entrypoint.sh"]
