# Operasyon

> "Lab", "Erişim kurallarını denemek", "Devralmayı denemek", "HAProxy'yi açıp kapatmak" (load balancer ayarları dışında), "Ayar değiştirmek", "Log ve sorgu istatistikleri" ve "Türkçe sıralama" bölümleri lab'da çalıştırıldı. Diğer adımlar **henüz çalıştırılmadı**; her biri `todo.md`'deki kutucuğunda denenip düzeltilecek.

Kısaltma: `patronictl` = `docker compose exec db patronictl`.

## Portlar

| Port | Ne | Kime açık |
|---|---|---|
| 5000 | HAProxy → primary (okuma/yazma) | istemciler |
| 5001 | HAProxy → replikalar (yalnızca okuma, biraz geriden gelebilir) | istemciler |
| 5432 | PostgreSQL | düğümler; HAProxy kapalıysa load balancer ya da istemciler |
| 8008 | Patroni REST | düğümler; HAProxy kapalıysa load balancer |
| 2379, 2380 | etcd | düğümler |

Host ağı kullanıldığı için bunları host'un güvenlik duvarı (ufw, firewalld) süzer.

## Lab: tek makinede üç düğüm

```bash
scripts/init-secrets.sh lab/common.env
for i in 1 2 3; do COMPOSE_ENV_FILES=.env,lab/common.env,lab/node$i.env docker compose up -d --build; done
```

## Üretim: üç makine

1. Bir makinede: `cp .env.example .env`, adresleri doldur, `scripts/init-secrets.sh`. `certs/` boş olmalı: betik var olan sertifikaları korur, lab'dan kalanlar üretimde çalışmaz.
2. Projeyi üç makineye kopyala. Her birine yalnızca **kendi** `certs/nodeN` dizini ve `certs/ca.crt` gider; sahiplik korunmalı (`sudo tar -p`, uid 999).
3. Her makinede `.env` içinde `NODE_NAME` ve `NODE_IP`'yi değiştir.
4. `BACKUP_DIR`'i **başka bir makineden** bağla (NFS), uid 999 yazabilsin.
5. Üçünde de saat eşitlemesi (chrony) açık olsun, sonra `docker compose up -d --build`.
6. `certs/ca.key`'i, `certs/ca.crt`'yi ve `.env` kopyasını küme dışında, güvenli bir yerde sakla. `BACKUP_CIPHER_PASS` kaybolursa yedekler **açılamaz**.

## Bağlanmak

Uygulama kullanıcısı aç (`postgres` ağdan giremez):

```bash
docker compose exec db psql -U postgres     # primary düğümde
```
```sql
CREATE ROLE uygulama LOGIN;
\password uygulama
CREATE DATABASE uygulama OWNER uygulama;
```

İstemci: `host=node1,node2,node3 port=5000 dbname=uygulama user=uygulama sslmode=verify-full sslrootcert=ca.crt`. Birden çok host desteklemeyen sürücüler için üç HAProxy'nin önüne DNS ya da sanal IP gerekir (henüz yok).

**Başka superuser açma.** `pg_hba.conf` superuser'ı yalnızca adından tanır: ağdan reddedilen tek rol `postgres`'tir, `CREATE ROLE … SUPERUSER` ile açılan bir rol ağdan girebilir.

## Erişim kurallarını denemek

Primary düğümde; kurulumdan ve erişim ayarı değiştikten sonra:

```bash
scripts/check-access.sh
```

Üç düğümde TLS'siz bağlantının, ağdan `postgres`'in, sertifikasız etcd'nin ve sertifikasız Patroni POST'un reddedildiğini, üç HAProxy'den ve doğrudan 5432'den `sslmode=verify-full` ile yazılabildiğini, `8008/primary` ve `8008/replica`'nın doğru düğümde 200 döndüğünü dener. HAProxy `COMPOSE_PROFILES`'ta yoksa 5000 ve 5001'in kurallarını atladığını yazar, yalnızca kapalı olduklarına bakar. `access_check` adlı geçici bir rol ve veritabanı açar, sonunda siler. Lab'da başına `COMPOSE_ENV_FILES=…` gelir.

