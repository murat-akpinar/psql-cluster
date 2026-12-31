# 006 - HAProxy isteğe bağlı

_Date: 2026-12-31 · Status: accepted_

## Context
Kurulacak yerde bir load balancer zaten olabilir. HAProxy'nin tek işi istemciyi o anki primary'ye yollamak; bunu yapabilen bir LB varken ikinci bir katman gereksizdir. Kullanıcı kapatılabilmesini istedi.

## Decision
HAProxy bir Compose profili olur (`haproxy`). `.env.example`'da `COMPOSE_PROFILES` onu içerir, yani varsayılan açıktır; listeden çıkarılınca servis başlamaz.

## Rationale
PgBouncer ile aynı yöntem (005): `compose.yaml` üç makinede ve git'te aynı kalır. LB'si olmayan için hiçbir şey değişmez.

## Alternatives
- Her zaman açık bırakmak — çalışır, ama LB'nin arkasında fazladan durak ve fazladan açık port olur.
- HAProxy'yi tamamen çıkarmak — LB'si ve çok adresli sürücüsü olmayan kullanıcı primary'yi bulamaz.

## Consequences
- Yerine geçen LB şunları yapmalı: `5432`'ye TCP geçişi (TLS'i açmadan), `8008/primary` adresine HTTPS sağlık kontrolü, düşen düğümün açık bağlantılarını kesmek. Yalnızca portun açık olduğuna bakan bir LB yazmaları replikaya yollar.
- LB'nin adı `CERT_EXTRA_SAN`'a, düğümlere bağlandığı adres `CLIENT_CIDR`'a girer; güvenlik duvarı ona `5432` ve `8008`'i açar.
- LB de yoksa libpq istemcileri üç düğümü yazıp `target_session_attrs=read-write` kullanır.
- PgBouncer (005) HAProxy'nin 5000 portuna gider; HAProxy kapalıyken hedefi `.env`'den verilir.
- `COMPOSE_PROFILES` satırı olmayan eski bir `.env` ile HAProxy başlamaz; güncellemede satır eklenmeli.
