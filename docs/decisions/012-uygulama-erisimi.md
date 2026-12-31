# 012 - Uygulamanın erişimi: iki rol, kapalı veritabanı, uzun boşta bekleme

_Date: 2026-12-31 · Status: accepted_

## Context
Belge uygulamaya, tablolarının da sahibi olan tek bir rol açtırıyordu: ele geçirilen ya da hatalı bir uygulama tablo silebilirdi. PostgreSQL her rolün her veritabanına bağlanmasına izin verir. HAProxy 30 dakika sessiz kalan bağlantıyı kesiyordu; uzun sorgu ve boştaki havuz bağlantısı buna takılırdı.

## Decision
- `scripts/create-app.sql` her uygulamaya bir veritabanı, tabloların sahibi `NAME_owner` ve yalnızca satır okuyup yazan `NAME` rolünü açar. `NAME`'in bağlantı sınırı 60'tır.
- Yeni veritabanının, `postgres`'in ve `template1`'in bağlanma izni herkesten (`PUBLIC`) kaldırılır; `pgbouncer` ve `rewind` açıkça izinlidir.
- HAProxy'de `timeout client/server` 24 saattir; ölen istemciyi TCP keepalive 10 dakikada bulur. Bir tarafı kapanmış bağlantı 30 saniyede bırakılır.

## Rationale
Yetki veritabanında durur; uygulama hangi porttan gelirse gelsin aynıdır. SQL dosyası sır taşımaz ve tekrar çalıştırılabilir. 30 dakikalık sürenin tek yararı ölen istemciyi bulmaktı; keepalive bunu çalışan bağlantıyı kesmeden yapar.

## Alternatives
- Yalnızca belgede SQL — her uygulamada elle uyarlanır, atlanan satır fark edilmez.
- `postgres` veritabanını açık bırakmak — uygulama rolü oraya bağlanabilir.
- 30 dakikayı belgelemek — her uygulamanın havuz ayarına bağlı kalır.

## Consequences
- Migration `NAME_owner` ile çalışır; tabloyu `postgres` açarsa uygulama ona erişemez.
- `postgres` veritabanına bağlanan başka roller `GRANT CONNECT` ister.
- Betik dışında açılan her veritabanı herkese açıktır; betik adlarını yazar, onlara dokunmaz.
- PgBouncer'ın havuzu büyütülürse rolün sınırı da büyütülmeli.