- Denemeler düğüm adresinden çıkar; yalnızca ayrı bir `CLIENT_CIDR` için gevşetilmiş bir satırı göremez.
- Yarıda öldürülürse rol ve veritabanı kalabilir, sonraki çalıştırma "already exists" deyip durur. İçinde yalnızca `written` tablosu olduğunu gördükten sonra primary'de `DROP DATABASE access_check;` ve `DROP ROLE access_check;`.

## Devralmayı denemek

Yalnızca lab'da (`pg1`, `pg2`, `pg3`); primary'yi öldürür, replikaları durdurur. Önce sorar, `--yes` soruyu atlar:

```bash
scripts/check-failover.sh   # 1-1,5 dakika
```

HAProxy açık olmalı; üzerinden sürekli yazarken üç şeyi dener: primary öldürülünce onaylanan her satır yeni primary'de mi, eski primary `pg_rewind` ile replika olarak dönüyor mu, iki replika da kapalıyken yazma bekleyip biri dönünce sürüyor mu. `failover_check` adlı geçici bir rol ve veritabanı açar, sonunda siler.

- Devralma lab'da 26-34 saniye sürdü; bu sürede yazma durur. Süreyi `ttl: 30` belirler: ölen primary'nin kilidi en geç 30 saniyede düşer.
- Öldürülen konteyner kendiliğinden kalkmaz (`docker kill` elle durdurma sayılır): `docker start pgN-db-1`.
- Ctrl-C ve hata sonrası düğümleri kendisi açar, rolü ve veritabanını siler. `kill -9` ile öldürülürse kalabilirler: üç düğümde `docker start pgN-db-1`; veritabanında yalnızca `written` ve `acked` tabloları olduğunu gördükten sonra primary'de `DROP DATABASE failover_check;` ve `DROP ROLE failover_check;`.

## HAProxy'yi açıp kapatmak

`.env`'deki `COMPOSE_PROFILES` belirler, varsayılan `haproxy`. Satır üç düğümde aynı olmalı. Küme HAProxy'ye bağlı değildir, veritabanı yeniden başlamaz.

**Kapatmak.** Önce istemcileri load balancer'a ya da aşağıdaki doğrudan bağlantıya geçir: 5000 ve 5001'deki açık bağlantılar kopar. Sonra her düğümde `.env`'de `COMPOSE_PROFILES=` yap ve:

```bash
docker compose rm -sf haproxy
```

`docker compose up -d` ve `down`, listeden çıkarılan ama çalışan HAProxy'yi durdurmaz; bu komut atlanırsa eski sürümüyle çalışmaya devam eder.

**Açmak.** Her düğümde `COMPOSE_PROFILES=haproxy` yap ve `docker compose up -d haproxy`. Servis adı olmadan çalıştırılırsa, imaj ya da ayar değişmişse veritabanı da yeniden başlar.

**Eski `.env`.** `COMPOSE_PROFILES` satırı yoksa HAProxy kapalı sayılır: yeni kurulumda başlamaz, çalışıyorsa `scripts/update-node.sh` durup bunu söyler. `compose.yaml`'ın bu sürümünü alınca her düğümde bir kez:

```bash
grep -q '^COMPOSE_PROFILES=' .env || printf '\nCOMPOSE_PROFILES=haproxy\n' >> .env
```

### HAProxy yerine load balancer

| Ayar | Değer |
|---|---|
| Hedef | üç düğümün `5432`'si, TCP geçişi; TLS load balancer'da açılmaz |
| Sağlık kontrolü (yazma) | HTTPS `GET /primary`, port `8008`, beklenen 200 |
| Sağlık kontrolü (okuma) | HTTPS `GET /replica?lag=16MB`, port `8008`, beklenen 200 |
| Kontrol sertifikası | `certs/ca.crt` ile doğrulanır; istemci sertifikası ve parola gerekmez |
| Sıklık | 3 saniyede bir, 2 hatada düşür, 2 başarıda geri al |
| Düğüm düşünce | açık bağlantılarını kes |
| Boşta bekleme süresi | 30 dakika |

