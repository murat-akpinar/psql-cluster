# Project

## Goal
Docker Compose ile üç makinede çalışan, veri kaybetmeyen PostgreSQL kümesi: otomatik devralma (Patroni), güvenli güncelleme, denenmiş yedek.

Type: service, scripts

## v1 scope
- Küme kurulumu — works when: üç düğüm `patronictl list`'te görünür; biri Leader, biri Sync Standby, ikisi de `streaming`
- Otomatik devralma — works when: primary kapatılınca başka düğüm terfi eder ve onaylanmış hiçbir satır eksik değildir
- Minor güncelleme — works when: üç düğüm sırayla güncellenir, onaylanmış yazmalar kaybolmaz
- Yedek ve geri yükleme — works when: yedekten seçilen bir ana dönülür ve veriler o andaki gibidir
- Eklenti ekleme — works when: `CREATE EXTENSION` primary'de çalışır, terfi eden replikada da kullanılır
- Bağlantı havuzu (kapatılabilir) — works when: 6432 portundan 500 istemci bağlanır, PostgreSQL'de bağlantı sınırı aşılmaz; profil kapalıyken küme aynı çalışır
- HAProxy kapatılabilir — works when: profil kapalıyken küme sağlıklıdır ve istemci HAProxy'siz primary'ye yazar

## Out of v1 (deliberately not done)
- Major sürüm yükseltme — kesinti ve ayrı prova ister
- Sanal IP (keepalived) — istemci üç adres verebiliyorsa gerekmez
- Watchdog — makineye özel; üretim öncesi değerlendirilir

## Trust and threats
- Who can reach it: iç ağdaki istemciler; internete açık değil
- Trusted / not trusted: düğümler birbirine sertifikayla güvenir, istemciler güvenilmez
- Worst outcome to prevent: onaylanmış verinin kaybı; açılamayan yedek

## Components
| Component | Role | Stack |
|---|---|---|
| db | veritabanı, devralma | PostgreSQL 18.7, Patroni 4.1.6 |
| etcd | lider kilidi | etcd 3.6.18 |
| haproxy | istemciyi doğru düğüme yollar, isteğe bağlı (planlandı) | HAProxy 3.4.11 |
| pgbouncer | bağlantı havuzu, isteğe bağlı (planlandı) | PgBouncer 1.26.2 |
| backup | yedek zamanlama | pgBackRest 2.60.2, Python |

## Decisions
- 001-topoloji.md — üç makine, tek compose dosyası, host ağı
- 002-veri-kaybi.md — strict senkron replikasyon; replika yoksa yazma durur
- 003-surumler.md — sabit sürümler, tek imaj
- 004-yedek.md — pgBackRest, ayrı makinede depo
- 005-pgbouncer.md — her düğümde PgBouncer, `.env`'den kapatılır
- 006-haproxy-istege-bagli.md — HAProxy varsayılan açık, load balancer'ı olan `.env`'den kapatır
