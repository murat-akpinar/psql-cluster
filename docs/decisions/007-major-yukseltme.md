# 007 - Major yükseltme denemesi v1 kapsamında

_Date: 2026-12-31 · Status: accepted_

## Context
`docs/PROJECT.md` major yükseltmeyi "kesinti ve ayrı prova ister" diye v1 dışında tutuyordu. PostgreSQL 14'ten 18'e geçişin denenmesi ve sorun çıkaracak tablo ve veritabanlarının önceden bulunması istendi.

## Decision
v1'e salt okunur bir ön kontrol ve geçici konteynerlerde 14 → 16 → 18 `pg_upgrade` denemesi girer; ikisi de `scripts/update/` altında durur.

## Rationale
Yükseltmeyi durduran nesneler kesinti başlamadan bulunur. Deneme çalışan kümeye ve gerçek veriye dokunmaz.

## Alternatives
- 14'ten 18'e doğrudan — `pg_upgrade` destekliyor (9.2 ve sonrası) ve daha kısa; 16 durağı istendiği için denenir, zorunlu değildir.
- Mantıksal replikasyon — kesintisi kısa, ama DDL ve sequence değerlerini taşımaz; bu deneme için fazla.
- Yalnızca `pg_upgrade --check` — iki sürümün de aynı makinede kurulu olmasını ister ve kesintiye yakın çalıştırılır; ön kontrolü doğrulamak için kullanılır.

## Consequences
Gerçek bir PG14 verisini çalışan Patroni kümesine taşımak hâlâ kapsam dışıdır; kesinti ve yedek planı ister, ayrı karardır. `scripts/update-node.sh` minor sürümler için kalır.