- **Yalnızca portun açık olduğuna bakan kontrol yetmez:** replikaların da 5432'si açıktır, yazmalar oraya gider.
- Load balancer'ın düğümlere bağlandığı adres `CLIENT_CIDR` içinde olmalı; aralığı gerekenden geniş tutma. Güvenlik duvarında `5432` ve `8008` düğümlere açık kalır, ek olarak yalnızca o adrese açılır; düğümlere kapanırsa replikasyon ve yazmalar durur.
- **İstemcileri load balancer süzmeli:** düğümler istemcinin değil load balancer'ın adresini görür; `CLIENT_CIDR` ve düğümün güvenlik duvarı arkasındaki istemciyi ayırt edemez. Veritabanı portuna kimlerin bağlanabileceğini load balancer'da sınırla.
- İstemcinin yazdığı her ad sertifikada olmalı: ilk kurulumdan önce `CERT_EXTRA_SAN=DNS:db.example.com,DNS:node1,DNS:node2,DNS:node3`. Tek bir `DNS:` adı eklenince `node1` gibi adlar da listede yoksa reddedilir; IP adresleri hep vardır. `scripts/init-secrets.sh` var olan sertifikaya ad eklemez.
- Tablo `haproxy/haproxy.cfg`'deki değerlerdir; başka bir load balancer'la denenmedi.

### Load balancer da yoksa

libpq kullanan istemci primary'yi kendisi bulur; adresi `CLIENT_CIDR` içinde olmalı:

```
host=node1,node2,node3 port=5432 target_session_attrs=read-write dbname=uygulama user=uygulama sslmode=verify-full sslrootcert=ca.crt
```

## Ayar değiştirmek

`patroni.yml.tmpl` içindeki `bootstrap.dcs` yalnızca ilk kurulumda okunur. Sonrası:

```bash
patronictl edit-config main
patronictl list main                              # "Pending restart" var mı?
patronictl restart main --role replica --pending  # önce replikalar
patronictl restart main --role primary --pending
```

### Donanıma göre ayarlar

Kurulum `shared_buffers: 256MB` ile gelir; bu lab içindir. İlk veri girmeden önce makineye göre ayarla:

| RAM | `shared_buffers` (%25) | `effective_cache_size` (%75) | `max_wal_size` |
|---|---|---|---|
| 4 GB | 1GB | 3GB | 2GB |
| 16 GB | 4GB | 12GB | 8GB |
| 64 GB | 16GB | 48GB | 16GB |

| Disk | `random_page_cost` |
|---|---|
| SSD, NVMe | 1.1 |
| Dönen disk | 4 (varsayılan) |

```bash
patronictl edit-config main --pg shared_buffers=4GB --pg effective_cache_size=12GB --pg max_wal_size=8GB --pg random_page_cost=1.1
```

- Bunlar başlangıç değeridir, bu kümede yük altında ölçülmedi. Yalnızca `shared_buffers` restart ister.
- Ayar üç düğüme birden gider: RAM'i en az olan makineye göre seç.
- `max_wal_size` kadar disk boş kalmalı. Log'da sık sık `checkpoint starting: wal` görünüyorsa artır.

### Önceden kurulmuş kümeye eklemek

`pg_stat_statements` ve log ayarları yeni kurulumda kendiliğinden gelir. Daha önce kurulmuş kümede bir kez:

```bash
patronictl edit-config main \
  --pg shared_preload_libraries=pg_stat_statements --pg pg_stat_statements.track_utility=off \
  --pg log_line_prefix="'%m [%p] %q%u@%d %a '" --pg log_min_duration_statement=1s --pg log_parameter_max_length=0 \
  --pg log_autovacuum_min_duration=1min --pg idle_in_transaction_session_timeout=5min
```

`shared_preload_libraries` listesinde başka kütüphane varsa onu da yaz; komut listeyi baştan yazar. Sonra yukarıdaki sırayla restart ve primary'de `CREATE EXTENSION pg_stat_statements;`.

## Log ve sorgu istatistikleri

`docker compose logs db`. İstemci satırları `kullanıcı@veritabanı uygulama` taşır; uygulama adı bağlantıdaki `application_name`'dir.

- 1 saniyeyi geçen sorgu ve 1 dakikayı geçen autovacuum yazılır. Bağlanan değerler (`$1`) yazılmaz, sorgunun içine gömülen değerler **yazılır**. Parolayı bu yüzden de `\password` ile ver.
- 5 dakika boş bekleyen açık işlem kapatılır, istemci bağlantı hatası alır. Daha uzunu gereken rol için: `ALTER ROLE rapor SET idle_in_transaction_session_timeout = '30min';`

