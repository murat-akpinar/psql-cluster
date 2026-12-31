# Operasyon

> "Lab", "Erişim kurallarını denemek" ve "Devralmayı denemek" bölümleri lab'da çalıştırıldı. Diğer adımlar **henüz çalıştırılmadı**; her biri `todo.md`'deki kutucuğunda denenip düzeltilecek.

Kısaltma: `patronictl` = `docker compose exec db patronictl`.

## Portlar

| Port | Ne | Kime açık |
|---|---|---|
| 5000 | HAProxy → primary (okuma/yazma) | istemciler |
| 5001 | HAProxy → replikalar (yalnızca okuma, biraz geriden gelebilir) | istemciler |
| 5432 | PostgreSQL | düğümler |
| 8008 | Patroni REST | düğümler |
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

Üç düğümde TLS'siz bağlantının, ağdan `postgres`'in, sertifikasız etcd'nin ve sertifikasız Patroni POST'un reddedildiğini, üç HAProxy'den `sslmode=verify-full` ile yazılabildiğini dener. `access_check` adlı geçici bir rol ve veritabanı açar, sonunda siler. Lab'da başına `COMPOSE_ENV_FILES=…` gelir.

- Denemeler düğüm adresinden çıkar; yalnızca ayrı bir `CLIENT_CIDR` için gevşetilmiş bir satırı göremez.
- Yarıda öldürülürse rol ve veritabanı kalabilir, sonraki çalıştırma "already exists" deyip durur. İçinde yalnızca `written` tablosu olduğunu gördükten sonra primary'de `DROP DATABASE access_check;` ve `DROP ROLE access_check;`.

## Devralmayı denemek

Yalnızca lab'da (`pg1`, `pg2`, `pg3`); primary'yi öldürür, replikaları durdurur. Önce sorar, `--yes` soruyu atlar:

```bash
scripts/check-failover.sh   # 1-1,5 dakika
```

HAProxy üzerinden sürekli yazarken üç şeyi dener: primary öldürülünce onaylanan her satır yeni primary'de mi, eski primary `pg_rewind` ile replika olarak dönüyor mu, iki replika da kapalıyken yazma bekleyip biri dönünce sürüyor mu. `failover_check` adlı geçici bir rol ve veritabanı açar, sonunda siler.

- Devralma lab'da 26-34 saniye sürdü; bu sürede yazma durur. Süreyi `ttl: 30` belirler: ölen primary'nin kilidi en geç 30 saniyede düşer.
- Öldürülen konteyner kendiliğinden kalkmaz (`docker kill` elle durdurma sayılır): `docker start pgN-db-1`.
- Ctrl-C ve hata sonrası düğümleri kendisi açar, rolü ve veritabanını siler. `kill -9` ile öldürülürse kalabilirler: üç düğümde `docker start pgN-db-1`; veritabanında yalnızca `written` ve `acked` tabloları olduğunu gördükten sonra primary'de `DROP DATABASE failover_check;` ve `DROP ROLE failover_check;`.

## Ayar değiştirmek

`patroni.yml.tmpl` içindeki `bootstrap.dcs` yalnızca ilk kurulumda okunur. Sonrası:

```bash
patronictl edit-config main
patronictl list main                              # "Pending restart" var mı?
patronictl restart main --role replica --pending  # önce replikalar
patronictl restart main --role primary --pending
```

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
   `patronictl edit-config main --pg shared_preload_libraries=pg_cron`, sonra yukarıdaki sırayla restart.
4. Primary'de, ilgili veritabanında: `CREATE EXTENSION vector;`

Sıra önemli: 3. adım 2'den önce yapılırsa kütüphanesi olmayan düğümde PostgreSQL açılmaz.
