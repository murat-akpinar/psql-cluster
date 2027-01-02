# Operasyon

> "Lab", "Bağlanmak", "Erişim kurallarını denemek", "Devralmayı denemek", "HAProxy'yi açıp kapatmak" (load balancer ayarları dışında), "PgBouncer", "Ayar değiştirmek", "Log ve sorgu istatistikleri", "İzleme ve uyarı", "Yedek", "Geri yükleme" (tek replika dışında), "Ölen makineyi değiştirmek" (makineyi hazırlama dışında), "Güncelleme" ve "Türkçe sıralama" bölümleri lab'da; "Üretim: üç makine", "Sertifikaları yenilemek", "Parolaları değiştirmek", "Yük altında ölçüm" ve "Silinemeyen ikinci yedek" (Btrfs) üç düğüm ve bir yedek makinesinden oluşan sanal makinelerde (Debian 13) çalıştırıldı. Diğer adımlar **henüz çalıştırılmadı**; her biri `todo.md`'deki kutucuğunda denenip düzeltilecek.

Kısaltma: `patronictl` = `docker compose exec db patronictl`.

## Portlar

| Port | Ne | Kime açık |
|---|---|---|
| 5000 | HAProxy → primary (okuma/yazma) | istemciler |
| 5001 | HAProxy → replikalar (yalnızca okuma, biraz geriden gelebilir) | istemciler |
| 6432 | PgBouncer → primary (bağlantı havuzu) | istemciler |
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
4. `BACKUP_DIR`'i **başka bir makineden** bağla (NFS), uid 999 yazabilsin. `/etc/fstab`: `10.0.0.20:/srv/pgbackup/repo /mnt/pgbackup nfs4 hard,noatime,_netdev,nofail 0 0`. Bağlanmadan önceki boş dizin root'un kalsın (`chmod 755`): disk bağlı değilken oraya kimse yazamaz. Aynı makinede [silinemeyen snapshot'ları](#silinemeyen-ikinci-yedek) kur.
5. Üçünde de saat eşitlemesi (chrony) açık olsun, sonra `docker compose up -d --build`. İlk kurulumda PostgreSQL ancak **üç etcd de** açılınca başlar; o ana kadar `db` log'unda `waiting on etcd` yazar.
6. `certs/ca.key`'i, `certs/ca.crt`'yi ve `.env` kopyasını küme dışında, güvenli bir yerde sakla. `BACKUP_CIPHER_PASS` kaybolursa yedekler **açılamaz**.

## Sertifikaları yenilemek

Düğüm sertifikaları 825 gün geçerlidir ve üçününki aynı gün biter; `monitor` 45 gün kala haber verir. CA aynı kaldığı için istemcilerde bir şey değişmez, hiçbir servis yeniden başlamaz.

1. `ca.key`'in saklandığı yerde, projenin içinde `.env`, `certs/ca.crt` ve `certs/ca.key` varken eski dizinleri kenara al, yenilerini üret:

   ```bash
   mkdir -m 700 certs/eski && sudo mv certs/node1 certs/node2 certs/node3 certs/eski/
   scripts/init-secrets.sh
   ```
2. Her düğüme yalnızca **kendi** `nodeN` dizinini, `/root/new-certs` altına taşı; `ca.key` düğüme gitmez. Boruyla taşı, anahtarı içeren bir arşiv dosyası bırakma (karşıda parolasız `sudo` ister):

   ```bash
   sudo tar -cp -C certs nodeN | ssh nodeN 'sudo mkdir -m 700 /root/new-certs && sudo tar -xp -C /root/new-certs'
   ```
3. Her düğümde, sırayla:

   ```bash
   sudo install -o 999 -g 999 -m 600 /root/new-certs/nodeN/node.key /root/new-certs/nodeN/node.crt certs/nodeN/
   docker compose exec db kill -HUP 1          # yeniden başlatmaz; en geç 10 saniyede yenisini sunar
   docker compose exec pgbouncer kill -HUP 1   # PgBouncer açıksa
   sudo rm -r /root/new-certs
   ```

   Dizini `mv` ile **değiştirme**, dosyaları içine kopyala: container eski dizine bağlı kalır.

   `docker compose kill -s HUP` **kullanma**: Docker bunu "elle durduruldu" sayar ve makine yeniden başlayınca o container açılmaz. Kullandıysan o düğümde `docker compose restart db pgbouncer`; makine yeniden başladıysa `docker compose up -d`.
4. `monitor` üç düğümde de `certificates: resolved` yollamalı. Uyarı 5432, 8008 ve 6432 yeni sertifikayı **sunana** kadar sürer; gelmiyorsa satır hangi servisin eskide kaldığını yazar. Sonra `certs/eski`'yi sil.

etcd dosyayı her bağlantıda yeniden okur, bir şey istemez. PostgreSQL, Patroni ve PgBouncer `HUP` ile geçer; denemede lider değişmedi, 5432 ve 6432'deki açık oturumlar kopmadı.

**Süresi dolduysa** adımlar aynıdır; üç düğümün sertifikası dolmuşken denendi, küme yeniden başlamadan toparlandı. O sırada `patronictl` ve `cluster.py healthy` yanıt vermez, takılırsa Ctrl-C ile çık.

**CA'nın kendisi** (`ca.crt`, 10 yıl) bu adımlarla yenilenmez: aşağıdaki bölüm.

### CA'yı değiştirmek

`ca.key` çalındıysa, kaybolduysa ya da CA'nın süresi doluyorsa. Kesinti istemez: düğümler ve istemciler bir süre **iki CA'ya birden** güvenir, sertifikalar o arada değişir, en son eski CA çıkar. Sırayı bozma; her adım bütün düğümlerde bitmeden sonrakine geçme. 3. ve 6. adımda her düğüm yeniden başlar, primary rolü birer kez el değiştirir.

**`ca.key` çalındıysa** 6. adım bitene kadar hırsızın üreteceği sertifika geçerlidir. Yeni CA'yı çalınan yerde değil **temiz bir makinede** üret ve orada sakla. Önce 2379, 2380 ve 8008'i güvenlik duvarında yalnızca üç düğüme, o temiz makineye (5. ve 7. adım oradan bağlanır; 5. adım 5432 ve 6432'yi de ister) ve 8008'i varsa load balancer'a aç; anahtarın çalındığı makineye açma. 7. adımdan sonra temiz makinenin iznini kaldır. Güvenlik duvarını kurar kurmaz ve en sonda `docker compose exec db patronictl show-config` çıktısında senin yapmadığın bir değişiklik var mı bak: etcd'ye giren onu değiştirebilir.

Anahtarın yanında duran her şeyi de çalınmış say, en başta `.env`'i. CA'yı değiştirmek parolaları değiştirmez: `REPLICATION_PASSWORD`'ü bilen, 5000 portundan bütün veriyi kopyalayabilir. Güvenlik duvarını kurar kurmaz, 1. adımdan önce [parolaları değiştir](#parolaları-değiştirmek); duvarı kuramıyorsan CA bittikten sonra bir kez daha, çünkü etcd'ye giren yeni parolaları da ele geçirebilir.

1. CA'nın saklandığı yerde, projenin içinde `.env` ve `certs/` varken eskileri kenara al, yeni CA'yı ve sertifikaları üret (`ca.crt` yerinde durdukça betik yeni CA üretmez):

   ```bash
   mkdir -m 700 certs/eski-ca && sudo mv certs/ca.crt certs/ca.key certs/node1 certs/node2 certs/node3 certs/eski-ca/
   scripts/init-secrets.sh
   cat certs/ca.crt certs/eski-ca/ca.crt > certs/iki-ca.crt    # yeni CA önce: monitor yalnızca ilkinin bitişine bakar
   ```

   `ca.key` kaybolduysa `mv` satırından çıkar; `ca.crt` de yoksa önce bir düğümden `certs/ca.crt`'ye kopyala (gizli değildir). `grep -c 'BEGIN CERTIFICATE' certs/iki-ca.crt` **2** yazmalı; yazmıyorsa sürdürme, istemciler kopar.
2. **İstemcilere** ve HAProxy yerine kullandığın **load balancer'a** (8008 denetimi) `iki-ca.crt`'yi `ca.crt` olarak ver; load balancer'ın yeni dosyayı okuduğundan emin ol, yoksa 4. adımda bütün düğümleri kapalı sayar. Sürdürmeden önce denetimleri yeşil olmalı. libpq dosyayı her yeni bağlantıda okur; başka sürücüler uygulamanın yeniden başlamasını isteyebilir.
3. **Düğümlere** de ver: önce replikalar, en son primary, her seferinde tek düğüm. İlk satır CA'nın durduğu yerde, ikincisi düğümde:

   ```bash
   ssh nodeN 'cat > /opt/psql-cluster/certs/ca.crt' < certs/iki-ca.crt    # projenin düğümdeki yolu
   scripts/update-node.sh --no-build --recreate
   ```

   `--recreate` şart: `HUP` yetmez, etcd, Patroni ve HAProxy `ca.crt`'yi yalnızca başlarken okur. Compose da dosyanın içinin değiştiğini görmez; seçenek olmadan betik "Done" der, eski CA ile çalışan servis kalır.
4. Düğüm sertifikalarını sırayla değiştir: "Sertifikaları yenilemek", 2. ve 3. adım. Burada hiçbir şey yeniden başlamaz.
5. Hepsi yeni CA'ya geçti mi, CA'nın durduğu yerde bak. Hiçbir şey yazmamalı; yazdığı servis düzelmeden sürdürme, 6. adım onu kümeden koparır. PgBouncer kapalıysa 6432'yi listeden çıkar:

   ```bash
   for ip in <node1 IP> <node2 IP> <node3 IP>; do
     for port in 2379 2380 5432 6432 8008; do
       tls=(); case $port in 5432|6432) tls=(-starttls postgres) ;; esac
       timeout 5 openssl s_client -connect "$ip:$port" "${tls[@]}" -CAfile certs/ca.crt < /dev/null 2>&1 |
         grep -q 'Verify return code: 0 ' || echo "$ip:$port yeni CA'da değil ya da ulaşılamıyor"
     done
   done
   ```
6. Eski CA'yı çıkar: 2. (istemciler, load balancer) ve 3. adımı `certs/iki-ca.crt` yerine `certs/ca.crt` ile yinele.
7. Eski CA'nın reddedildiğini gör. İki istek de `unknown ca` hatası vermeli, zaman aşımı ya da `connection refused` ret sayılmaz; `ca.key` kaybolduysa 1. adımda kenara aldığın bir düğüm sertifikasıyla da olur (`sudo` ister):

   ```bash
   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 -subj /CN=deneme \
     -CA certs/eski-ca/ca.crt -CAkey certs/eski-ca/ca.key -addext basicConstraints=critical,CA:FALSE \
     -addext extendedKeyUsage=clientAuth -keyout certs/eski-ca/deneme.key -out certs/eski-ca/deneme.crt
   for port in 2379 8008; do
     curl -sS --cacert certs/ca.crt --cert certs/eski-ca/deneme.crt --key certs/eski-ca/deneme.key "https://<düğüm IP>:$port/health"
   done
   ```

   Üç düğümde de reddedildiyse `certs/eski-ca` ile `certs/iki-ca.crt`'yi sil; yeni `ca.key`'i ve `ca.crt`'yi eskisinin saklandığı yere koy (çalındıysa oraya değil, temiz makineye).

2027-01-01'de üç sanal makinede, iki istemci (5000 ve 6432) sürekli yazarken denendi: düğüm başına 30-70 saniye, en uzun yazma arası 9 saniye (primary el değiştirirken), 4. adımda hiç hata yok, onaylanan 20.164 satırın hepsi duruyordu. libpq dışındaki sürücüler, dış load balancer, güvenlik duvarı adımı ve kaybolmuş `ca.key` denenmedi.

## Parolaları değiştirmek

`.env` çalındıysa ya da parolalar düzenli değişecekse. Patroni parolaları role yalnızca küme kurulurken yazar: `.env`'yi değiştirmek tek başına bir şey yapmaz. Kesinti istemez, primary rolü bir kez el değiştirir.

| `.env` satırı | Çalan ne yapabilir | Nasıl değişir |
|---|---|---|
| `REPLICATION_PASSWORD`, `REWIND_PASSWORD` | 5000, 5001 ya da 5432'ye ulaşıyorsa bütün veriyi kopyalar | aşağıda |
| `PATRONI_API_PASSWORD` | tek başına hiçbir şey: CA'nın imzaladığı bir sertifika da gerekir | aşağıda |
| `POSTGRES_PASSWORD` | ağdan hiçbir şey: `postgres` yalnızca düğümün içinden, parolasız girer | aşağıda |
| `PGBOUNCER_PASSWORD` | uygulama rollerinin parola özetlerini okur | [PgBouncer](#önceden-kurulmuş-kümeye-eklemek), "Parolayı değiştirmek"; aşağıdaki adımlar bittikten sonra |
| `BACKUP_CIPHER_PASS` | depoya ya da bir kopyasına ulaşırsa bütün yedekleri açar | [Yedek şifresini değiştirmek](#yedek-şifresini-değiştirmek) |
| `NTFY_URL`, `NTFY_TOKEN`, `HEARTBEAT_URL` | uyarıları okur, sahtesini gönderir; sahte nabızla ölen düğümü gizler | serviste yenile, saklanan `.env`'ye ve düğümlerinkine yaz (`HEARTBEAT_URL` her düğümde ayrıdır), üç düğümde `docker compose up -d --no-deps monitor`. Belirteç istemeyen konuya tahmin edilemez yeni bir ad ver |

Bir rolün aynı anda tek parolası olur. 2. adımdan sonra, henüz yeniden başlamamış düğüm açık bağlantısıyla çalışmayı sürdürür ama koparsa **yeniden bağlanamaz**. Bu yüzden 2, 3 ve 4'ü ara vermeden yap. Başlamadan `scripts/change-passwords.sql` üç düğümde de olsun: 2. adım çalışmadan 3'e geçilirse yeniden başlayan düğüm bağlanamaz.

1. `.env` kopyasını sakladığın yerde (çalındıysa temiz bir makinede) dört parolayı üret, sonra üç düğüme de yaz. **Dört özet de aynı** olmalı; değilse sürdürme:

   ```bash
   cp -p .env ".env.eski-parolalar-$(date +%Y%m%dT%H%M%S)"
   for ad in POSTGRES REPLICATION REWIND PATRONI_API; do
     sed -i -f - .env <<< "s/^${ad}_PASSWORD=.*/${ad}_PASSWORD=$(openssl rand -hex 32)/"
   done
   satirlar='^(POSTGRES|REPLICATION|REWIND|PATRONI_API)_PASSWORD='
   grep -E "$satirlar" .env | sha256sum
   for d in node1 node2 node3; do     # projenin düğümdeki yolu: /opt/psql-cluster
     grep -E "$satirlar" .env | sed 's/^\([A-Z_]*\)=\(.*\)/s|^\1=.*|\1=\2|/' | ssh $d 'sed -i -f - /opt/psql-cluster/.env' &&
       ssh $d "grep -E '$satirlar' /opt/psql-cluster/.env | sha256sum"
   done
   ```
   **2. adım çalışmadan vazgeçersen** `.env.eski-parolalar-…`'ı `.env`'nin üstüne kopyala ve `satirlar=` satırından sonrasını yinele; roller hâlâ eski parolaları taşır. 2. adımdan sonra 1'i yineleme, yeni bir takım daha üretir. 4. adım bitince eski kopyayı sil.
2. **Primary'de** rollere yaz. Biri boşsa hiçbiri değişmez. `COMMIT` görmelisin:

   ```bash
   docker compose exec -T db cluster.py healthy && (set -a; . ./.env; set +a
     docker compose exec -T -e POSTGRES_PASSWORD -e REPLICATION_PASSWORD -e REWIND_PASSWORD db psql -U postgres -X < scripts/change-passwords.sql)
   ```
3. İki replikada, sırayla: `scripts/update-node.sh --no-build`.
4. **Primary'de `update-node.sh` kullanma:** rolü devreden düğüm eski parolayla replika olamaz, betik de onu 10 dakika bekleyip durur. `--handover-only` ve menüdeki `9` da aynı nedenle olmaz. Yerine, primary'de:

   ```bash
   docker compose exec -T db cluster.py healthy &&
     yeni=$(docker compose exec -T db cluster.py sync-standby) &&
     docker compose exec -T db patronictl switchover main --leader "$(docker compose exec -T db printenv NODE_NAME)" --candidate "$yeni" --force &&
     rol=$(docker compose exec -T db cluster.py role) && [ "$rol" != leader ] &&
     docker compose up -d
   ```

   Çıktı `docker compose up -d`'ye gelmeden bittiyse `docker compose exec db patronictl list`'e bak: primary hâlâ bu düğümse rol devredilmemiştir, nedenini giderip yinele; değilse yalnızca `docker compose up -d` çalıştır. Bir dakika içinde `docker compose exec db cluster.py healthy` 0 dönmeli.

**Yarıda bir düğüm koptuysa** ya da primary kendiliğinden değiştiyse `update-node.sh` "not healthy" deyip durur. Yeniden başlamamış **replikada** `docker compose up -d` yeni parolayı verir, düğüm bağlanır.

**`.env` çalındıysa** ayrıca:

- Eski parolayla **açılmış** oturum 2. adımda kopmaz, düğümü yeniden başlayınca kopar. 4. adım bitmeden hırsız çıkmış sayılmaz.
- Bıraktıklarına primary'de bak. Tanımadığın bir replikasyon yuvası diski doldurur; Patroni'ninkiler düğüm adlarıdır:

  ```bash
  docker compose exec db psql -U postgres -c "SELECT slot_name, active FROM pg_replication_slots" -c "SELECT application_name, client_addr FROM pg_stat_replication" -c '\du'
  ```
- `PGBOUNCER_PASSWORD`'ü de değiştir. Sonra o rolün açık oturumlarını **üç düğümde de** kes; PgBouncer kendisi yeniden bağlanır:

  ```bash
  docker compose exec db psql -U postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'pgbouncer'"
  ```
- Veriyi kopyaladıysa uygulama rollerinin parola özetleri de ondadır. Yalnızca `.env` çalındıysa tahmin edilebilir parolaları değiştirmek yeter ([Bağlanmak](#bağlanmak)'taki `\password` komutuyla); rastgele üretilenler özetten bulunamaz. **`ca.key` de çalındıysa hepsini**, CA değişikliği bittikten sonra değiştir: özeti ve sahte bir sunucu sertifikası olan, tek bir girişi yakalayıp o rolle girebilir. Sonra üç düğümde **önce** `docker compose restart pgbouncer`, ardından yukarıdaki komut rolün adıyla: 6432'deki açık oturum yalnızca PgBouncer yeniden başlayınca kopar, o arada bütün uygulamalar yeniden bağlanır.

2027-01-01'de üç sanal makinede, iki istemci (5000 ve 6432) sürekli yazarken bu bölüm ve yedek şifresi art arda denendi: düğüm başına yaklaşık 30 saniye, en uzun yazma arası 9 saniye, onaylanan 17.866 satırın hepsi duruyordu. Eski parolalar üç düğümde de reddedildi. `ntfy` ve nabız adresinin değiştirilmesi denenmedi.

### Yedek şifresini değiştirmek

`BACKUP_CIPHER_PASS` çalındıysa **var olan yedekler için yapılacak bir şey yoktur**: pgBackRest bir deponun şifresini değiştiremez, kopyalanmış yedek eski parolayla hep açılır. Yeni şifre yalnızca bundan sonrakini korur. Önce depoya kimin ulaşabildiğini kapat: NFS yalnızca üç düğüme açık olsun, yedek makinesine girişi sınırla. Yedekte uygulama verisinin kendisi vardır; içindeki sırları (API anahtarı, belirteç) çalınmış say.

Yeni şifre yeni bir depo ister. Eskisi saklama süresi boyunca kalır, diskte yer ayır:

1. Yedek makinesinde yeni dizini aç ve NFS ile eskisinin yanına ekle ("Silinemeyen ikinci yedek"teki gibi, boş bir adla, burada `repo-2`; Btrfs yoksa düz dizin). Üç düğümde de `/mnt/pgbackup-2`'ye bağla, `/etc/fstab`'a yaz.
2. Yeni parolayı önce `.env` kopyasını **sakladığın yerde** üret: düğümler giderse yeni yedeği yalnızca o açar. Eski kopya da orada kalır, eski depoyu yalnızca o açar:

   ```bash
   cp -p .env ".env.eski-depo-$(date +%Y%m%dT%H%M%S)"
   sed -i -f - .env <<< "s/^BACKUP_CIPHER_PASS=.*/BACKUP_CIPHER_PASS=$(openssl rand -hex 32)/"
   sed -i 's|^BACKUP_DIR=.*|BACKUP_DIR=/mnt/pgbackup-2|' .env
   satirlar='^(BACKUP_DIR|BACKUP_CIPHER_PASS)='
   ```

   Aynı kabukta, "Parolaları değiştirmek" 1. adımının `satirlar=` satırından sonrasını çalıştır; dört özet yine aynı olmalı.
3. Primary'de yeni depoyu hazırla. Çalışan servisler hâlâ eskisini kullanır:

   ```bash
   docker compose run --rm --no-deps -T backup pgbackrest stanza-create
   ```
4. Sırayla, primary en son: `scripts/update-node.sh --no-build`. Bu arada WAL kaybolmaz: yeni depoya geçen replika gönderilmemiş WAL'ı saklar.
5. Yeni primary bir iki dakikada kendiliğinden tam yedek alır. Üç düğümde `docker compose exec backup cluster.py backup-check` 0 dönmeli, birinde `docker compose exec drill drill.py now` yedeği açabilmeli.
6. Yedek makinesinde snapshot biriminin yolunu `repo-2` yap, `systemctl daemon-reload`, `systemctl start pgbackup-snapshot`.

Yeni depo bu yedekle başlar. **Daha eski bir ana** dönmek için eski depo ile eski parola gerekir: "Geri yükleme"de üç düğümün `.env`'sine `.env.eski-depo-…`'daki ikisini yaz. Geri yüklenen küme yeni yedeklerini de **çalınmış parolayla** o depoya yazar: ardından bu bölümü bir depo daha açarak yinele. Eski depoya gerek kalmayınca (yaklaşık 4 hafta) onu, `snapshots` içindeki eski kopyalarını ve onun `.env.eski-depo-…` dosyasını sil.

## Bağlanmak

Her uygulamaya bir veritabanı ve iki rol aç: primary'nin düğümünde `scripts/cluster.sh` → `10`. Adı sorar, ne yapacağını söyler, onaydan sonra açar ve iki parolayı sorar. Küme sağlıklı değilse ya da o adda bir veritabanı veya rol varsa durur. Parola boş bırakılır ya da iki giriş tutmazsa hangi rolün parolasız kaldığını ve çalıştırılacak komutu yazar.

Menüsüz, adı `uygulama` ise:

```bash
docker compose exec -T db psql -U postgres -X -v app=uygulama < scripts/create-app.sql
# Parolaları sorar. Seçenekler, parolanın özetinin PostgreSQL log'una yazılmasını önler.
docker compose exec -e PGOPTIONS='-c log_statement=none -c log_min_duration_statement=-1 -c log_min_duration_sample=-1 -c log_transaction_sample_rate=0 -c log_min_error_statement=panic' \
  db psql -U postgres -c '\password "uygulama"' -c '\password "uygulama_owner"'
```

Rol adının çift tırnağı kalsın: `psql` tırnaksız adı küçük harfe çevirir, `My-Shop` yerine `my-shop` rolünün parolası değişir. İki giriş tutmazsa komut yine 0 ile bitebilir; "Passwords didn't match" yazdıysa yinele.

Ad harf, rakam, `_` ve `-` içerir, en çok 57 karakterdir, `_owner` ile bitmez.

| Rol | Ne yapar | Ne yapamaz |
|---|---|---|
| `uygulama_owner` | tabloların sahibi; migration bununla, 5000'den çalışır | bu betikle açılmış başka bir veritabanına bağlanmak |
| `uygulama` | satır okur, yazar, siler; uygulama bununla bağlanır | tablo açmak, değiştirmek, silmek, boşaltmak (`TRUNCATE`); bu betikle açılmış başka bir veritabanına bağlanmak; bağlantı sınırını aşmak |

- Sahibin sonradan açtığı tablo, sequence ve şemalarda `uygulama` yetkisini kendiliğinden alır. Tabloyu `postgres` açarsa almaz: migration'ı hep `uygulama_owner` ile çalıştır.
- **Bağlantı sınırı** 60'tır (üç düğümün PgBouncer havuzu, 3 × 20) ve 5000'den gelenleri de sayar; başka değer için `-v limit=80`. Üç havuz sınırın tamamını kullanabilir: aynı rol 5000'den de bağlanıyorsa sınırı o kadar yükselt (`max_connections`'a dikkat). Sınır dolunca 5000'den gelen "too many connections for role" alır; 6432'deki istemci, o düğümün havuzunda açık bağlantı varsa bekler, yoksa aynı hatayı alır. `limit` verilmeden yeniden çalıştırmak sınırı 60'a döndürür.
- İlk çalıştırma, herkesin `postgres` ve `template1` veritabanlarına bağlanma iznini de kaldırır; var olan bir veritabanında çalıştırılırsa orası da herkese kapanır. Erişimini kaybeden roller "is now closed to" satırlarında yazar; gerekene satırdaki `GRANT CONNECT`'i ver. Superuser, `pgbouncer` ve `rewind` etkilenmez.
- Başka yolla açılan veritabanları (`CREATE DATABASE`) herkese, yani `uygulama`'ya da açıktır. Betik onlara dokunmaz; çalışırken gördüklerini "Still open to uygulama" satırıyla ve nasıl kapatılacağıyla yazar.
- **Eskiden tek rolle açılmış uygulama** (`CREATE DATABASE uygulama OWNER uygulama`): betik "owns a database or tables" deyip durur ve çalıştırılacak `REASSIGN OWNED` satırını yazar. Satırı uygulamanın veritabanında `postgres` ile çalıştır (`psql -U postgres -d uygulama`), sonra betiği yeniden çalıştır. İkisinin arasında uygulama tablolarına erişemez: önce uygulamayı durdur.

İstemci: `host=node1,node2,node3 port=5000 dbname=uygulama user=uygulama sslmode=verify-full sslrootcert=ca.crt connect_timeout=5`. Birden çok host desteklemeyen sürücüler için üç HAProxy'nin önüne DNS ya da sanal IP gerekir (henüz yok). `node1` adları 2026-12-31'den önce üretilmiş sertifikalarda yoktur: orada devralmadan sonra adla bağlanan istemci reddedilir, IP adresiyle bağlan.

**Boşta bekleme.** 24 saat hiç veri akmayan bağlantıyı HAProxy keser; sessiz uzun sorgu ve boştaki havuz bağlantısı da buna girer, TCP keepalive sayılmaz. Daha uzun sürecek işi doğrudan primary'nin `5432`'sinden çalıştır. Ölen istemciyi keepalive 10 dakikada bulur. Aradaki başka bir güvenlik duvarının kendi süresi olabilir.

### Devralmada istemci

Devralmada açık bağlantılar kopar ve yazma yarım dakika kadar durur. İstemci yeniden bağlanıp işlemi **baştan** denemeli: birkaç kez, artan ve rastgele aralıklarla, toplamda bir devralmadan uzun süre (örnekte 120 saniye).

Karşıdaki makinenin elektriği kesilirse istemciye haber gelmez. Bağlantıya `keepalives_idle=10 keepalives_interval=5 keepalives_count=3 tcp_user_timeout=25000` ekle: 25 saniyede fark eder, yoksa saatlerce bekleyebilir. Replika bekleyen `COMMIT`'in ise süresi yoktur; replika dönene kadar bekler.

**`COMMIT`'e yanıt gelmediyse transaction yazılmış da olabilir, yazılmamış da.** Hata "yazılmadı" demek değildir; körlemesine tekrar aynı siparişi iki kez yazar, tekrar etmemek kaybedebilir. Çözüm:

1. Her işe ilk denemeden **önce** bir kimlik ver (UUID; en iyisi isteği başlatan taraf üretsin) ve tabloda `PRIMARY KEY` ya da `UNIQUE` yap.
2. Tekrarda aynı kimliği gönder: `INSERT … ON CONFLICT (request_id) DO UPDATE SET request_id = excluded.request_id RETURNING xmax = 0`. `false` dönerse ilk deneme yazılmıştır, bu da başarıdır. `DO NOTHING` kullanma: hiçbir şey yazmayan `COMMIT` replikayı beklemez, ilk deneme ise yalnızca primary'de kalmış olabilir.
3. `UPDATE bakiye = bakiye - 10` gibi tekrarı zararlı işlemleri, kimliği yazan `INSERT` ile aynı transaction'a koy; `false` döndüyse gerisini atla.

`COMMIT` sırasında isteği iptal etme (sürücünün iptali, `pg_cancel_backend`): PostgreSQL replikayı beklemeyi bırakır, "canceling wait for synchronous replication" uyarısıyla başarı döner ve o satır devralmada kaybolabilir.

Çalışan örnek `lab/sample_client.py`'dir (Python, psycopg2). Tablosunu `uygulama_owner` açar: `CREATE TABLE orders (request_id uuid PRIMARY KEY, item text NOT NULL)`. 60 saniye yazar; bu sırada lab'da primary'yi öldür:

```bash
read -rs PGPASSWORD && export PGPASSWORD
docker run --rm --network host -e PGPASSWORD -v ./certs/ca.crt:/certs/ca.crt:ro -v ./lab/sample_client.py:/sample_client.py:ro \
  --tmpfs /var/lib/postgresql --entrypoint python3 "$(docker inspect -f '{{.Config.Image}}' pg1-db-1)" /sample_client.py 60 \
  "host=127.0.0.11,127.0.0.12,127.0.0.13 port=5000 dbname=uygulama user=uygulama sslmode=verify-full sslrootcert=/certs/ca.crt connect_timeout=5"
```

**Başka superuser açma.** `pg_hba.conf` superuser'ı yalnızca adından tanır: ağdan reddedilen tek rol `postgres`'tir, `CREATE ROLE … SUPERUSER` ile açılan bir rol ağdan girebilir.

## Erişim kurallarını denemek

Primary düğümde; kurulumdan ve erişim ayarı değiştikten sonra:

```bash
scripts/check-access.sh
```

PgBouncer açıksa 6432'de TLS'siz bağlantının, yanlış parolanın ve superuser'ın reddedildiğini, yeni açılan rolün yazabildiğini de dener; kapalıysa portun kapalı olduğuna bakar.

Üç düğümde TLS'siz bağlantının, ağdan `postgres`'in, sertifikasız etcd'nin ve sertifikasız Patroni POST'un reddedildiğini, üç HAProxy'den ve doğrudan 5432'den `sslmode=verify-full` ile yazılabildiğini, `8008/primary` ve `8008/replica`'nın doğru düğümde 200 döndüğünü dener. HAProxy `COMPOSE_PROFILES`'ta yoksa 5000 ve 5001'in kurallarını atladığını yazar, yalnızca kapalı olduklarına bakar. `access_check` adlı geçici bir rol ve veritabanı açar, sonunda siler. Lab'da başına `COMPOSE_ENV_FILES=…` gelir.

- Denemelerden önce yeni veritabanının üç düğümde de görünmesini en çok 30 saniye bekler. Görünmezse `node1 (…) did not show the new database in time` ve düğümün son yanıtını yazar, hiçbir kuralı denemeden 1 ile biter, rolü ve veritabanını siler. Yanıt `does not exist` ya da `password authentication failed` ise o replika geriden geliyor ya da WAL uygulaması durmuş; başka bir yanıt (`pg_hba.conf`, sertifika) o düğümün 5432 ayarını gösterir. Gecikmeyi `patronictl list main` gösterir; elle duraklatılmış uygulamayı Patroni 10 saniye içinde kendisi sürdürür.
- Denemeler düğüm adresinden çıkar; yalnızca ayrı bir `CLIENT_CIDR` için gevşetilmiş bir satırı göremez.
- Yarıda öldürülürse rol ve veritabanı kalabilir, sonraki çalıştırma "already exists" deyip durur. İçinde yalnızca `written` tablosu olduğunu gördükten sonra primary'de `DROP DATABASE access_check;` ve `DROP ROLE access_check;`.

## Devralmayı denemek

Yalnızca lab'da (`pg1`, `pg2`, `pg3`); primary'yi öldürür, replikaları durdurur. Önce sorar, `--yes` soruyu atlar:

```bash
scripts/check-failover.sh   # 1-1,5 dakika
```

HAProxy açık olmalı; üzerinden sürekli yazarken üç şeyi dener: primary öldürülünce onaylanan her satır yeni primary'de mi, eski primary `pg_rewind` ile replika olarak dönüyor mu, iki replika da kapalıyken yazma bekleyip biri dönünce sürüyor mu. `failover_check` adlı geçici bir rol ve veritabanı açar, sonunda siler.

- Üç sanal makinede primary'nin ağ kablosu çekildi: eski primary yazma onaylamayı hemen kesti, 11 saniyede kapandı; yenisi 41 saniyede geldi, onaylanan her satır duruyordu (`docs/decisions/015-watchdog.md`). Kablo takılınca o düğümün HAProxy'si birkaç saniye bağlantıyı kabul edip kapatır; istemci yeniden denemeli.
- Devralma lab'da 26-34 saniye sürdü; bu sürede yazma durur. Süreyi `ttl: 30` belirler: ölen primary'nin kilidi en geç 30 saniyede düşer.
- Öldürülen konteyner kendiliğinden kalkmaz (`docker kill` elle durdurma sayılır): `docker start pgN-db-1`.
- Ctrl-C ve hata sonrası düğümleri kendisi açar, rolü ve veritabanını siler. `kill -9` ile öldürülürse kalabilirler: üç düğümde `docker start pgN-db-1`; veritabanında yalnızca `written` ve `acked` tabloları olduğunu gördükten sonra primary'de `DROP DATABASE failover_check;` ve `DROP ROLE failover_check;`.

## HAProxy'yi açıp kapatmak

`.env`'deki `COMPOSE_PROFILES` belirler, varsayılan `haproxy,pgbouncer`. Satır üç düğümde aynı olmalı. Küme HAProxy'ye bağlı değildir, veritabanı yeniden başlamaz.

**Kapatmak.** Önce istemcileri load balancer'a ya da aşağıdaki doğrudan bağlantıya geçir: 5000 ve 5001'deki açık bağlantılar kopar. PgBouncer açık kalacaksa önce her düğümde `PGBOUNCER_TARGET`'ı ver (bkz. PgBouncer) ve `docker compose up -d --no-deps pgbouncer` çalıştır; hedefi yalnızca başlarken okur. Sonra her düğümde `.env`'deki `COMPOSE_PROFILES`'tan `haproxy`'yi çıkar ve:

```bash
docker compose rm -sf haproxy
```

`docker compose up -d` ve `down`, listeden çıkarılan ama çalışan HAProxy'yi durdurmaz; bu komut atlanırsa eski sürümüyle çalışmaya devam eder.

**Açmak.** Her düğümde `COMPOSE_PROFILES`'a `haproxy` ekle ve `docker compose up -d haproxy`. Servis adı olmadan çalıştırılırsa, imaj ya da ayar değişmişse veritabanı da yeniden başlar.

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
| Boşta bekleme süresi | 24 saat, istemciye TCP keepalive ile; bir taraf kapattıysa 30 saniye |

- **Yalnızca portun açık olduğuna bakan kontrol yetmez:** replikaların da 5432'si açıktır, yazmalar oraya gider.
- Load balancer'ın düğümlere bağlandığı adres `CLIENT_CIDR` içinde olmalı; aralığı gerekenden geniş tutma. Güvenlik duvarında `5432` ve `8008` düğümlere açık kalır, ek olarak yalnızca o adrese açılır; düğümlere kapanırsa replikasyon ve yazmalar durur.
- **İstemcileri load balancer süzmeli:** düğümler istemcinin değil load balancer'ın adresini görür; `CLIENT_CIDR` ve düğümün güvenlik duvarı arkasındaki istemciyi ayırt edemez. Veritabanı portuna kimlerin bağlanabileceğini load balancer'da sınırla.
- İstemcinin yazdığı her ad sertifikada olmalı: ilk kurulumdan önce `CERT_EXTRA_SAN=DNS:db.example.com`. `node1`, `node2`, `node3` ve IP adresleri hep vardır. `scripts/init-secrets.sh` var olan sertifikaya ad eklemez.
- Tablo `haproxy/haproxy.cfg`'deki değerlerdir; başka bir load balancer'la denenmedi.

### Load balancer da yoksa

libpq kullanan istemci primary'yi kendisi bulur; adresi `CLIENT_CIDR` içinde olmalı:

```
host=node1,node2,node3 port=5432 target_session_attrs=read-write dbname=uygulama user=uygulama sslmode=verify-full sslrootcert=ca.crt
```

## PgBouncer

Her düğümde `6432`'yi dinler, aynı düğümdeki HAProxy'nin 5000 portundan primary'ye gider. Uygulama kullanıcısı aynı kullanıcı ve parolayla bağlanır; yeni rol ya da parola değişikliği için PgBouncer'a dokunulmaz.

| İş | Port |
|---|---|
| Web uygulaması, çok sayıda istemci, istek başına açılan bağlantı | 6432 |
| Migration, `pg_dump`, `LISTEN/NOTIFY`, oturum düzeyinde `SET`, advisory lock, `WITH HOLD` cursor, geçici tablo | 5000 |
| Yalnızca okuma, biraz geriden gelebilir | 5001 |

- Var olmayan rol "no such user", yanlış parola "authentication failed" yanıtı alır: 6432'ye ulaşabilen biri rol adlarını deneyerek bulabilir.
- 6432'den superuser, `replicator`, `rewind`, parolası olmayan ve süresi dolmuş roller giremez.
- Düğümler ve PostgreSQL logu istemcinin değil düğümün adresini görür; istemcinin adresi `docker compose logs pgbouncer`'dadır. 6432'ye kimin bağlanacağını güvenlik duvarında sınırla.
- Devralmada açık bağlantılar hata alır; istemci yeniden denemeli ([Devralmada istemci](#devralmada-istemci)).
- PgBouncer yalnızca kendi düğümündeki HAProxy'ye bağlanır. O HAProxy düşerse bu düğümün 6432'si bağlantıyı kabul edip hata verir, libpq de listedeki sonraki düğüme geçmez. Docker çöken HAProxy'yi yeniden başlatır; elle durduruyorsan o düğümün PgBouncer'ını da durdur.

**Havuz boyutu.** `PGBOUNCER_POOL_SIZE` (20) her düğümde kullanıcı ve veritabanı çifti başınadır; PgBouncer'da hepsini kapsayan bir sınır yoktur. Hesap: `çift sayısı × 3 × 20`, artı PgBouncer'ın parola sorgusu için 6, artı 5000'den ve 5432'den gelenler; toplam 197'yi geçmemeli (`max_connections` 200, 3'ü superuser'a ayrılı). Üç uygulama 186 eder, doğrudan bağlananlara 11 kalır. Daha fazlası gerekiyorsa boyutu düşür, üç düğümde `docker compose up -d --no-deps pgbouncer`. Lab'da düğüm başına 500 istemciyle PostgreSQL'de uygulamadan en çok 60 bağlantı görüldü.

**Hedef.** HAProxy kapalıysa her düğümde `PGBOUNCER_TARGET=db.example.com:5432` ile load balancer'ın yazma adresini ver ve `docker compose up -d --no-deps pgbouncer` çalıştır. Adres sertifikada olmalı (`CERT_EXTRA_SAN`). Hedef de yoksa PgBouncer nedenini loga yazıp durur, Docker yeniden dener.

**Kapatmak.** İstemcileri 5000'e geçir, `COMPOSE_PROFILES`'tan `pgbouncer`'ı çıkar, sonra her düğümde `docker compose rm -sf pgbouncer`.

### Önceden kurulmuş kümeye eklemek

Yeni kurulumda parola ve rol kendiliğinden gelir. Daha önce kurulmuş kümede:

1. Bir düğümde parolayı ekle, sonra oluşan satırı öteki iki düğümün `.env`'sine **aynen** kopyala:

   ```bash
   grep -q '^PGBOUNCER_PASSWORD=' .env || printf '\nPGBOUNCER_PASSWORD=%s\n' "$(openssl rand -hex 32)" >> .env
   ```

   Üretimde bunun için `scripts/init-secrets.sh` çalıştırma: düğümde öteki düğümlerin sertifikaları olmadığından `ca.key`'i geri ister, o anahtar düğüme gelmemeli. Lab'da `scripts/init-secrets.sh lab/common.env` kullanılabilir.
2. Primary'de rolü oluştur; veritabanı yeniden başlamaz:

   ```bash
   export PGBOUNCER_PASSWORD="$(grep '^PGBOUNCER_PASSWORD=' .env | cut -d= -f2-)"
   docker compose exec -T -e PGBOUNCER_PASSWORD db psql -U postgres -X -v ON_ERROR_STOP=1 < docker/pgbouncer-role.sql
   unset PGBOUNCER_PASSWORD
   ```
3. Her düğümde `COMPOSE_PROFILES=haproxy,pgbouncer` yap.
4. Sırayla, primary en son: `scripts/update-node.sh`; `compose.yaml`'daki imaj etiketi değişmediyse `scripts/update-node.sh --no-build`. PgBouncer bir dakikada sağlıklı olmazsa betik durur.

**Parolayı değiştirmek.** Yeni parolayı `.env` kopyasını **sakladığın yerde** üret; yalnızca düğümlerde değişirse kopyadan yeniden kurulan küme eskisini geri getirir:

```bash
sed -i -f - .env <<< "s/^PGBOUNCER_PASSWORD=.*/PGBOUNCER_PASSWORD=$(openssl rand -hex 32)/"
satirlar='^PGBOUNCER_PASSWORD='
```

Aynı kabukta [Parolaları değiştirmek](#parolaları-değiştirmek) 1. adımının `satirlar=` satırından sonrasını çalıştır (dört özet aynı olmalı), sonra yukarıdaki 2. adımı, en son üç düğümde `docker compose up -d --no-deps pgbouncer`. Rol betiğini hep 2. adımdaki gibi çalıştır: `-e` olmadan `db` container'ının taşıdığı eski parolayı geri getirir.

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

- Bunlar başlangıç değeridir; bu kümede denenmedi, [yük altındaki ölçüm](#yük-altında-ölçüm) kurulumla gelen ayarlarla yapıldı. Yalnızca `shared_buffers` restart ister.
- Ayar üç düğüme birden gider: RAM'i en az olan makineye göre seç.
- `max_wal_size` kadar disk boş kalmalı. Log'da sık sık `checkpoint starting: wal` görünüyorsa artır.

### Yük altında ölçüm

2027-01-01, üç sanal makine (2 çekirdek, 1,5 GB RAM), kurulumla gelen ayarlar, 3,7 GB `pgbench` verisi, 16 istemci, 5000 portundan. Bütün makineler tek bir NVMe'yi ve başka işlerle dolu bir bilgisayarı (12 çekirdekte yük 15-50) paylaşıyordu: sayılar bu donanımın **alt sınırıdır**, kendi makinende yeniden ölç.

**Bir saat, aynı anda 10 dakikada bir tam yedek:**

| Ölçülen | Sonuç |
|---|---|
| Lider | değişmedi, senkron replika da aynı kaldı |
| İşlem | 942.440, hata yok; ortalama 262 TPS (dakikalık en az 80, en çok 613) |
| Gecikme | p50 33 ms, p95 184 ms, p99 359 ms, en uzun 4,8 s (işlemlerin beşte biri örneklendi) |
| WAL arşivi | en çok 2 segment bekledi, en uzunu 7 saniye |
| Tam yedek (3,7 GB) | 6 yedek, 39-122 saniye |
| Replika gecikmesi | anlık en çok 81 MB, kendiliğinden kapandı |

**Senkron replikasyonun bedeli:** aynı yük, sırayla `synchronous_commit=on` ve yalnızca o oturumda `local`:

| İstemci | Senkron | Yalnızca yerel | Fark |
|---|---|---|---|
| 16 (9 çift tur) | 264 TPS, p95 113-341 ms | 304 TPS, p95 105-235 ms | yaklaşık %13 |
| 1 (6 çift tur) | 44 TPS, p95 36-164 ms | 68 TPS, p95 16-112 ms | yaklaşık üçte bir |

Turlar arasındaki oynama farkın kendisinden büyüktü (16 istemcide yerel onay 182-488 TPS verdi, bazı turlarda senkron öndeydi): farkı kesin değer değil, büyüklük mertebesi say. Uygulamada `local` kullanma: onaylanan satır devralmada kaybolabilir (`docs/decisions/002`).

etcd'nin aynı diskte kalma kararı ve disk ölçümü: `docs/decisions/016-etcd-diski.md`. **Dönen diskte ya da ağ diskinde kuracaksan** veri girmeden önce dene; `deneme` adlı veritabanını ve rolünü [Bağlanmak](#bağlanmak) bölümündeki gibi aç, ölçekte 1 birim yaklaşık 15 MB'tır, toplamı RAM'in iki katını geçsin:

```bash
pgbench -i -s 250 "$DB"                              # DB: 5000 portuna giden bağlantı metni, deneme_owner ile
pgbench -n -c 16 -j 4 -T 3600 -P 60 "$DB"
docker compose exec backup pgbackrest --type=full backup    # bu sırada, primary'de
patronictl history main                              # deneme sırasında yeni satır çıkmamalı
```

### Önceden kurulmuş kümeye eklemek

`pg_stat_statements` ve log ayarları yeni kurulumda kendiliğinden gelir. Daha önce kurulmuş kümede bir kez:

```bash
patronictl edit-config main \
  --pg shared_preload_libraries=pg_stat_statements --pg pg_stat_statements.track_utility=off \
  --pg log_line_prefix="'%m [%p] %q%u@%d %a '" --pg log_min_duration_statement=1s --pg log_parameter_max_length=0 --pg log_error_verbosity=terse \
  --pg log_autovacuum_min_duration=1min --pg idle_in_transaction_session_timeout=5min
```

`shared_preload_libraries` listesinde başka kütüphane varsa onu da yaz; komut listeyi baştan yazar. Sonra yukarıdaki sırayla restart ve primary'de `CREATE EXTENSION pg_stat_statements;`.

## Log ve sorgu istatistikleri

`scripts/cluster.sh` → `h` → `2`, bu düğümün konteynerlerini ve durmuş olanlar dahil her servisin son 10 log satırını gösterir; satırlar 500 bayttan sonra kesilir. `3`, bu düğüme veritabanı ve rol başına kaç bağlantı olduğunu, rolün toplamını ve sınırını (`limit`), son satırda düğümün toplamını ve replikasyon gecikmesini gösterir; sorgu metni yazmaz.

Log'un tamamı: `docker compose logs db`. İstemci satırları `kullanıcı@veritabanı uygulama` taşır; uygulama adı bağlantıdaki `application_name`'dir.

- 1 saniyeyi geçen sorgu ve 1 dakikayı geçen autovacuum yazılır. Bağlanan değerler (`$1`) sorguyla birlikte yazılmaz; sorgunun içine gömülen değerler ve türüne uymayan değer (`invalid input syntax for type bigint: "…"`) **yazılır** (`docs/decisions/008-log-kisisel-veri.md`). Parolayı bu yüzden de `\password` ile ver.
- Hata satırında `DETAIL`, `HINT` ve `CONTEXT` yoktur: `DETAIL` satırdaki değerleri taşır. İstemci hepsini alır. Deadlock incelerken geçici olarak aç: `patronictl edit-config main --pg log_error_verbosity=default`.
- 5 dakika boş bekleyen açık işlem kapatılır, istemci bağlantı hatası alır. Daha uzunu gereken rol için: `ALTER ROLE rapor SET idle_in_transaction_session_timeout = '30min';`

En çok zaman alan sorgular; primary'de, `postgres` veritabanında, bütün veritabanları için:

```sql
SELECT calls, round(total_exec_time) AS ms, query FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 10;
```

Her düğüm kendi sayacını tutar. `CREATE`, `ALTER`, `VACUUM`, `COPY` gibi komutlar sayılmaz: `CREATE ROLE … PASSWORD` parolayı görünümde açık bırakırdı.

## İzleme ve uyarı

Her düğümdeki `monitor` servisi dakikada bir bakar ve 3 dakikadan uzun süren sorunu ntfy'ye yollar; kapanan bir düğüm önce "stopped" görünüp sonra listeden düştüğü için onun haberi 5 dakikayı bulabilir. Bir mesaj, o denetimde (satır başındaki ad) **o an** ne sorun varsa hepsini yazar. Süren sorun günde bir yinelenir; sorunların bir kısmı bitince `still open: …` ile kalanlar, hepsi bitince `resolved` gelir.

1. Her düğümün `.env`'inde `NTFY_URL`'i (konu adresinin tamamı), gerekiyorsa `NTFY_TOKEN`'ı doldur. Token yalnızca `https://` ile gönderilir. Herkese açık sunucuda konuyu bilen herkes uyarıları okur; tahmin edilemeyecek bir ad seç.
2. `HEARTBEAT_URL`'e Healthchecks gibi **küme dışındaki** bir servisin adresini yaz, her düğüme ayrı. Üç düğüm birden giderse ya da `monitor` durursa bunu yalnızca o fark eder; ping dakikada birdir, bekleme süresini 10 dakika ver.
3. Her düğümde:

```bash
docker compose up -d --no-deps monitor
docker compose exec monitor monitor.py test    # telefona "Alerts from this node arrive." gelmeli
```

**Şu anki durum.** `scripts/cluster.sh` → `h` → `1`, uyarıyı beklemeden her denetimi bir kez yapar; `7` deneme bildirimini yollar. Aynı denetim menüsüz:

```bash
docker compose exec monitor monitor.py check    # bir satır ✗ ise çıkış kodu 1; bildirim yollamaz
```

- `✓` iyi, `✗` sorun (nedeni satırda), `–` sorun değil ama bilinmeli: servis yeni başlıyor ya da tatbikatı başka düğüm yapıyor.
- Yalnızca liderin uyardığı denetimler de (`cluster`, `backup`, `backup disk`, `wraparound`) hangi düğümde çalıştırırsan orada yapılır. Diğerleri o düğüme bakar; üç düğümde de çalıştır.
- `services` satırı yalnızca menüdedir: konteyner, başka bir konteynerin çalıştığını göremez.
- Takılan yedek diski cevabı 90 saniye bekletir.
- Uyarıdan farkı: sorunun sürmesini beklemez. Yeni kümede ilk yedek bitene kadar `backup`, güncelleme sırasında `cluster` `✗` görünür.

| Uyarı | Ne zaman | Ne yapmalı |
|---|---|---|
| `cluster: 2 members instead of 3`, `no leader`, `no synchronous standby` | düğüm kayıp | parantezdeki listede olmayan düğüme bak; [Ölen makineyi değiştirmek](#ölen-makineyi-değiştirmek) |
| `cluster: nodeN lag is …`, `… replay lag is …` | replika 16 MB'tan çok geride (`replay`: WAL'ı alıyor ama uygulamıyor) ya da gecikmesi bilinmiyor | o düğümün diski, ağı ve `db` log'u |
| `cluster: cluster is paused` | `patronictl pause` açık kalmış | `patronictl resume` |
| `patroni: …` | bu düğümün Patroni'si yanıt vermiyor | `docker compose logs db` |
| `etcd: …` | düğümün etcd'si yanıt vermiyor ya da sağlıksız; neden satırda | `docker compose logs etcd` |
| `wal: … not in the archive yet` | bir WAL 15 dakikadır arşive girmedi | [WAL arşivi takıldı mı](#wal-arşivi-takıldı-mı) |
| `backup: …` | bir saattir: 30 saat içinde temiz yedek yok, arşivde boşluk var ya da son yedek bozuk sayfa içeriyor | [Yedek](#yedek) |
| `drill: the restore drill failed: …`, `drill age: no restore drill has succeeded …` | yedek geri yüklenemedi ya da 40 gündür başarılı tatbikat yok | [Geri yükleme tatbikatı](#geri-yükleme-tatbikatı) |
| `disk: …`, `backup disk: …` | disk %80 dolu | yer aç; `pg_wal`'dan elle dosya silme |
| `postgres: … connections are in use` | bağlantıların %80'i dolu | uygulamanın havuzu; [PgBouncer](#pgbouncer) |
| `postgres: a transaction is open for …` | bir saatten eski transaction | `SELECT pg_terminate_backend(<pid>)`; önce ne olduğuna bak |
| `postgres: … page checksum failures` | bu düğümün diskinde bozuk sayfa | [Yedek bozuk sayfa içeriyor](#yedek-bozuk-sayfa-içeriyor); onarınca her veritabanında `SELECT pg_stat_reset()`, yoksa uyarı sürer |
| `wraparound: …` | ID yaşı 500 milyon | eski transaction, kalmış replikasyon slotu ya da takılan autovacuum ara |
| `certificates: …` | 45 günden az kaldı; üç düğümünki aynı gün biter | [Sertifikaları yenilemek](#sertifikaları-yenilemek). `the certificate that … presents`: dosya yeni olsa da o servis eskisini sunuyor |
| `…: the check failed`, `…: the check gives no answer` | denetim yanıt alamadı | servis kapalı; yanıt yoksa çoğunlukla NFS takılmış |

- Kümenin tamamını ilgilendiren uyarıları yalnızca lider yollar. Lider değişirse süren sorun yeniden bildirilir. Tatbikatın başarısızlığını hangi düğümde olduysa o, gecikmesini sırası gelen düğüm yollar.
- Uyarı gönderilemezse dakikada bir yeniden denenir, `monitor` `unhealthy` olur ve nabız durur: `docker compose logs monitor`.
- ntfy'ye ulaşılamazken başlayıp biten sorun telefona gelmez, yalnızca `monitor` log'unda kalır.
- Planlı bakım (düğüm 3 dakikadan uzun kapalı) da uyarı yollar.
- Karar ve sınırlar: `docs/decisions/011-izleme.md`.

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
2. `docker/Dockerfile`'da sürümü, `compose.yaml`'da imaj etiketini değiştir (`18.8-1`), commit et, üç makineye al.
3. Replikalarda sırayla, en son primary'de: `scripts/update-node.sh`. Lab'da başına `COMPOSE_ENV_FILES=…` gelir.

Betik; küme sağlıklı değilse, etcd'nin oy kullanan üç üyesi yoksa ya da son yedek 30 saatten eskiyse imajı derlemeden, hiçbir şeye dokunmadan durur. Sonra düğümün adını ve rolünü yazıp onay ister; `--yes` soruyu atlar. Sorudan önce terminalde yazılan sayılmaz; uzaktan çalıştırırken bunun için `ssh -t` kullan, yoksa girdi terminal değildir. Primary'yi önce senkron replikaya devreder. HAProxy ve PgBouncer bir dakikada sağlıklı olmazsa durur. `monitor` bir dakikada ayakta kalamazsa da durur (`.env`'de hatalı `NTFY_URL` gibi); ntfy'ye ulaşılamaması güncellemeyi durdurmaz.

- Bir etcd üyesi eksikse: "Ölen makineyi değiştirmek", "Bir makine öldü".
- **Yalnızca devretmek** (makineye bakım gibi): primary'nin düğümünde `scripts/cluster.sh` → `9`, menüsüz `scripts/update-node.sh --handover-only`. Rolü senkron replikaya verir, kümenin sağlıklı olmasını bekler; imaj derlemez, konteyner yeniden başlatmaz, yedeğin yaşına bakmaz. Primary'ye açık bağlantılar kopar, o sırada süren yedek başarısız olur; lab'da yazan istemci en çok 7,5 saniye bekledi. `y`'den sonra Ctrl-C devretmeyi durdurmayabilir: `docker compose exec db patronictl list main`'e bak.
- **Etiketi artırmadan derleme.** Aynı etiketle derlenen imaj eskisinin yerine geçer, geri dönecek imaj kalmaz. Yalnızca `.env` ya da `compose.yaml` ayarı değiştiyse `--no-build` ver.
- Güncellemeden memnun kalana kadar `docker image prune -a` çalıştırma: eski imajı siler.

Denemede üç düğüm sürekli yazarken yeni etikete, sonra eskisine geçirildi: düğüm başına yaklaşık bir dakika, en uzun yazma arası 7 saniye, onaylanan 62.850 satırın hepsi duruyordu.

**Major sürüm:** bu betikle yapılmaz; önce "Major yükseltme ön kontrolü".

### Geri alma

Aynı major içinde. Eski imaj makinede durduğu için yeniden derlenmez; PGDG eski paketleri kaldırmış olsa da çalışır. etcd ya da Patroni sürümü de değiştiyse önce onların notlarına bak.

1. Üç makinede de eski dosyaları getir: `git checkout <eski commit> -- compose.yaml docker haproxy`. Klasörün adı `1358ef6`'dan önceki commit'lerde `image`; orada `docker` yerine onu yaz.
2. **Düğümler sağlıklıysa** sırayla, primary en son: `scripts/update-node.sh --no-build`. Eski imaj makinede yoksa hiçbir şeye dokunmadan durur.
3. **Güncellenen düğüm açılmadıysa** betik onu da reddeder, çünkü küme sağlıklı değildir. Öteki **iki** düğümün ikisinde de bak:

   ```bash
   docker compose exec db patronictl list main     # bu ikisi Leader ve Sync Standby olmalı
   docker compose exec etcd etcdctl endpoint health # ikisinde de "is healthy"
   ```

   Biri değilse önce onu düzelt: aşağıdaki komut bu düğümün etcd'sini de yeniden başlatır, etcd çoğunluğu giderse yazma durur. Sonra yalnızca bozuk düğümde:

   ```bash
   docker compose up -d --no-build --force-recreate
   ```

   Güncellenmiş başka düğüm varsa `cluster.py healthy` 0 dönünce 2. adımla sürdür.

## Major yükseltme ön kontrolü

PostgreSQL 14'ten 16 üzerinden 18'e `pg_upgrade` öncesinde neyin engel olduğunu ve hangi adımı durdurduğunu, kesinti başlamadan listeler. Eski sunucuya hiçbir şey yazmaz; her oturum salt okunurdur. Docker olan ve eski sunucuya erişen bir makinede:

```bash
docker pull postgres:16.16-trixie
read -rs PGPASSWORD && export PGPASSWORD
PGHOST=10.0.0.5 PGUSER=postgres scripts/update/check-upgrade.sh
```

Argümansız iki adımı da denetler: önce 16'yı, sonra `compose.yaml`'daki 18'i. Her `BLOCKS` satırının nedeni adımla biter:

| Nedenin sonu | Ne zaman düzeltilmeli |
|---|---|
| `stops the step to 16` | 16'ya geçmeden önce |
| `stops only the step to 18` | 16'dan 18'e geçmeden önce; 16'ya geçişi durdurmaz |
| `stops the step to 16, going straight to 18 avoids it` | 16'ya geçmeden önce; doğrudan 18'e geçilirse engel değildir (örneğin yalnızca 16 imajında olmayan eklenti) |
| `step not known` | 16'da görülemedi, 16'dan önce düzelt: o veritabanı sonuna kadar denetlenemedi, imaj yok, komut başka bir engel yüzünden denenemedi ya da aynı tablonun hangi kısıtı olduğu belli değil |

Adım hep nedenin en sonundadır; daha önce geçen benzer sözler sunucunun iletisindendir. İki adımda da çıkan engel bir kez, 18'in metniyle yazılır; 16 başka bir neden gösterdiyse o da `; in 16: …` diye eklenir. Yalnızca 16'da çıkanlar listenin sonundadır. `ACTION` satırı yalnızca bir adım içinse `only for the step to 16` ya da `only for the step to 18` ile biter, adım yazmıyorsa ikisinde de aynıdır. Aynı ayar iki adımda farklı iş istiyorsa iki satırı olur: `ssl_ecdh_curve` 16'da aynı adla, 18'de `ssl_groups` olarak yazılır; 18'in adıyla 16 açılmaz. Her veritabanı iki sürümde denendiği için tek adımın yaklaşık iki katı sürer. 16'nın bulguları karşılaştırmayı beklediğinden terminalde önce yalnızca `Checking the step to 16 first, the list comes after it` görünür. Betik hiçbir şey indirmez: 16'nın imajı yoksa yalnızca 18'e olan adımı denetler, sonda 16'nın denetlenmediğini ve `docker pull` komutunu yazar; dönüş kodu o zaman yalnızca 18'i anlatır. `test-upgrade.sh`'ı çalıştırmış olmak yetmez, build kopyaladığı imajı makinede bırakmaz.

**Primary'ye**, sunucuyu kuran rolle bağlan (çoğunlukla `postgres`; `pg_upgrade` başkasını kabul etmez). Bağlantı libpq'nun `PG*` değişkenleriyle kurulur. `psql` ve `pg_dump` hedef imajdan gelir, makinede kurulu olmaları gerekmez. Bu yüzden evdeki `~/.pgpass` ve `~/.postgresql` görünmez, dosyaları tam yoluyla ver (`PGPASSFILE`, `PGSSLROOTCERT`). `compose.yaml`'daki imaj bu makinede bulunmalıdır. Başka bir imaj için adını argüman olarak ver (Debian tabanlı, PostgreSQL 16 ya da 18 olmalı; başka sürümde `2` döner); o zaman yalnızca o sürüme olan adım denetlenir ve satırlarda adım yazmaz.

**Yalnızca 14 → 16 adımı** için 16'nın imajını ver. Denetlenen sürümü imaj belirler; başlıkta ve nedenlerde 16 yazar, ayarlar 16'nın varsayılanlarıyla karşılaştırılır:

```bash
PGHOST=10.0.0.5 PGUSER=postgres scripts/update/check-upgrade.sh postgres:16.16-trixie
```

Yalnızca sonraki adımı ilgilendirenler burada çıkmaz: 17 ve 18'de kaldırılan adlar, `search_path`, md5 parola ve kapalı data checksums. Açık checksum ise burada `ACTION` olur: 16'nın `initdb`'si onu kendiliğinden açmaz, `pg_upgrade` da farkı reddeder. Bu yüzden temiz bir sonuç 18 için bir şey söylemez. Argümansız denetim 16 için hep resmi imajı kullanır. Resmi imajda olmayan bir eklenti (örneğin pgvector) bu adımda `BLOCKS` ya da `not in 16` olur. Kullanılıyorsa kendi 16 imajını kur ve onun adını ver; 16'ya yükseltirken de aynı paket gerekir:

```bash
docker build -t my-postgres:16 - << 'DOCKERFILE'
FROM postgres:16.16-trixie
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-16-pgvector
DOCKERFILE
PGHOST=10.0.0.5 PGUSER=postgres scripts/update/check-upgrade.sh my-postgres:16
```

İki yoldan bakar: `pg_upgrade --check`'in reddettiklerini ve sonradan iş çıkaranları sorgularla bulur; gerisi için şemayı (veri olmadan) `pg_upgrade` gibi okuyup hedef sürümde geçici, boş bir PostgreSQL'e yükler ve hata veren her komutu yazar. Şemayı yüklemek içindeki kodu da çalıştırabilir; bu yüzden o sunucu ağı, parolası ve bağlı dosyası olmayan ayrı bir konteynerdir, her veritabanı için yenisi açılır (veritabanı başına birkaç saniye, en çok 2 GB bellek). 15 dakikada bitmeyen yükleme "NOT CHECKED" sayılır; çok büyük şemada `TRIAL_SECONDS` ile uzat. Konteynerler iş bitince ve Ctrl-C'de silinir. Şema okunurken tablolarda `ACCESS SHARE` kilidi durur: o sırada `ALTER TABLE` bekler, okuma ve yazma beklemez.

Denetle, düzelt, yeniden denetle:

1. Betiği çalıştır (ya da `scripts/cluster.sh` → `5`). Terminalde her bulgunun ilk satırında işaret, veritabanı, nesne ve neden, altında çare yazar:

   ```
   Upgrade check: PostgreSQL 14 → 16 → 18

   ! server   role: app                  md5 password, deprecated in 18
              set it again with password_encryption = scram-sha-256
   ✗ sales    view: public.monitor       function pg_is_in_backup() does not exist,
                                           stops the step to 16
              Fix: drop the object, or rewrite it without what 18 refuses (a view
                on a removed column is dropped and created again without that
                column)

                16            18
   ✓ crm        ready         ready
   ✓ postgres   ready         ready
   ✗ sales      1 blocker     1 blocker
   ✓ template1  ready         ready

   1 BLOCKS (✗), 1 ACTION (!)
   The upgrade must not start. Fix the blockers of sales, and run this again.
   ```

   Sondaki özet her veritabanını yazar, temiz olanı da. **Tek bir engel bütün sunucu için hayır demektir:** `pg_upgrade` bütün veritabanlarını birlikte taşır. Son satır düzeltilecekleri adıyla sayar, en çok üçünü.

   | Özette | Anlamı |
   |---|---|
   | `ready` | bu adım için bilinen bir engel bulunmadı. Söz değildir: yine de yedek al ve `pg_upgrade --check` çalıştır |
   | `2 blockers` | bu adımı durduran iki satır var; bağlantıya kapalı veritabanında içi görülmedi, açınca yenileri çıkabilir |
   | `not checked` | sonuna kadar denetlenemedi ya da 16'nın imajı yok; `ready` sayma |
   | `server` satırı | veritabanına ait olmayan engeller (roller); yoksa satır da yok |

   Boşluk ya da işaret içeren ad tırnak içinde yazılır, adı `server` olan veritabanı da. Adında UTF-8 olmayan bayt bulunan veritabanına buradan bağlanılamaz: `not checked` kalır ve denetim `2` döner; önce adını değiştir.

   `template0` yalnızca engeli varsa görünür. `ACTION` satırları `ready`'yi değiştirmez. Baştaki `?`, engel bulunmadığını ama bir adımın denetlenemediğini gösterir. İmaj argümanıyla tek sütun olur. Denetim yarıda kesildiyse (bağlantı koptu, sunucu açılmadı) özet yazılmaz.

   `✗` `BLOCKS`, `!` `ACTION` demektir; `server` bütün sunucuyu anlatır. Uzun satırlar pencereye göre bölünür ve devamları daha içeriden başlar; `Fix:` ile başlayan gerçek çare her zaman 12. sütundadır. Bölünmüş bir komutu terminalden kopyalama: ad ortasından bölünmüş olabilir, borulu çıktıdan al. `NO_COLOR` yalnızca rengi kapatır. **Boruya ya da dosyaya** (`| less`, `> rapor`) özet gitmez; aynı metinler bulgu başına tek satır, sekmeyle ayrılmış gider: sınıf, veritabanı (`server` yerine `-`), nesne ya da komut, `neden: çare`. Aşağıda sütun diye anılanlar bunlardır.
2. `BLOCKS` satırlarını çarelerine göre elle düzelt. Çaredeki komut, ikinci sütundaki veritabanında çalıştırılır; `ALTER DATABASE … ALLOW_CONNECTIONS`, `DROP DATABASE` ve `-` (`server`) satırlarında `postgres`'te. Başarısız bir komutun çaresinde hazır SQL yoktur: komutun ve iletinin metnini eski veritabanındaki kod seçebilir. Bu satırların üçüncü ve dördüncü sütunundaki SQL'i yapıştırma. Betik kendisi hiçbir şeyi düzeltmez.
3. Son satır "Nothing that was found stops the upgrade" diyene kadar 1'e dön. `ACTION` satırlarını sakla.

| Dönüş | Son satır | Anlamı |
|---|---|---|
| `0` | `Nothing that was found stops the upgrade…` | engel yok, `ACTION` olabilir; 16'nın imajı yoksa terminalde `the upgrade` yerine `the step to 18` yazar |
| `1` | `The upgrade must not start. Fix the blockers…` | engel var; menü bunu hata saymaz |
| `2` | `…(This answer is not complete: the upgrade must not start.)` | denetim tamamlanamadı, liste eksik |

- `BLOCKS`: `pg_upgrade`'i durdurur. Üçüncü sütunda bir nesne değil de başarısız olan komut (`CREATE VIEW …`, `ALTER ROLE …`) yazıyorsa `pg_upgrade --check` bunu görmez (terminalde view, tablo, fonksiyon ve index için komut yerine türü ve adı yazar): temiz der, asıl yükseltme yarıda kalır. Adında satır sonu olan veritabanı da böyledir.
- `ACTION`: yükseltmeden önce ya da sonra yapılacak iş.

Bilinmesi gerekenler:

- **Eksik kitaplık ya da eklentinin iki çaresi var:** paketini hedef imaja kur ya da kullanan yoksa `DROP EXTENSION`. `CASCADE` ekleme: eklentinin türündeki kolonları da siler.
- **Çarede "no command here" yazıyorsa** nesnenin adında ekranda gösterilemeyen karakter var ya da ad çok uzun. Kısaltılmış adla yazılan komut başka nesneye giderdi; gerçek adı `psql`'de bul.
- **Nedende "the name has invisible characters" yazıyorsa** ad, ekranda aynı görünen başka bir nesneninkiyle karışabilir. Bir şeyi silmeden gerçek adı `psql`'de bul: `SELECT relname, convert_to(relname, 'UTF8') FROM pg_class`.
- **Aynı veritabanının ayarları ve hakları tek komutta yüklenir.** Üçüncü sütun o komutun ilk satırıdır; asıl sorunlu ayarın ya da fonksiyonun adı iletidedir.
- **Eksik eklenti tek satırdır** (`public.hstore`, `not in 16: library …`). Eklentinin kendi türü, fonksiyonları, operatörleri ve operatör sınıfları ile bunların yorumları ve hakları da yüklenemez; bu satır hepsinin yerine geçer. Neyin eklentiye ait olduğunu eski sunucunun kataloğu söyler. Eklentiyi kullanan kendi tablo, view ve fonksiyonların ise ayrı satırda kalır. Önce eklentiyi çöz, yeniden çalıştır: çoğu onunla birlikte gider.
- **`search_path` satırları olasılıktır.** Fonksiyonun gerçekten başka şema kullanıp kullanmadığı dışarıdan anlaşılmaz. Kullanıyorsa sonraki `REINDEX` ya da `REFRESH` hata verir. SQL dilindeki bir fonksiyona kurulu index yükseltmeyi de durdurabilir; o zaman ayrıca `BLOCKS` olarak çıkar.
- **Unlogged partitioned table** listelenmez: yükseltmeyi durdurmadı. Ana tablo kendiliğinden logged oldu, parçalar olduğu gibi kaldı.
- **Metin olarak saklanan fonksiyon gövdeleri denenmez.** 18'de olmayan bir şeyi (`pg_start_backup`, `pg_stat_bgwriter.buffers_backend`) kullanan fonksiyon yükseltmeyi durdurmaz, ilk çağrıda hata verir. Denetim gövdelerde 15'ten hedef sürüme kadarki sürüm notlarının kaldırdığı adları arar ve bulduğunu `ACTION` olarak yazar: `look at this: names pg_start_backup, removed in 15`.
  - Bu yalnızca bir ad aramasıdır, kanıt değildir: ad bir yorumda ya da başka bir anlamda geçiyor olabilir. Gövdeyi aç ve bak; gövdenin kendisi ekrana yazılmaz.
  - İpucu çıkmaması fonksiyonun sağlam olduğunu göstermez. Parçalardan kurulan adlar, listede olmayan adlar ve davranışı değişen fonksiyonlar görünmez. 1 MB'tan uzun gövde aranmaz, `its body is too long to search` satırı olur. `NOT CHECKED` yazan veritabanında bu satırlar eksik olabilir. Önemli fonksiyonları provada çağırarak dene.
  - Eklentilerin fonksiyonlarına bakılmaz. C fonksiyonlarını ve `BEGIN ATOMIC` gövdelerini deneme yüklemesi zaten sınar.
- **Bağlantıya kapalı veritabanı** engel olarak yazılır, içi denetlenmez. Açtıktan sonra yeniden çalıştır. Bağlantıya açık `template0` da yalnızca engel olarak yazılır.
- **Aynı veritabanında nesne yaratabilen biri** kasıtlı kodla o veritabanındaki bir engeli ya da ICU index'inin `REINDEX` satırını gizleyebilir ya da olmayan bir engel yazdırabilir. Giriş yapabilen her rol kendi ayarıyla `-` satırı da yazdırabilir. Başkasının tablosunu düzeltirken o tablonun sahibi olarak bağlan (`SET ROLE` yetmez): tetikleyicileri senin yetkinle çalışır. Kasıtlı kod bağlandığın parolaya, eski sunucuya ve öteki veritabanlarının sonucuna ulaşamaz.
- **Çıktıyı paylaşmadan önce oku.** O kod, kendi veritabanının şemasında saklı ayarları ve bağlantı dizelerini (abonelik, `USER MAPPING`), ayrıca kümedeki rollerin `ALTER ROLE … SET` ayarlarını okuyup hata iletisine koyabilir. PostgreSQL'in kendi iletisi de reddettiği değeri yazabilir. Betik başarısız komutu ilk metninde keser ama iletiyi olduğu gibi gösterir: üçüncü ve dördüncü sütuna, bir de `NOT CHECKED` satırlarına bak.
- **Metin index'leri:** eski sunucunun glibc'si ya da ICU'su hedef imajdakinden farklıysa sıralama değişmiş olabilir; `pg_upgrade` index'i olduğu gibi kopyalar ve sorgular satır kaçırabilir. Bu index'ler `REINDEX` ile listelenir. `C`, `C.UTF-8`, `text_pattern_ops` ve hash index'leri etkilenmez, listelenmez.
- **Denetlenmeyenler:** tablespace'ler, metni kendi içinde sıralayan bir fonksiyona ya da satır karşılaştırmasına (`ROW(a, b) < ROW(c, d)`) kurulu index'ler ve metne göre `RANGE` ile bölünmüş tablolar (sıralama değiştiyse satır yanlış parçada kalabilir, `REINDEX` bunu düzeltmez).
- **Ayarlar taşınmaz:** `pg_upgrade` `postgresql.conf`'u kopyalamaz. `postgresql.conf`, `ALTER SYSTEM` ya da komut satırı bir ayarı 18'in varsayılanından başka bir değere getiriyorsa `ACTION` satırı olur: `work_mem = 64MB`, `does not come over`. Yükseltmeden sonra yeni kümede yeniden ver.
  - 18'de olmayan ayarı (`old_snapshot_threshold`, `vacuum_defer_cleanup_age`) yeni kümeye yazma, sunucu onunla açılmaz. Adı değişende yeni adı yazar (`force_parallel_mode` → `debug_parallel_query`).
  - Değer yalnızca sır olamayacak türlerde (sayı, açık/kapalı, seçenek) ve `TimeZone`'da görünür. Metinlerde (`archive_command`, `primary_conninfo`) ve eklenti ayarlarında yalnızca ad yazar; dosyada değişmiş ama sunucunun henüz almadığı bir ayarda da öyle. Değeri eski sunucuda oku.
  - Listelenmeyenler: initdb'nin, makinenin ya da Patroni'nin verdikleri (`lc_*`, `port`, `listen_addresses`, dosya yolları, `cluster_name`, `hot_standby`, `wal_log_hints`). `ALTER DATABASE` ve `ALTER ROLE` ayarları taşınır; 18'in tanımadığı biri `BLOCKS` olur.
  - `shared_preload_libraries` isteyen eklentilerde (pgAudit, pg_cron) onu yükseltmeden önce yeni kümede de ayarla.

## Major yükseltme provası

```bash
scripts/update/test-upgrade.sh                                     # compose.yaml'daki imaja
ROWS=3000000 scripts/update/test-upgrade.sh postgres:18.7-trixie   # daha çok satır, başka imaj
```

Kendi kurduğu PostgreSQL 14'e örnek veri ve engeller koyar, 14 → 16 → 18 geçişini yapar. Kendi konteynerleri, volume'ü ve imajı vardır; bitince ve Ctrl-C'de siler, pg1–pg3'e dokunmaz. Gerçek veriyi denemez. İlk çalıştırmada iki resmi PostgreSQL 14 imajını ve 16'yı indirir. Dönüş: `0` her adım beklendiği gibi, `1` ilk sapmada durdu.

Denedikleri: ön kontrol her engeli yazıyor ve `pg_upgrade --check` aynılarını reddediyor, `aclitem` ile NOT NULL farkını 16 adımında da; yarıda kalan adımdan sonra eski sürüm aynı içerikle yeniden açılıyor; her adımda bütün tabloların satır sayısı ve içerik özeti eşit, `pg_amcheck` temiz, sequence'lar kaldığı yerden sürüyor, eklentiler çalışıyor.

### Örnek veritabanlarıyla, sonucu görerek

`scripts/cluster.sh` → `11`, menüsüz `scripts/update/sample-upgrade.sh`. Beş dolu veritabanını 14 → 16 → 18 taşır ve sonunda PostgreSQL 18'i açık bırakır:

```bash
docker exec -it sample-upgrade psql pagila      # ya da chinook, northwind, search, ledger
```

Her sürümden sonra veritabanı başına bir satır yazar: sürüm, tablo ve satır sayısı, eklentiler, `✓` ya da `✗`. `✓` şu demektir: her tablonun satırları ve içeriği, view'ların satır sayısı, fonksiyon ve arama sonuçları 14'tekiyle aynı; `pg_amcheck` temiz, index'ler geçerli, sequence'lar kaldığı yerden sürüyor, eklentiler yeni sunucunun sürümünde, yazma çalışıyor.

- **Engel ya da fark çıkarsa** orada durur, nedenini yazar ve `1` döner; o sürümün sunucusu bakman için açık kalır. Başka bir hatada ve Ctrl-C'de her şeyi siler.
- **Silmek:** `12`, menüsüz `scripts/update/sample-upgrade.sh --remove`. Önce sorar; `--yes` soruyu atlar. Yalnızca `psql-cluster.sample-upgrade` etiketini taşıyan konteyneri ve imajı siler. Silmeden ikinci kez başlamaz. Docker ya da makine yeniden başlarsa içindeki sunucu kendiliğinden açılmaz; sil, yeniden çalıştır.
- **Yalıtım:** dump dışarıdan gelen koddur. Ağı, açık portu, proje klasörü ve `.env` sırları olmayan bir konteynerde yüklenir. Ağ yalnızca imaj derlenirken kullanılır (örnekler, PGDG arşivinden pgvector); inen dosyanın SHA-256'sı betiktekiyle aynı değilse hiçbir şey yüklenmez.
- **pgvector'süz bir hedef** (`scripts/update/sample-upgrade.sh postgres:18.7-trixie`), eksik eklentinin yükseltmeyi nasıl durdurduğunu gösterir: eklentiyi ve veritabanını yazar, 14 açık kalır.

| Veritabanı | Kaynak | Lisans |
|---|---|---|
| `pagila` | [devrimgunduz/pagila](https://github.com/devrimgunduz/pagila) 3.1.0 (4.x PostgreSQL 18 ister) | PostgreSQL |
| `chinook` | [lerocha/chinook-database](https://github.com/lerocha/chinook-database) 1.4.5 | MIT metni |
| `northwind` | [pthom/northwind_psql](https://github.com/pthom/northwind_psql) `cd0ef28` | Ms-PL |
| `search` | betik üretir: `pg_trgm` ve `vector` tabloları, index'leriyle | |
| `ledger` | betik üretir: partition, fonksiyon, view, materialized view, large object | |

`vector` 14'te 0.8.7 (14 için son sürüm), 16'da 1.0.0, 18'de imajdakidir. Pagila'nın `get_customer_balance` fonksiyonu kaynağında bozuktur (`if()` yok), sonuçlara katılmaz. Üç sunucu da Debian 13'tür; glibc değişimini ve `REINDEX`'i yukarıdaki prova dener.

### Adımlar

Prova bunları bu sırayla yapar. Çalışan Patroni kümesine taşımak ayrı bir iştir (`docs/decisions/007-major-yukseltme.md`). Gerçek veride önce yedek al. 16 durağı zorunlu değildir, `pg_upgrade` 14'ten 18'e doğrudan da geçer.

1. Kesintiden önce `check-upgrade.sh`; `BLOCKS` satırlarını çarelerine göre düzelt, `0` dönene kadar yinele. `ACTION` satırlarını sakla.
2. Uygulamayı durdur, mantıksal slot'ları sil, eski sunucuyu düzgün kapat.
3. Eskisinde sağlama yoksa: `pg_checksums --enable -D <eski>`.
4. Yeni sürümle boş dizin: `initdb --data-checksums -U <kuran rol> -D <yeni>`.
5. `pg_upgrade --check -b <eski bin> -B <yeni bin> -d <eski> -D <yeni>`, temizse `--check` olmadan.
6. `postgresql.conf` ve `pg_hba.conf` ayarlarını yeni dizine elle taşı, yeni sunucuyu aç.
7. `pg_upgrade` `update_extensions.sql` bıraktıysa çalıştır.
8. Ön kontrolün "REINDEX after the upgrade" dediği index'lere `REINDEX INDEX`. Bu bitmeden uygulamayı açma.
9. `vacuumdb --all --analyze`: 16'ya geçerken istatistikler taşınmaz, onlarsız sorgular yavaş kalır. 18'e geçerken çoğu taşınır, gerisi için yine çalıştır.
10. `pg_amcheck --all --install-missing --heapallindexed`, sonra uygulamayı aç.

16 üzerinden gidiyorsan 4–7 ve 9'u 18 için yinele; `REINDEX` yalnızca glibc ya da ICU'nun değiştiği adımda gerekir.

**Adım yarıda kalırsa:** varsayılan kopyalama kipinde eski dizin değişmez. Yeni dizini kullanma, eski sürümü eski dizinden aç, engeli düzelt, boş bir dizinle yinele. `--link` ve `--swap` daha hızlıdır ama bu geri dönüşü bozar; prova onları denemez. Kopyalama eski veri kadar boş yer ister.

### Ölçülen süre

Bu makinede (NVMe, 12 çekirdek), `ROWS=3000000` ile 2,3 GB veri, hedef `psql-cluster` imajı:

| İş | 14 → 16 | 16 → 18 |
|---|---|---|
| `pg_upgrade` (kopyalama) | 5,6 sn | 3,9 sn |
| `REINDEX` (4 metin index'i, biri trigram) | 46 sn | gerekmedi |
| `vacuumdb --analyze` | 1,1 sn | 1,2 sn |

Süreyi `REINDEX` belirler. Kopyalama ve `REINDEX` veriyle büyür; yavaş diskte daha uzun sürer. Tabloda `initdb`, sunucuyu açıp kapatma, `pg_checksums` ve `pg_amcheck` yok; kesintiyi hesaplarken ekle.

## Yedek

`backup` servisi her düğümde çalışır, yalnızca primary olan yedek alır: haftada bir tam, günde bir fark; WAL en geç 60 saniyede bir arşive gider. Saklama 4 tam yedek (yaklaşık 4 hafta). Diskte en az 6 tam yedek ve aradaki WAL için yer olsun: bozuk sayfa sürerken 4 temiz yedeğin yanında 2 bozuk durur ve WAL silinmez.

- Yeni kümede ilk tam yedek, PostgreSQL açıldıktan sonra 1-2 dakika içinde başlar. O ana kadar `db` log'unda görülen `archive command failed` ve `unable to find a valid repository` beklenir; bekleyen WAL sonra arşive gider.
- Primary değişince sıradaki yedeği yeni primary alır, ayar gerekmez.
- Yeni ya da yeniden kurulan replika verisini yedekten alır, primary'yi yormaz; yedek yoksa primary'den kopyalar.
- Yarıda kalan yedek 10 dakika sonra yeniden denenir.

Yedeklerin listesi `scripts/cluster.sh` → `h` → `4`; yedek diski 60 saniyede cevap vermezse vazgeçer. Menüsüz:

```bash
docker compose exec backup pgbackrest info
docker compose exec backup cluster.py backup-check
```

**Hemen yedek al** (riskli bir işten önce): primary'nin düğümünde `scripts/cluster.sh` → `h` → `5`. Menüsüz:

```bash
docker compose exec -T backup cluster.py backup-now < /dev/null; echo "çıkış: $?"
```

- Fark yedeği alır. Tam yedeğin süresi dolduysa ya da son tam yedek bozuksa veya terk edilmiş bir zaman çizgisindeyse tam yedek alır. Replikada yedek almaz, hata verir.
- Ctrl-C yedeği durdurmaz, konteynerde sürer; bittiğini `4` gösterir. Bitene kadar bu düğümü güncelleme, primary'yi de devretme: ikisinde de yedek yarıda kalır.
- O sırada başka bir yedek sürüyorsa yenisi alınmaz, süren yedek etkilenmez.
- Yedek bozuk sayfa içeriyorsa hata verir: [Yedek bozuk sayfa içeriyor](#yedek-bozuk-sayfa-içeriyor).
- Eski yedekleri kendisi silmez; `backup` servisi yeni yedeği görünce saklama süresini uygular.

### Geri yükleme tatbikatı

`drill` servisi ayda bir, asenkron replikada (`patronictl list`'te `Replica`), son yedeği ayrı bir volume'a geri yükler, açar, `pg_amcheck` ile denetler ve siler. Çalışan kümeye ve depoya yazmaz. Elle, herhangi bir düğümde (en iyisi asenkron replika) `scripts/cluster.sh` → `h` → `6`. Menüsüz:

```bash
docker compose exec drill drill.py now; echo "çıkış: $?"    # 0: yedek açıldı ve temiz
docker compose exec drill drill.py check                    # bu düğümdeki son tatbikat
docker compose logs drill
```

- O düğümün Docker diskinde verinin bir kopyası + 1 GB yer ister; disk %80'i geçecekse başlamaz. Sürerken disk ve NFS yükü artar.
- Ctrl-C tatbikatı durdurur ve kopyayı siler. Terminal koptuysa tatbikat sürer; `docker compose restart drill` durdurur, kopya açılışta silinir.
- Başarısız tatbikat, sıra hâlâ o düğümdeyse ertesi gün yinelenir. Uyarı **o düğümdeki** ilk başarılı tatbikatla biter, rol değişse de sürer: düzelttikten sonra **uyaran düğümde** `drill.py now` çalıştır.

| Log | Ne yapmalı |
|---|---|
| `pgbackrest verify does not call the repository ok` | üstünde `invalid` yazan yedek ya da WAL depoda bozuk. Primary'de hemen tam yedek al (`docker compose exec backup pgbackrest --type=full backup`), yinele ve log'da yeni yedeğin `valid` olduğuna bak; yedek diskini denetle. Uyarı, bozuk dosya saklama süresi dolup silinene kadar (yaklaşık 4 hafta) sürer ve o arada tatbikat geri yüklemeye geçmez |
| `restore of … failed`, `the restored server does not start`, `could not read all WAL` | neden üstündeki satırlarda; yeni tam yedek al, yinele |
| `pg_amcheck failed` | adı yazan index ya da tablo bozuk, büyük olasılıkla primary'de de. Index: `REINDEX INDEX CONCURRENTLY <ad>`, yeni yedek, yinele. Tablo: önce [Yedek bozuk sayfa içeriyor](#yedek-bozuk-sayfa-içeriyor) |
| `WAL is missing: the replay ended at …` | arşivde boşluk var, ondan sonrasına dönülemez: hemen yeni tam yedek al, yinele |
| `no room` | diskte yer aç |

### Silinemeyen ikinci yedek

Düğümler depoyu silebilir. Buna karşı **yedek diskinin makinesi** deponun salt okunur snapshot'ını 6 saatte bir alır, son 240'ını (60 gün) saklar (`docs/decisions/014-silinemeyen-yedek.md`). Snapshot aynı disktedir: diskin kaybına karşı korumaz. Depo için ayırdığın yerin üç katını ayır.

Şunlar sağlanmazsa koruma yoktur:

- Düğümlere yalnızca depo dizini açılır; üst dizin ve snapshot'lar açılmaz. NFS'te `root_squash` açık kalır (varsayılan), `no_root_squash` yazma.
- `/srv/pgbackup` **ayrı bir dosya sistemidir** (kendi diski ya da bölümü) ve içinde yalnızca depo ile snapshot'lar durur. NFS paylaşılan dizini değil dosya sistemini korur: aynı Btrfs'teki `/home` ya da `/` da düğümlere açılmış sayılır.
- Düğümlerde yedek makinesine giren SSH anahtarı ya da parola bulunmaz.

Sanal makinelerde düğümdeki root ile denendi: üst dizin ve snapshot'lar bağlanamadı. NFS dosya tanıtıcısı tahmin edilerek snapshot'taki bir dosya **okunabildi**, ama değiştirilemedi ve boşaltılamadı (`EROFS`). Koruma snapshot'ın salt okunur olmasından gelir; içeriği gizleyen, yedeğin şifresidir.

**ZFS ya da NAS (TrueNAS, Synology):** cihazın kendi zamanlanmış snapshot'ını aynı aralık ve saklama süresiyle aç; yukarıdaki koşullar aynıdır. Denenmedi.

**Btrfs:** yedek makinesinde, root olarak. Depo ayrı bir subvolume olmalı; var olan düz dizin sonradan snapshot'lanamaz.

```bash
btrfs subvolume create /srv/pgbackup/repo        # NFS ile yalnızca bu açılır
chown 999:999 /srv/pgbackup/repo && chmod 750 /srv/pgbackup/repo
mkdir -m 700 /srv/pgbackup/snapshots
install -m 755 scripts/snapshot-backup.sh /usr/local/sbin/pgbackup-snapshot
```

`/etc/exports`, yalnızca üç düğümün adresiyle, sonra `exportfs -ra`:

```
/srv/pgbackup/repo 10.0.0.11(rw,sync,root_squash,no_subtree_check) 10.0.0.12(rw,sync,root_squash,no_subtree_check) 10.0.0.13(rw,sync,root_squash,no_subtree_check)
```

Snapshot'lar durursa haber gelsin diye `/etc/pgbackup-snapshot.env` dosyasına (`chmod 600`) `HEARTBEAT_URL=https://…` yaz: düğümlerinkinden ayrı bir adres, bekleme süresi 7 saat. Sonra iki birim:

```ini
# /etc/systemd/system/pgbackup-snapshot.service
[Unit]
Description=Read-only snapshot of the PostgreSQL backup repository
[Service]
Type=oneshot
EnvironmentFile=-/etc/pgbackup-snapshot.env
ExecStart=/usr/local/sbin/pgbackup-snapshot /srv/pgbackup/repo /srv/pgbackup/snapshots
```

```ini
# /etc/systemd/system/pgbackup-snapshot.timer
[Unit]
Description=Snapshot of the PostgreSQL backup repository every 6 hours
[Timer]
OnCalendar=00/6:00
Persistent=true
[Install]
WantedBy=timers.target
```

```bash
systemctl daemon-reload && systemctl enable --now pgbackup-snapshot.timer
systemctl start pgbackup-snapshot && ls /srv/pgbackup/snapshots     # ilk yedekten sonra
```

`There is no finished backup in …` ilk yedekten önce beklenir. Sonradan çıkıyorsa depo boşaltılmıştır: hiçbir snapshot silinmez, aşağıya bak.

`… is not the newest … check the clock`: makinenin saati geride ya da bir snapshot'ın adı gelecekten; hiçbiri silinmez ve nabız durur. Saati düzelt; adı gelecekte kalanı `mv` ile başka bir ada (`elle-…`) geçir, o artık kendiliğinden silinmez.

#### Depo silindiyse

1. Yedek makinesinde `systemctl stop pgbackup-snapshot.timer`. Düğümler ele geçirildiyse onları ağdan ayır; yenilerini kurarken `.env`'deki parolaları değiştir (geri yükleme onları kendiliğinden uygular), `BACKUP_CIPHER_PASS` **aynı** kalsın, yoksa yedek açılmaz; onu sonra [değiştir](#yedek-şifresini-değiştirmek).
2. Silmeden önceki bir snapshot'tan yazılabilir yeni depo çıkar. Anında olur ve snapshot'ı değiştirmez. `repo-geri` zaten varsa başka bir ad seç, yoksa kopya onun içine düşer:

   ```bash
   btrfs subvolume snapshot /srv/pgbackup/snapshots/repo-20261231T180000Z /srv/pgbackup/repo-geri
   ```
3. NFS ile eski depo yerine `repo-geri`'yi aç, düğümlerde `BACKUP_DIR`'e onu bağla.
4. [Geri yükleme](#geri-yükleme) adımları, "üç düğüm de gitti" gibi, `RESTORE_TO=latest` ile. **Veritabanı sağlamsa** geri yükleme gerekmez: düğümleri yeniden başlat ("Yedek diski bağlı değil", ikinci madde) ve hemen tam yedek al; snapshot ile o yedek arasındaki ana dönülemez.
5. Birimdeki yolu `repo-geri` yap, `systemctl daemon-reload`, zamanlayıcıyı yeniden başlat.

Lab'da depo bir düğümden tamamen silindi, küme yalnızca snapshot ve `.env` ile 41 saniyede yeniden kuruldu (küçük veritabanı, NFS'siz).

### Yedek bozuk sayfa içeriyor

`pgbackrest info` çıktısında `error(s) detected during backup`, `backup` log'unda `invalid page checksum found in file … at page …`: primary'nin diskinde bozuk bir sayfa var ve yedeğe de girdi. Böyle bir yedek geçerli sayılmaz.

- Bozuk tam yedek ertesi gün yeniden alınır. Eski temiz tam yedekler ve WAL'ları bu sürede silinmez; bozuk tam yedekler ise yenisi alınınca silinir (en eski yedek olan ya da üzerinde temiz fark yedeği duran kalır).
- Son temiz yedek 30 saati geçince `backup-check` hata verir ve `update-node.sh` durur.
- Bozuk tam yedeğe dayanan fark yedeği de bozuk sayılabilir; pgBackRest bunu log'a yazmaz, yalnızca `info` gösterir.
- Eski yedekleri `backup` servisi, kendi yedek denemesinden 10 dakika, elle alınan yedekten yaklaşık bir dakika sonra siler; son tam yedek bozukken hiçbir temiz yedek silinmez. Bu sürede `pgbackrest expire`'ı elle çalıştırma: bozukları da sayar ve temiz tam yedekleri siler.

Yeniden denemek sayfayı onarmaz. Hangi tablo olduğunu, log'daki yolun son iki sayısıyla (`base/<veritabanı>/<dosya>`) bul:

```bash
docker compose exec db psql -U postgres -Atc "SELECT datname FROM pg_database WHERE oid = <veritabanı>"
docker compose exec db psql -U postgres -d <ad> -Atc "SELECT pg_filenode_relation(0, <dosya>)"
```

Replikaların kendi kopyası çoğunlukla sağlamdır: primary'yi bir replikaya devret (primary'nin düğümünde `scripts/cluster.sh` → `9` ya da `scripts/update-node.sh --handover-only`; temiz yedek istemez), sonra yeni primary'de `docker compose exec backup pgbackrest --type=full backup`. `info` bu yedekte hata göstermiyorsa bozukluk yalnızca eski primary'nin diskindedir; o düğümün diskini denetle ve verisini yeniden kur.

### Yedek diski bağlı değil

`backup` log'unda `the repository is empty but this cluster has archived WAL before`: `BACKUP_DIR` boş görünüyor, oysa küme daha önce arşive yazmış. Yeni depo açılmaz, yedek alınmaz, `backup-check` hata verir; WAL düğümlerde bekler.

- **Konteyner başlarken disk bağlı değildi:** diski host'ta bağla, yeniden başlatma gerekmez. Bekleyen WAL bir iki dakikada, zamanı gelmiş yedek en geç 10 dakikada kendiliğinden gider. Sonradan bağlanan disk `drill` ve `monitor` içinde salt okunur **olmaz**; onlar depoya yazmaz, ama korumayı geri getirmek için uygun bir anda `docker compose restart drill monitor`.
- **Disk konteyner çalışırken değişti, koptu ya da sökülüp yeniden bağlandı:** konteyner eski bağlantıda kalır. Her düğümde, replikalar önce, primary en son (önce devret): `docker compose restart db backup drill monitor`.
- **Depo gerçekten yeniyse** (eski disk bozuldu, yeri değişti): önce üç düğümü de yukarıdaki gibi yeniden başlat, sonra primary'de bir kez `docker compose exec backup pgbackrest stanza-create`. İlk tam yedek 10 dakika içinde başlar; ondan öncesine dönülemez.
- Yeni kümede, ilk yedekten önce primary değişirse `the repository is empty` yine çıkabilir: diskin bağlı olduğunu gör, sonra aynı `stanza-create`.
- `the repository cannot be read: …`: depo orada ama okunamıyor (izin, yanlış `BACKUP_CIPHER_PASS`); neden satırda yazar. `stanza-create` çalıştırma.
- `18.7-7`'den önceki `compose.yaml` ile açılmış konteyner sonradan bağlanan diski görmez; `docker compose up -d` ile yeniden oluşturulmalı.
- Docker `not a shared or slave mount` deyip başlamazsa: `sudo mount --make-rshared /` (systemd'li sistemde zaten böyledir).

#### Bağlama noktasının altı boş olmalı

Disk bağlı değilken yerel dizinde bu kümenin eski bir deposu kalmışsa denetim onu gerçek depo sanar. `18.7-6` ya da eskisinden geçerken ve `the repository is empty` hatasından sonra her host'ta bak. Yalnızca `/mnt/kok` ile başlayan yolu kullan: **`/mnt/pgbackup`'ın kendisi gerçek depodur.** Dizin ayrı bir bölümdeyse ilk `/` yerine o bölümü yaz.

```bash
sudo mkdir -p /mnt/kok && sudo mount --bind / /mnt/kok
sudo ls -A /mnt/kok/mnt/pgbackup                              # boş olmalı
# yalnızca boş değilse:
sudo mkdir /mnt/kok/root/yerel-depo
sudo mv /mnt/kok/mnt/pgbackup/{archive,backup} /mnt/kok/root/yerel-depo/
# her durumda:
sudo chown root:root /mnt/kok/mnt/pgbackup && sudo chmod 755 /mnt/kok/mnt/pgbackup
sudo umount /mnt/kok
```

Taşınan depo `/root/yerel-depo`'da kalır ve kendiliğinden silinmez. İçinde disk bağlı değilken arşivlenen WAL'ın tek kopyası olabilir.

### WAL arşivi takıldı mı

Önce primary'de, sonra replikalarda bak; arşiv replikada da takılabilir ve orada da `pg_wal` büyür:

```bash
docker compose exec db psql -U postgres -xc "SELECT last_archived_wal, last_archived_time, last_failed_wal, last_failed_time FROM pg_stat_archiver"
docker compose exec db psql -U postgres -Atc "SELECT count(*) FROM pg_ls_archive_statusdir() WHERE name LIKE '%.ready'"
docker compose logs --since 10m db | grep -E 'ERROR: \[|archive: '
```

`last_failed_time`, `last_archived_time`'dan yeniyse ve bekleyen (`.ready`) sayısı artıyorsa arşiv takılmıştır: o andan sonrasına geri dönülemez ve `pg_wal` büyür.

- **`archive: skipped …` satırı:** sorun değil. Failover'dan sonra bir düğümde, eski zaman çizgisinin bittiği segmentin bayat kopyası kalabilir. Arşivde aynı adla başka bir kopya varsa bu kopya gönderilmez; o noktaya kadarki WAL yeni zaman çizgisinin segmentinde vardır.
- **`[045]` hatası, ardından `skipped` yok:** kümenin geçmişinde gereken bir segment arşivdekinden farklı. Dosyayı ya da `.ready` kaydını silme; iki ayrı küme aynı `BACKUP_DIR`'e yazıyor olabilir, önce onu denetle.
- **Başka hata:** çoğunlukla `BACKUP_DIR` bağlı değil, dolu ya da yazılamıyor. Giderilince bekleyen WAL kendiliğinden gider.
- **Replikalarda `archive command failed`:** arşiv kapalıyken beklenir. Her düğüm, arşive girmemiş WAL'ı saklar (`docs/decisions/010-wal-replikada-bekler.md`); primary bu sırada değişse de kayıp olmaz. Karşılığı: arşiv kapalı kaldıkça **üç düğümde de** `pg_wal` büyür, disk dolmadan arşivi aç.
- **`archive: … not sent: …`:** gönderim kilidi (`archive/main/push.lock`) alınamadı ya da gönderim 5 dakikada bitmedi. `No locks available` → `BACKUP_DIR`'i NFSv4 ile bağla. `another node holds push.lock` sürüyorsa üç düğümde de takılı kalmış `pgbackrest` sürecini ara: `docker compose top db`.
- **`N WAL segments missing from the archive`:** son yedekten sonra arşivde kalıcı boşluk var; `backup` log'una yazılır ve `backup-check` yeni yedeğe kadar hata verir. `pgbackrest verify` ve `info` bunu göstermez. Hemen yeni yedek al: `docker compose exec backup pgbackrest --type=diff backup`. Boşluktan yeni yedeğe kadarki ana dönülemez.
  Yeni kurulmuş bir replika, başka düğümde hâlâ bekleyen WAL'ı da eksik sayabilir; arşiv açılınca birkaç dakikada geçer.

#### Önceden kurulmuş kümede açmak

`18.7-6` ve sonrasında yeni küme böyle kurulur. Eski kümede, **üç düğüm de** yeni imaja geçtikten sonra bir kez:

```bash
patronictl edit-config main --pg archive_mode=always
```

Sonra "Ayar değiştirmek" bölümündeki sırayla restart. Üç düğümde de `SHOW archive_mode` → `always` olmadan koruma tam değildir.

`18.7-5` ya da daha eskisine dönmeden **önce** aynı yolla `archive_mode=on` yap ve restart et; eski imaj `always` ile yedek alamaz.

## Geri yükleme

- **Bozulan tek replika:** `patronictl reinit main nodeN`. O düğümün verisini siler; adı iki kez kontrol et.
- **Yanlış silme, yanlış güncelleme:** bütün küme geçmişteki bir ana döner → aşağıdaki adımlar.
- **Bir ya da iki makine geri dönmeyecek:** "Ölen makineyi değiştirmek".
- **Üç düğüm de gitti:** aynı adımlar, `RESTORE_TO=latest` ile.
- **Depo da silindi ya da bozuldu:** önce [snapshot'tan yeni depo](#depo-silindiyse), sonra aynı adımlar.

Geri yüklenen küme **yeni volume'larla** açılır; eskileri silinmez. Bunu yeni bir `COMPOSE_PROJECT_NAME` sağlar. Diskte ikinci bir kopya kadar yer olmalı.

> **Çalışan kümenin `BACKUP_DIR`'ine ikinci bir küme bağlama, deneme için bile.** Yeni küme aynı arşive kendi zaman çizgisini yazar; çalışan kümenin replikaları yeniden başlayınca o çizgiye geçmeye çalışır ve açılmaz. Ayrı makinede denemek için deponun bir **kopyasını** (`sudo cp -a`) kullan.

### Önce hazırlık

**Üç düğüm de gittiyse** gerekenler: depo, saklanan `.env` ve bu proje.

1. Projeyi ve `.env`'yi yerine koy; adresler değiştiyse düzelt, `BACKUP_DIR`'i bağla.
2. `scripts/init-secrets.sh`: `.env`'deki sırlar kalır, sertifikalar yeniden üretilir. Dağıtımı "Üretim: üç makine" bölümündeki gibi yap. CA değiştiği için **istemcilere yeni `ca.crt`'yi ver**.
3. Volume'lar zaten boş olduğundan `COMPOSE_PROJECT_NAME`'i değiştirmen gerekmez.

**Geçmişteki bir ana dönüyorsan:**

1. Uygulamaları durdur ve bugünkü durumu yaz: zaman çizgisi (`TL` sütunu), son yedeğin adı ve elle değiştirilmiş ayarlar. İlk ikisi vazgeçersen ya da ilk tahmin tutmazsa gerekir.

   ```bash
   docker compose exec db patronictl list main
   docker compose exec backup pgbackrest info
   docker compose exec -T db patronictl show-config main > ayarlar.yml
   ```
2. Arşivin tam olduğunu gör; vazgeçersen bugünkü duruma yalnızca arşivden dönülür. Primary'de `backup-check` 0, birkaç saniye sonra bekleyen dosya sayısı da 0 olmalı:

   ```bash
   docker compose exec backup cluster.py backup-check
   docker compose exec db psql -U postgres -Atc "SELECT pg_switch_wal()"
   docker compose exec db psql -U postgres -Atc "SELECT count(*) FROM pg_ls_archive_statusdir() WHERE name LIKE '%.ready'"
   ```

   Değilse önce arşivi düzelt ("WAL arşivi takıldı mı"). Düzelmiyorsa son yazmaların tek kopyası eski volume'lardadır: onları silme.
3. Üç düğümü de durdur, primary en son. `-v` **kullanma**, eski volume'lar kalsın:

   ```bash
   docker compose down
   ```
4. Üç düğümün `.env`'sine aynı yeni adı yaz: `COMPOSE_PROJECT_NAME=psql-cluster-2`. Bu satır kalıcıdır. Eski volume'ların başındaki adı not et (`docker volume ls`). Lab'da ad `lab/nodeN.env`'den geldiği için komutun başına `COMPOSE_PROJECT_NAME=pg1-2` yazılır.

### Sonra geri yükle

1. İstemcileri 8. adım bitene kadar güvenlik duvarında kapalı tut (5000, 5001, 5432, 6432; düğümler arası açık kalır). node2 ve node3'te yalnızca etcd'yi aç. **`db`'yi açma**, yoksa geri yüklemek yerine boş bir küme kurabilir:

   ```bash
   docker compose up -d etcd
   ```
2. node1'de, `RESTORE_TO`'yu yalnızca bu komuta vererek (`.env`'ye yazma). `backup` servisini henüz açma: veri doğrulanmadan yedek alınmasın ve eski yedek silinmesin.

   ```bash
   RESTORE_TO='2026-12-31 14:04:00+03' docker compose up -d etcd db   # silmeden hemen önceki an
   RESTORE_TO=latest docker compose up -d etcd db                     # arşivdeki son an
   ```

   Saat farkı (`+03`) zorunludur.
3. node1'de `patronictl list main` → `Leader`, `running` olunca veriye bak. HAProxy ve PgBouncer henüz kapalıdır; yazmalar ikinci düğüm gelene kadar bekler.

   ```bash
   docker compose exec db psql -U postgres -d uygulama -c "SELECT count(*) FROM silinen_tablo"
   ```

   Yanlış ansa: "İlk tahmin tutmadıysa".
4. Veri doğruysa yedek servisini aç ve yeni yedeği bekle. Eski yedekler bundan sonra yine süresi dolunca silinir; terk edilen tam yedekler 4'lük sayıya girmez, bu yüzden birkaç hafta 3-4 tam yedek kadar fazladan yer gerekir. `--no-recreate` olmazsa `RESTORE_TO` kalktığı için veritabanı yeniden başlar. Geri dönülen andan sonra alınmış yedekler bu kümenin işine yaramaz; varsa `backup-check` `the newest backup is on a timeline this cluster has left` der ve yeni yedek 1-2 dakikada kendiliğinden alınır (lab'da 54 saniye). `backup-check` 0 dönünce devam et:

   ```bash
   docker compose up -d --no-recreate backup
   docker compose exec backup cluster.py backup-check
   ```
5. node2 ve node3'te `docker compose up -d`. Verilerini kendileri kopyalarlar.
6. node1'de kalan servisleri aç:

   ```bash
   docker compose up -d --no-recreate
   ```
7. Üç düğümde de `docker compose exec db cluster.py healthy` → 0. Elle değiştirilmiş ayarlar yeni kümede yoktur, geri ver, sonra "Ayar değiştirmek" bölümündeki sırayla restart:

   ```bash
   docker compose exec -T db patronictl edit-config main --apply - --force < ayarlar.yml
   ```
8. Roller ve parolalar da o ana döner: sonradan değiştirilen parola eski haline gelir, silinen ya da kapatılan rol yeniden girebilir. `\du` ile bak; o andan sonraki parola değişikliklerini (`\password`), `DROP ROLE`, `NOLOGIN` ve `REVOKE` işlemlerini yinele. `.env`'deki parolalar kendiliğinden uygulanır.
9. Uygulamaları aç. Eski volume'ları ancak yeni kümeden eminsen, adlarını tek tek yazarak sil.

Lab'da veritabanı küçükken node1 7-9 saniyede, üç düğüm 31 saniyede hazırdı; süre veri boyutuyla uzar.

**Ne kaybolur:** üç düğüm aniden giderse arşive girmemiş son 60 saniye kadar yazma, onaylanmış olsa da.

### İlk tahmin tutmadıysa ya da vazgeçtiysen

Her geri dönüş yeni bir zaman çizgisi açar, sonraki geri dönüş de kendiliğinden **en yeni çizgiyi** izler. Çizgi verilmezse hata çıkmadan yanlış veriye dönülür. Yukarıdaki adımları yeni bir adla (`psql-cluster-3`) yinele ve hazırlıkta yazdığın eski çizgiyi ver:

```bash
RESTORE_TIMELINE=2 RESTORE_TO='2026-12-31 14:06:00+03' docker compose up -d etcd db
```

Silmeden önceki son duruma, yani hiç geri dönülmemiş hale gelmek için o çizginin son yedeğini de ver:

```bash
RESTORE_TIMELINE=2 RESTORE_BACKUP=20261231-112104F_20261231-112147D RESTORE_TO=latest docker compose up -d etcd db
```

**Eski volume'ları yeniden açma:** arşivde yeni çizgiler olduğundan düğümler `start failed` durumunda kalır. Onlar yalnızca depo da bozulursa diye durur.

### Açılmıyorsa

`docker compose logs db`. Hatalı deneme kendiliğinden yinelenir ve düzelmez. Komutu aynı adla yeniden çalıştırma, süren denemeyi yarıda keser: üç düğümde `docker compose down`, yeni bir proje adı, doğru değerle baştan. Geri yükleme **sürerken** düğümü yeniden başlatma. Başarısız denemenin volume'u diskte bir kopya kadar yer tutar.

| Log | Neden |
|---|---|
| `RESTORE_TO must be latest or a time with its offset` | saat farkı yok ya da biçim yanlış |
| `recovery ended before configured recovery target was reached` | verilen an arşivdeki son işlemden sonra: `latest` kullan |
| `The restore was interrupted` | geri yükleme bitmeden konteyner yeniden başladı; sürdürülürse seçilen an aşılırdı |
| `system ID is invalid` | dosyalar kopyalanırken yarıda kaldı |
| `backup timeline … is not in the history of target timeline …` | en yeni yedek başka çizgide: `RESTORE_TIMELINE`, gerekirse `RESTORE_BACKUP` ver |

**`RESTORE_TO` unutulduysa** boş, yeni bir küme açılır; `backup-check`, `the repository belongs to another cluster` hatası verir (`18.7-11` ve sonrası; daha eskisi 0 dönebilir). Lab'da depo zarar görmedi. Üç düğümde `docker compose down`, yeni bir proje adı, baştan.

## Ölen makineyi değiştirmek

Makine ya da diski **bir daha dönmeyecekse**. Dönecekse hiçbir şey yapma, açılınca kendiliğinden katılır.

- Yeni makine ölenin adını ve **aynı IP adresini** alır; adresler sertifikalarda ve üç `.env`'de yazılıdır.
- **Eski makineyi bir daha ağa bağlama**, diskini sil. İki eski makine birlikte açılır ve yeni kümeyi göremezse kendi aralarında ayrı bir küme kurup yazma kabul edebilir. Diskte veri, sertifika anahtarı ve `.env` durur; silinemiyorsa fiziksel olarak imha et, garantiye gönderme.

### Yeni makineyi hazırla

1. Proje, saklanan `.env` (`NODE_NAME` ve `NODE_IP` bu düğümün), `certs/ca.crt` ve `certs/nodeN`: "Üretim: üç makine" bölümündeki gibi, sahiplik uid 999.
2. `certs/nodeN`'in kopyası yoksa: `ca.key`'in saklandığı yerde, projenin içinde `.env`, `certs/ca.crt` ve `certs/ca.key` varken `scripts/init-secrets.sh`. Eksik sertifikaları aynı CA ile üretir; yalnızca `nodeN`'i taşı.
3. `BACKUP_DIR`'i bağla. Henüz `docker compose up` çalıştırma.

### Bir makine öldü

Küme bu sırada çalışır ve yazma sürer. Örnekte ölen node3.

1. Sağlam bir düğümde ölenin kimliğini bul (ilk sütun), çıkar, yeniden ekle:

   ```bash
   docker compose exec etcd etcdctl member list
   docker compose exec etcd etcdctl member remove <kimlik>
   docker compose exec etcd etcdctl member add node3 --peer-urls=https://<node3 IP>:2380
   ```

   **Çıkarmayı atlama:** atlanırsa etcd yine açılır ve sağlıklı görünür, ama verisini unutmuş bir üye eski kimliğiyle oy kullanır.
2. Yeni makinede, değişkeni yalnızca bu komuta vererek (`.env`'ye yazma):

   ```bash
   ETCD_CLUSTER_STATE=existing docker compose up -d
   ```

   Verisini yedekten, yoksa primary'den kendisi kopyalar.
3. Denetle. `member list` üç satır ve üçünde de `started` göstermeli; `healthy` ve `endpoint health` eksik üyeyi **görmez**. `healthy` üç düğümde de 0 dönmeli:

   ```bash
   docker compose exec etcd etcdctl member list
   docker compose exec db cluster.py healthy
   ```

Lab koşullarında, küçük veriyle, sürekli yazarken primary öldürüldü: yeni düğüm 13 saniyede sağlıklıydı, onaylanan 1778 satırın hepsi duruyordu.

### Katılma yarıda kaldıysa

Yeni makinenin etcd'si bir kez açıldıysa diskinde eski üye kimliği kalır; üye yeniden eklenince `data-dir used by this member must be removed` deyip kapanır, değişkenler de okunmaz. Yeniden denemeden önce **yalnızca yeni makinede** etcd verisini sil:

```bash
docker compose rm -sf etcd monitor     # monitor da bu volume'u kullanır
docker volume ls -q | grep '_etcd$'     # bu makinenin etcd volume'unun adı
docker volume rm <o ad>
```

Bir makine öldüyse sonra 1. adımdan (çıkar, ekle) yinele. Sağlam bir düğümde çalıştırma.

### İki makine öldü

etcd çoğunluğu yitirdiği için sağ kalan düğüm yazma kabul etmez. İkisinden biri geri gelebilecekse **onu bekle**: çoğunluk döner, aşağıdakilere gerek kalmaz. Örnekte sağ kalan node1.

**Önce ikisinin de kapalı olduğunu makinelerin başında gör** (konsol, iLO, hipervizör, güç kablosu); kendiliğinden de açılmasınlar. node1'den ping yetmez: node1'in ağı kopmuşsa da görüntü aynıdır, öteki ikisi çalışmayı sürdürür. O durumda 2. adım ikinci bir küme kurar ve veriler ayrışır. Emin değilsen burada dur.

1. **Hangi satırlar tehlikede?** Sağ kalan düğümde:

   ```bash
   docker compose exec etcd etcdctl get --consistency=s /service/main/sync --print-value-only
   ```

   | node1 | Kayıp |
   |---|---|
   | `leader` ya da `sync_standby`, **ve** ötekiler ölene kadar açık ve onlara bağlıydı | yok: onaylanan her satır bu düğümde |
   | öteki her durum | son anda onaylanmış, bu düğüme ulaşmamış ve arşive girmemiş satırlar |

   Bu kayıt node1'in kendi kopyasıdır, **eski olabilir**: node1 daha önce koptuysa ya da kapandıysa öteki ikisi onsuz yazmayı sürdürmüş, kayıt değişmemiştir. Ötekilerin ölüm saatinden önce kopma ya da yeniden başlama var mı, son işlem ne zaman, bak:

   ```bash
   docker compose logs etcd db | grep -E 'lost leader|lost TCP streaming|starting as' | tail -50
   docker compose exec db psql -U postgres -Atc "SELECT pg_last_xact_replay_timestamp()"
   ```

   Ötekilerin ölüm saatinde kopma satırları **görünmeli**. Görünmüyorsa, daha önce kapanmamış bir kopma varsa, log o saate kadar gitmiyorsa, son işlem ölüm saatinden belirgin eskiyse ya da kayıt `sync_standby` derken sorgu boş dönüyorsa ikinci durumdasın. Yakın bir saat tek başına yetmez: kopuk düğüm de WAL'ı arşivden alır. (Eski primary'de sorgu boş döner; yalnızca log'a bak.) Kaybı kabul etmiyorsan 2. adıma **geçme**: kayıt eskiyse Patroni node1'i sormadan terfi ettirir.

   İkinci durumda replikasyon yetişiyorduysa kayıp çoğunlukla çok küçüktür; bağlantı kopuksa arşivin gerisine, yani son 60 saniye kadarına çıkabilir. Arşiv de takılıysa daha fazladır. Denemede alım 4 saniye durdurulunca o 4 saniyenin 266 satırı kayboldu. Ölen iki makinenin birinin diski okunabiliyorsa önce onu kurtarmayı dene.
2. etcd'yi tek üyeli yap. **Öteki iki makine kapalı değilse çalıştırma.** Geri alınamaz; ayarları ve yukarıdaki kaydı korur:

   ```bash
   docker compose stop db backup etcd
   docker compose run -d --name etcd-tek -e ETCD_FORCE_NEW_CLUSTER=true etcd
   docker exec etcd-tek etcdctl endpoint health     # "is healthy" diyene kadar yinele
   docker exec etcd-tek etcdctl member list         # yalnızca node1
   docker stop etcd-tek && docker rm etcd-tek
   docker compose up -d
   ```
3. `patronictl list main`: ölen düğümler yarım dakika kadar daha görünür. Sonra node1 `Leader` olur; kendiliğinden olması kayıp olmadığını **kanıtlamaz**, ölçü 1. adımdır. Olmuyor ve `Replica` kalıyorsa 1. adımdaki ikinci durumdasın; Patroni satır kaybedebileceği için kendiliğinden terfi ettirmez. Elindeki son işlemin zamanına bak, kaybı kabul ediyorsan terfi ettir:

   ```bash
   docker compose exec db psql -U postgres -Atc "SELECT pg_last_xact_replay_timestamp()"
   docker compose exec db patronictl failover main --candidate node1
   ```

   Okuma artık çalışır. Yazma, ikinci düğüm katılana kadar **bekler** (`docs/decisions/002-veri-kaybi.md`).
4. node1'de ikinci makineyi ekle:

   ```bash
   docker compose exec etcd etcdctl member add node2 --peer-urls=https://<node2 IP>:2380
   ```

   Çıktıdaki `ETCD_INITIAL_CLUSTER` değerini node2'de aynen ver; verilmezse etcd `member count is unequal` deyip açılmaz:

   ```bash
   ETCD_CLUSTER_STATE=existing ETCD_INITIAL_CLUSTER='<çıktıdaki değer>' docker compose up -d
   ```

   Eklemeyle node2'nin açılması arasında etcd çoğunluğu yoktur, arayı uzatma. node2 açılamıyorsa önce node2'de "Katılma yarıda kaldıysa", sonra 2. adımdan yinele.
5. `member list` node2'yi `started` gösterince ve `patronictl list main` node2'yi `Sync Standby`, `streaming` gösterince yazma sürer. Üçüncü makine için "Bir makine öldü" bölümündeki 1. adımın yalnızca `member add` satırını, sonra 2. ve 3. adımı uygula. Erken eklersen etcd `not enough started members` der; yeniden dene.
6. Yeni yedeği gör: `docker compose exec backup cluster.py backup-check` → 0.

## Eklenti kurmak

pgvector imajda hazır gelir. Hangi veritabanında ne kurulu, imajda ne var: herhangi bir düğümde `scripts/cluster.sh` → `e` → `1`. İmajda zaten olanlar (pgvector, pg_trgm, hstore…) için yalnızca 4. adım yeter. Aşağıdaki örnek: PostGIS.

1. Paketi bul: `scripts/cluster.sh` → `e` → `4`, paketin adı `postgresql-18-` olmadan (`cron`, `postgis-3`). Eklentinin adı paketinkinden farklı olabilir (`vector` → `pgvector`); ad tutmazsa menü onu içeren paketleri yazar. PGDG'ye geçici bir konteynerden sorar, hiçbir dosyayı değiştirmez; yazılacak `ARG EXTENSIONS` satırını ve yeni etiketi gösterir.

   Satırı `docker/Dockerfile`'a, etiketi `compose.yaml`'a yaz. İkisi üç düğümde de aynı olsun: bir kez değiştir, commit et, öteki düğümlere git ile al.

   Listedeki bir paketi yeni sürüme geçirirken sürümleri elle bul (ilk satır en yenisi):

   ```bash
   docker run --rm --user root postgres:18.7-trixie bash -c 'apt-get update -qq; apt-cache madison postgresql-18-pgvector'
   ```

   Sürümsüz ya da `*` ile yazılırsa derleme durur: düğümler başka günlerde derlenince aynı etiketle farklı sürüm alırdı. Eklenti PGDG'den başka paket de getiriyorsa (h3 → `libh3-1`; PostGIS → `postgresql-18-postgis-3-scripts`, GDAL, GEOS, PROJ) derleme, listede olmayanları yazıp durur. `e` → `4` onları satıra kendisi ekler. Elle ekliyorsan: derlemenin yazdığı sürüm apt'ın seçtiği **en yenisidir**, `-scripts` gibi eş paketlere ana paketin sürümünü ver, yoksa kitaplık ile SQL tarafı uyuşmaz ve derleme bunu görmez.

   Eklenti daha yeni bir PostgreSQL istiyorsa derleme yine durur; önce minor güncellemeyi yap.
2. **Üç düğümde de**, primary en son: `scripts/update-node.sh`.

   PGDG eski sürümleri siler. Sonraki düğümde derleme `Version ... was not found` derse sürümü yalnızca orada değiştirme; imajı güncellenmiş düğümden taşı, sonra `scripts/update-node.sh --no-build`:

   ```bash
   docker save psql-cluster:<etiket> | ssh <düğüm> docker load
   ```

   Debian'ın kendi deposundan gelen kitaplıklar denetlenmez. PostGIS gibi çok kitaplık getirenlerde imajı bir kez derleyip üç düğüme böyle taşı.
3. Yalnızca `shared_preload_libraries` isteyenlerde (pg_cron, pgAudit, TimescaleDB):
   `patronictl edit-config main --pg shared_preload_libraries=pg_stat_statements,pg_cron`, sonra yukarıdaki sırayla restart. Komut listeyi baştan yazar: önce `patronictl show-config main` ile bak, var olanları da yaz.

   pg_cron yalnızca `cron.database_name`'de yazan veritabanına kurulur (varsayılan `postgres`); başkası için aynı komuta `--pg cron.database_name=VERITABANI` ekle.
4. Primary'nin düğümünde `scripts/cluster.sh` → `e` → `2`. Veritabanını ve eklentinin adını (`postgis`) sorar, `public` şemasına kurar (kendi şemasını belirleyen, örneğin pg_cron, oraya gider). Önce üç düğüme de sorar: birinde eklenti yoksa, sürümü farklıysa ya da düğüm cevap vermiyorsa adını yazar ve kurmaz. Başka eklenti isteyeni (earthdistance → cube) PostgreSQL reddeder; önce onu kur.

   Eklentinin betiği superuser olarak çalışır. PostgreSQL'in güvenilir (`trusted`) saymadığı bir eklentide, menü sorudan önce veritabanının sahibini (`UYGULAMA_owner`) ve betiğin baktığı şemalara nesne koyabilen diğer rolleri yazar: kötü yazılmış bir betik onların koyduğu fonksiyonu superuser olarak çalıştırabilir. O rollere güvenmiyorsan kurma.

   Menüsüz, ilgili veritabanında: `CREATE EXTENSION postgis;`. Düğümleri bu yol denetlemez.

**Güncellemek:** yeni sürümlü imaj üç düğüme de kurulunca `e` → `3`. O veritabanında imajdakinden eski kalan eklentileri sayar, düğümleri denetler, onaydan sonra hepsini tek işlemde günceller (`ALTER EXTENSION ... UPDATE`); biri hata verirse hiçbiri değişmez. 50 saniyede bitmezse sunucu keser; büyük bir eklentiyi o zaman elle güncelle. TimescaleDB kendi dokümanına göre yeni bir oturumun ilk komutu olarak güncellenmek ister; onu `e` → `3`'ten önce elle güncelle: `psql -X -d VERITABANI -c 'ALTER EXTENSION timescaledb UPDATE'` (burada denenmedi). "may still take effect" yazarsa işlem senkron replikayı bekliyor olabilir: `e` → `1`'e bak. Eski sürüme yalnızca geri yüklemeyle dönülür.

Menü eklenti kaldırmaz: `DROP EXTENSION ... CASCADE` o türdeki kolonları da siler.

Sıra önemli: 3. adım 2'den önce yapılırsa kütüphanesi olmayan düğümde PostgreSQL açılmaz.