En çok zaman alan sorgular; primary'de, `postgres` veritabanında, bütün veritabanları için:

```sql
SELECT calls, round(total_exec_time) AS ms, query FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 10;
```

Her düğüm kendi sayacını tutar. `CREATE`, `ALTER`, `VACUUM`, `COPY` gibi komutlar sayılmaz: `CREATE ROLE … PASSWORD` parolayı görünümde açık bırakırdı.

## Türkçe sıralama

Varsayılan `C.UTF-8` karakter koduna göre sıralar: `zar` → `Çam` → `çam` → `ılık` → `şal`; büyük harfler küçüklerden önce gelir. Türkçe sıra için:

```sql
SELECT ad FROM kisi ORDER BY ad COLLATE "tr-x-icu";
CREATE INDEX ON kisi (ad COLLATE "tr-x-icu");          -- bu sıralama sık yapılıyorsa
CREATE TABLE sehir (ad text COLLATE "tr-x-icu");       -- ya da sütunun kendisinde
```

- **Gerekir:** kullanıcıya gösterilen sıralı listede, metinde `<`, `>`, `BETWEEN` ile aralık ararken, `upper`/`lower` Türkçe `i`/`İ`, `ı`/`I` çevirecekse.
- **Gerekmez:** eşitlik aramasında, anahtar ve kod sütunlarında, sırası önemsiz listelerde. Varsayılan orada daha hızlıdır.
- İmajın Debian sürümü değişirse ICU da değişebilir; PostgreSQL "collation version mismatch" uyarısı verir. O zaman bu sıralamayı kullanan indekslere `REINDEX`, sonra `ALTER COLLATION "tr-x-icu" REFRESH VERSION;`.

## Güncelleme (minor sürümler)

1. Sürüm notlarını oku (`REINDEX` isteyebilir).
2. `image/Dockerfile`'da sürümü, `compose.yaml`'da imaj etiketini değiştir (`18.8-1`), commit et, üç makineye al.
3. Replikalarda sırayla, en son primary'de: `scripts/update-node.sh`. Lab'da başına `COMPOSE_ENV_FILES=…` gelir.

Betik; küme sağlıklı değilse, etcd'nin bir üyesi eksikse ya da son yedek 30 saatten eskiyse hiçbir şeye dokunmadan durur. Primary'yi önce senkron replikaya devreder.

**Geri alma:** aynı major içinde eski etikete dönüp betiği yeniden çalıştırmak. etcd ve Patroni sürümü de değiştiyse önce onların notlarına bak.

**Major sürüm:** bu betikle yapılmaz.

## Yedek

`backup` servisi her düğümde çalışır, yalnızca primary olan yedek alır: haftada bir tam, günde bir fark; WAL en geç 60 saniyede bir arşive gider. Saklama 4 tam yedek (yaklaşık 4 hafta).

```bash
docker compose exec backup pgbackrest info
docker compose exec backup cluster.py backup-check
```

## Geri yükleme (taslak)

- **Bozulan tek replika:** `patronictl reinit main nodeN`. O düğümün verisini siler; adı iki kez kontrol et.
- **Zamanda geri dönüş:** bütün kümeyi durdurup geriye alır. Kesin adımlar geri yükleme kutucuğunda denenerek yazılacak. Mümkünse önce ayrı bir makineye geri yükleyip gereken tabloyu oradan almak daha güvenlidir.

## Eklenti kurmak

Örnek: pgvector.

1. `image/Dockerfile`: `ARG EXTENSIONS="postgresql-18-pgvector"`; `compose.yaml`: etiketi artır.
2. **Üç düğümde de** `scripts/update-node.sh`.
3. Yalnızca `shared_preload_libraries` isteyenlerde (pg_cron, pgAudit, TimescaleDB):
   `patronictl edit-config main --pg shared_preload_libraries=pg_stat_statements,pg_cron`, sonra yukarıdaki sırayla restart. Komut listeyi baştan yazar: önce `patronictl show-config main` ile bak, var olanları da yaz.
4. Primary'de, ilgili veritabanında: `CREATE EXTENSION vector;`

Sıra önemli: 3. adım 2'den önce yapılırsa kütüphanesi olmayan düğümde PostgreSQL açılmaz.
