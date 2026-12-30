---
paths:
  - "**/Dockerfile*"
  - "**/compose*.y*ml"
  - "**/*.cfg"
  - "**/*.tmpl"
---

# Docker

- Versions are pinned to the patch level; `latest` is not used. A version changes in `image/Dockerfile` and the image tag in `compose.yaml` changes with it, so the old image stays for a rollback.
- Host network, on purpose (`docs/decisions/001`): every service binds to `NODE_IP`, never to `0.0.0.0`.
- Containers run as a non-root user with a read-only root filesystem, no capabilities and `no-new-privileges`.
- Every service has a healthcheck. `db` does not wait for a healthy etcd: etcd needs two nodes, the first one starts alone.
- PID 1 must handle SIGTERM, or the service sets `init: true`.
- A new variable goes into `.env.example` with a description, never with a secret value.
- `docker compose config` prints secrets; use `--quiet`.
