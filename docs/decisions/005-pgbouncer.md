# 005 - Bağlantı havuzu: PgBouncer, kapatılabilir

_Date: 2026-12-31 · Status: accepted_

## Context
PostgreSQL her bağlantıya ayrı süreç açar ve küme 200 bağlantıya ayarlı. Kaç uygulamanın bağlanacağı belli değil. PgBouncer önce v1 dışındaydı; kullanıcı baştan gelmesini, istemeyenin kapatabilmesini istedi.

## Decision
Her düğümde PgBouncer 1.26.2, `transaction` modunda, `NODE_IP:6432`'yi dinler ve aynı düğümdeki HAProxy'nin 5000 portundan primary'ye gider. Compose profilidir: `.env`'de `COMPOSE_PROFILES=pgbouncer` varsayılan açık, boş bırakılınca servis hiç başlamaz.

## Rationale
HAProxy primary'yi zaten bulur; PgBouncer'ın devralmayı bilmesi gerekmez. Profil, `compose.yaml`'da satır kapatmaktan iyidir: dosya üç makinede ve git'te aynı kalır. Paket PGDG'de var, mevcut imaja girer.

## Alternatives
- `compose.yaml`'da açıklama satırı — her makinede dosya farklılaşır, güncellemede çakışır.
- Hiç koymamak — her istekte bağlantı açan uygulamalar 200 sınırını doldurabilir.
- `session` modu — uyumluluğu tam, ama boşta duran istemci bağlantıyı tutar; kazancı az.

## Consequences
5000 portu açık kalır: migration, `pg_dump`, `LISTEN/NOTIFY`, oturum düzeyinde `SET` ve advisory lock isteyenler oradan bağlanır. TLS PgBouncer'da açılıp yeniden kurulur; düğüm sertifikası kullanılır. Parola sorgusu için yetkisi dar bir rol ve yeni bir sır gerekir. Üç düğümün havuzları toplanır; toplam `max_connections`'ın altında kalmalı.
