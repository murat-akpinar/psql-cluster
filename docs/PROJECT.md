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
- Major yükseltme denemesi — works when: ön kontrol, PG14'te sorun çıkaracak nesneleri veritabanı ve tablo adıyla listeler; geçici konteynerlerde 14 → 16 → 18 geçişinde hiçbir satır kaybolmaz

## Out of v1 (deliberately not done)
- Gerçek veriyi çalışan kümede major yükseltmek — kesinti ve yedek planı ister; v1'de yalnızca denemesi var (007)
- Sanal IP (keepalived) — istemci üç adres verebiliyorsa gerekmez
- Watchdog — strict senkron replikasyon onaylanan yazmayı onsuz da koruyor (015)

## Trust and threats
- Who can reach it: iç ağdaki istemciler; internete açık değil
- Trusted / not trusted: düğümler birbirine sertifikayla güvenir, istemciler güvenilmez
- Worst outcome to prevent: onaylanmış verinin kaybı; açılamayan yedek

## Components
| Component | Role | Stack |
|---|---|---|
| db | veritabanı, devralma | PostgreSQL 18.7, Patroni 4.1.6 |
| etcd | lider kilidi | etcd 3.6.18 |
| haproxy | istemciyi doğru düğüme yollar, isteğe bağlı | HAProxy 3.4.11 |
| pgbouncer | bağlantı havuzu, isteğe bağlı | PgBouncer 1.26.2 |
| backup | yedek zamanlama | pgBackRest 2.60.2, Python |
| drill | aylık geri yükleme tatbikatı | pgBackRest, pg_amcheck, Python |
| monitor | uyarı: ntfy ve nabız | Python |

## Decisions
- [001-topoloji.md](decisions/001-topoloji.md) — üç makine, tek compose dosyası, host ağı
- [002-veri-kaybi.md](decisions/002-veri-kaybi.md) — strict senkron replikasyon; replika yoksa yazma durur
- [003-surumler.md](decisions/003-surumler.md) — sabit sürümler, tek imaj
- [004-yedek.md](decisions/004-yedek.md) — pgBackRest, ayrı makinede depo
- [005-pgbouncer.md](decisions/005-pgbouncer.md) — her düğümde PgBouncer, `.env`'den kapatılır
- [006-haproxy-istege-bagli.md](decisions/006-haproxy-istege-bagli.md) — HAProxy varsayılan açık, load balancer'ı olan `.env`'den kapatır
- [007-major-yukseltme.md](decisions/007-major-yukseltme.md) — PG14 → 16 → 18 yalnızca geçici konteynerlerde denenir, önce salt okunur ön kontrol
- [008-log-kisisel-veri.md](decisions/008-log-kisisel-veri.md) — hata log'u `terse`; sorguya gömülü değerler kabul edilen risk
- [009-imaj-taramasi.md](decisions/009-imaj-taramasi.md) — düzeltmesi olmayan açıklar kapıyı durdurmaz, istisnalar burada
- [010-wal-replikada-bekler.md](decisions/010-wal-replikada-bekler.md) — `archive_mode=always`; WAL arşive girene kadar üç düğümde de durur
- [011-izleme.md](decisions/011-izleme.md) — her düğümde `monitor` servisi; uyarı ntfy'ye, nabız dışarıdaki bir servise
- [012-uygulama-erisimi.md](decisions/012-uygulama-erisimi.md) — uygulama başına sahip ve kullanıcı rolü; veritabanları herkese kapalı; HAProxy boşta 24 saat bekler
- [013-tatbikat.md](decisions/013-tatbikat.md) — `drill` servisi ayda bir son yedeği asenkron replikada geri yükler ve denetler
- [014-silinemeyen-yedek.md](decisions/014-silinemeyen-yedek.md) — yedek diskinin makinesi depodan düğümlerin silemediği snapshot alır
- [015-watchdog.md](decisions/015-watchdog.md) — watchdog yok; donan ya da ağı kopan primary üç sanal makinede denendi
- [016-etcd-diski.md](decisions/016-etcd-diski.md) — etcd PostgreSQL ile aynı diskte; bir saatlik yükte lider değişmedi
- [017-sertifika-denetimi.md](decisions/017-sertifika-denetimi.md) — monitor, sertifikada dosyaya ek olarak servislerin sunduğuna da bakar
- [018-fonksiyon-siniri.md](decisions/018-fonksiyon-siniri.md) — tek SQL sorgusu olan fonksiyon ve varsayılan değerli test yardımcısı uzunluk ve parametre sınırından muaf
