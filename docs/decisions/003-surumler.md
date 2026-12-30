# 003 - Sürümler ve tek imaj

_Date: 2026-12-31 · Status: accepted_

## Context
Güncel ama oturmuş sürümler ve tekrarlanabilir güncelleme gerekiyor.

## Decision
PostgreSQL 18.7, Patroni 4.1.6, etcd 3.6.18, pgBackRest 2.60.2 kendi imajımızda; HAProxy 3.4.11 resmi imajdan.

## Rationale
Resmi `postgres` imajı ve onun kullandığı PGDG paketleri yeterli. etcd aynı imajda: tek uid (999) olduğu için sertifikayı ve veri dizinini root olmadan okuyabiliyor.

## Alternatives
- PostgreSQL 19.0 ve Patroni 5.0.0 — çok yeni; ikişer düzeltme sürümünden sonra bakılır.
- Spilo — GitHub'daki son sürümü 2023.

## Consequences
PostgreSQL güncellemesi o düğümde etcd'yi de yeniden başlatır; düğüm düğüm gidildiği için sorun değil. Major yükseltme ayrı bir iş.
