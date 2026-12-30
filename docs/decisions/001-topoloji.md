# 001 - Topoloji ve ağ

_Date: 2026-12-31 · Status: accepted_

## Context
Tek makinenin kaybı veriyi ve servisi götürmemeli. Docker Compose tek host'u yönetir.

## Decision
Üç makine; her birinde aynı `compose.yaml` (etcd, Patroni + PostgreSQL, HAProxy, yedek). Host ağı kullanılır ve her servis yalnızca `NODE_IP`'yi dinler.

## Rationale
etcd çoğunluk ister; üç düğüm birinin kaybını karşılar. Host ağında adresler gerçektir: `pg_hba` kaynağı doğru görür ve güvenlik duvarı kuralları işler (Docker'ın açtığı portlar ufw'yi atlar). Aynı dosya lab'da `127.0.0.11-13` ile tek makinede de çalışır, ayrı bir test dosyası gerekmez.

## Alternatives
- Tek host'ta üç container — makine gidince hepsi gider.
- Docker Swarm ya da Kubernetes — istenen Compose; yönetilecek parça artar.
- Köprü ağı ve `ports:` — NAT, adres karmaşası, güvenlik duvarının atlanması.

## Consequences
Yalnızca Linux. Host'ta güvenlik duvarı şart. İki makine birden giderse yazma durur. İstemciler üç adresi bilmeli; sanal IP (keepalived) gerekirse ayrı karar.
