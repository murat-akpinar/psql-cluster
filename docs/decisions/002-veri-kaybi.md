# 002 - Veri kaybı olmaması yazmanın durmasından önce gelir

_Date: 2026-12-31 · Status: accepted_

## Context
İstek: veri kaybı olmayacak. Patroni'nin varsayılanı asenkrondur ve kayba izin verir.

## Decision
`synchronous_mode: true` ve `synchronous_mode_strict: true`, bir senkron replika. Data checksum açık.

## Rationale
Onaylanan her commit en az iki makinede durur. Üç düğümden biri giderse diğer replika senkron olur, yazma sürer.

## Alternatives
- Strict olmadan — iki replika da yokken yazma sürer, ama o sırada primary giderse veri gider.
- `synchronous_node_count: 2` — iki makine aynı anda gitse de kayıp olmaz, ama tek replikanın durması bile yazmayı etkiler.
- `quorum` modu — gecikmeyi azaltır, kavraması daha zor; gecikme sorun olursa bakılır.

## Consequences
Her yazma ağ gidiş dönüşü kadar yavaşlar. İki replika da yoksa yazma bekler. Kalan açıklar: `docs/arastirma.md`, Veri kaybı.
