# Tasks

Rules:
- Every box is finished in one session and one commit. If it's big, split it.
- Every box has at least one measurable acceptance criterion.
- A box that builds on or is used by other boxes says so: `Uses:` names and signatures it relies on, `Produces:` the ones it creates. Each box starts in a fresh session, so this is how it learns its neighbours' names.
- Every box has `Run: <model>/<effort>` (main session) and `Agents:` (who checks it: `∥` parallel, `→` in order, optional `model/effort` override). `architect` picks them per box; see its rules.
- **The last box of every phase is the security and test closure.** It cannot be skipped; the next phase doesn't start until it passes.
- Acceptance commands are bash; run them with the Bash tool (Git Bash on Windows).

## Phase 1: Küme ayağa kalkar

- [x] İmaj derlenir ve lab'da üç düğüm açılır
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: `scripts/init-secrets.sh lab/common.env` iki kez çalışınca ikincisi hiçbir sırrı ve sertifikayı değiştirmez
  - Acceptance: üç düğümde `docker compose exec db cluster.py healthy` → 0
  - Acceptance: `patronictl list main`: 1 Leader, 1 Sync Standby, 1 Replica

- [x] TLS ve erişim kuralları gerçekten reddediyor
  - Produces: `scripts/check-access.sh` (primary düğümde çalışır; kurallardan biri gevşekse 1 döner)
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: TLS'siz bağlantı, ağdan superuser, sertifikasız etcd ve sertifikasız Patroni POST reddedilir
  - Acceptance: `sslmode=verify-full` ile üç HAProxy'nin 5000 portundan yazılır

- [x] Devralma veri kaybetmez
  - Produces: `scripts/check-failover.sh` (yalnızca lab; primary'yi öldürür, onaylanan bir satır eksikse 1 döner)
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: sürekli yazarken primary `docker kill` edilir → onaylanan her satır yeni primary'de
  - Acceptance: iki replika da kapalıyken yazma bekler, biri dönünce sürer
  - Acceptance: eski primary `pg_rewind` ile replika olarak döner

- [ ] İlk veri girmeden sabitlenecek ayarlar
  - Neden: `bootstrap.dcs` ve `initdb` yalnızca ilk kurulumda okunur; sonradan değiştirmek restart ya da veriyi yeniden yükleme ister
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: `pg_stat_statements` yüklü; üç düğümde `SHOW shared_preload_libraries` onu gösterir ve primary'de görünümü sorgulanır
  - Acceptance: günlük satırında kullanıcı, veritabanı ve uygulama adı var; yavaş sorgu ve uzun autovacuum günlüğe düşer
  - Acceptance: işlem açıkken boşta kalan oturum süre sınırında kapatılır
  - Acceptance: `COLLATE "tr-x-icu"` ile sıralama ç, ğ, ı, ö, ş, ü için doğru; varsayılan C.UTF-8'in bunu yapmadığı ve ne zaman gerektiği `docs/OPERASYON.md`'de
  - Acceptance: RAM ve diske göre `shared_buffers`, `effective_cache_size`, `max_wal_size`, `random_page_cost` için kısa bir tablo `docs/OPERASYON.md`'de

- [ ] HAProxy `.env`'den kapatılabilir
  - Uses: `docs/decisions/006-haproxy-istege-bagli.md`; `scripts/check-access.sh`, `scripts/update-node.sh`
  - Produces: `haproxy` compose profili, `.env.example`'da `COMPOSE_PROFILES`
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: `.env.example` ile HAProxy başlar; profil listeden çıkarılınca başlamaz ve üç düğümde `cluster.py healthy` yine 0 döner
  - Acceptance: HAProxy kapalıyken `host=<üç düğüm> port=5432 target_session_attrs=read-write sslmode=verify-full` ile primary'ye yazılır
  - Acceptance: HTTPS `8008/primary` yalnızca primary'de, `8008/replica` yalnızca replikalarda 200 döner
  - Acceptance: `scripts/check-access.sh` ve `scripts/update-node.sh` HAProxy kapalıyken de çalışır; ilki 5000 ve 5001'i atladığını yazar
  - Acceptance: `docs/OPERASYON.md`'de load balancer ayarları, çalışan kurulumda HAProxy'yi kapatma ve eski `.env`'ye `COMPOSE_PROFILES` ekleme adımı; README'ler güncel

- [ ] PgBouncer eklenir, `.env`'den kapatılabilir
  - Uses: `docs/decisions/005-pgbouncer.md`, `docs/decisions/006-haproxy-istege-bagli.md`; HAProxy 5000 portu, `COMPOSE_PROFILES`
  - Produces: `pgbouncer` compose profili, `NODE_IP:6432`
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: `COMPOSE_PROFILES=haproxy,pgbouncer` iken üç düğümde servis sağlıklı; `pgbouncer` listede yokken başlamaz ve `cluster.py healthy` yine 0 döner
  - Acceptance: HAProxy kapalıyken PgBouncer `.env`'de verilen hedefe gider; hedef de yoksa açık bir hatayla durur
  - Acceptance: 6432'ye 500 istemci bağlanıp sorgu çalıştırır; üç havuzun toplamı `max_connections` altında kalır
  - Acceptance: TLS'siz bağlantı, yanlış parola ve superuser 6432'den reddedilir; `sslmode=verify-full` ile yazılır
  - Acceptance: yeni açılan rol, PgBouncer ayarı değişmeden bağlanır
  - Acceptance: primary kapatılınca 6432'deki istemciler yeniden deneyince yeni primary'ye yazar
  - Acceptance: `.env.example`, `scripts/init-secrets.sh`, README'ler ve `docs/OPERASYON.md` (hangi iş 5000'e, hangisi 6432'ye) güncel

- [ ] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: tests pass → `python3 -B image/test_cluster.py`
  - Acceptance: lab'da duman turu: kur, primary'yi kapat, geri getir → üç düğüm `cluster.py healthy`
  - Acceptance: format and lint clean → `shellcheck scripts/*.sh image/entrypoint.sh`
  - Acceptance: imaj taraması temiz → `trivy image --severity CRITICAL,HIGH <image>`
  - Acceptance: no secret leaks → every match is looked at and none is a real value (code such as `password=payload.password` matches too; name the matches in **Verification**, a secret's value is never printed there) (Phase 1 scans the whole history, later phases start at the previous `chore: close phase` commit):
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log -p $r -- . ':!.env.example' | grep -nEi "^\+.*(password|secret|token|api[_-]?key)[a-z_]*[[:space:]]*[:=][[:space:]]*[\"']?[^\$\"'[:space:]<{][^[:space:]]{5,}" | grep -vE 'environ|getenv|process\.env'`
  - Acceptance: `security-reviewer` returns PASS on the files changed in this phase (all of `security.md`, and `web.md` and `scripts.md` if present); findings are fixed or written to a decision record. Files:
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log --name-only --format= $r | sort -u`
  - Acceptance: the re-check of the `close-phase` skill is done: review findings fixed or boxed, recurring kinds proposed as mechanisms
  - Acceptance: `.env.example` (if the project reads env variables) and `docs/MAP.md` up to date; a `MAP.md` directory line that has grown into a file list is cut back to its purpose
  - Acceptance: every `TODO` in code is done or turned into a box → `git grep --untracked -n "TODO" -- . ':!.claude' ':!docs' ':!*.md'`

## Phase 2: Yedek ve güncelleme

- [ ] Yedek alınır ve failover'dan sonra sürer
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: `pgbackrest info` tam yedek ve kesintisiz WAL aralığı gösterir
  - Acceptance: yeni replika yedekten kurulur
  - Acceptance: failover sonrası sıradaki yedeği yeni primary alır
  - Acceptance: yeni kümede ilk yedek PostgreSQL açıldıktan sonra 2 dakika içinde başlar (şimdi `backup_loop` veritabanı açılmadan hata alıp 10 dakika bekliyor; o sürede WAL arşivi de başarısız)

- [ ] Bağlanmamış yedek diski fark edilir
  - Neden: NFS bağlı değilken klasör yine vardır; `backup_loop` boş depo görünce `stanza-create` çalıştırıp yedeği sessizce yerel diske başlatır (`image/cluster.py`)
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: kurulu kümede `BACKUP_DIR` boş bir klasöre çevrilince yeni stanza oluşmaz, yedek alınmaz, hata günlüğe düşer ve `cluster.py backup-check` sıfırdan farklı döner
  - Acceptance: doğru depo geri gelince yedek ve WAL arşivi elle müdahale olmadan sürer
  - Acceptance: yeni kümede ilk stanza oluşturma hâlâ çalışır

- [ ] Geri yükleme denenir ve yazılır
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: silinen tablo, silinmeden önceki ana dönülerek geri gelir
  - Acceptance: üç düğüm de yokken yalnızca depo ve `.env` ile küme kurulur
  - Acceptance: kesin adımlar `docs/OPERASYON.md`'de

- [ ] Kalıcı olarak ölen makinenin yerine yenisi konur
  - Neden: `ETCD_CLUSTER_STATE` compose'da var ama `.env.example`'da ve dokümanda yok; boş diskle dönen düğüm etcd'ye kendiliğinden katılamaz
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Not: lab'da bir düğümün volume'ları silinecek; `docker compose down -v` önce onay ister
  - Acceptance: sürekli yazarken bir düğümün verisi silinir, etcd üyesi çıkarılıp eklenir → üç düğüm `cluster.py healthy`, onaylanan satır kaybolmaz
  - Acceptance: iki düğüm kalıcı giderse kalan tek düğümden küme yeniden kurulur; hangi satırların riskte olduğu yazılır
  - Acceptance: iki durumun kesin adımları `docs/OPERASYON.md`'de

- [ ] Düğüm düğüm güncelleme
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: sürekli yazarken üç düğüm `update-node.sh` ile güncellenir, onaylanan satır kaybolmaz
  - Acceptance: bir replika kapalıyken betik hiçbir şeye dokunmadan durur
  - Acceptance: eski etikete dönüş çalışır

- [ ] Eklenti ekleme
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: pgvector kurulur; failover sonrası yeni primary'de sorgu çalışır

- [ ] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: tests pass → `python3 -B image/test_cluster.py`
  - Acceptance: lab'da duman turu: kur, primary'yi kapat, geri getir → üç düğüm `cluster.py healthy`
  - Acceptance: format and lint clean → `shellcheck scripts/*.sh image/entrypoint.sh`
  - Acceptance: imaj taraması temiz → `trivy image --severity CRITICAL,HIGH <image>`
  - Acceptance: no secret leaks → every match is looked at and none is a real value (code such as `password=payload.password` matches too; name the matches in **Verification**, a secret's value is never printed there) (Phase 1 scans the whole history, later phases start at the previous `chore: close phase` commit):
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log -p $r -- . ':!.env.example' | grep -nEi "^\+.*(password|secret|token|api[_-]?key)[a-z_]*[[:space:]]*[:=][[:space:]]*[\"']?[^\$\"'[:space:]<{][^[:space:]]{5,}" | grep -vE 'environ|getenv|process\.env'`
  - Acceptance: `security-reviewer` returns PASS on the files changed in this phase (all of `security.md`, and `web.md` and `scripts.md` if present); findings are fixed or written to a decision record. Files:
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log --name-only --format= $r | sort -u`
  - Acceptance: the re-check of the `close-phase` skill is done: review findings fixed or boxed, recurring kinds proposed as mechanisms
  - Acceptance: `.env.example` (if the project reads env variables) and `docs/MAP.md` up to date; a `MAP.md` directory line that has grown into a file list is cut back to its purpose
  - Acceptance: every `TODO` in code is done or turned into a box → `git grep --untracked -n "TODO" -- . ':!.claude' ':!docs' ':!*.md'`

## Phase 3: Üretime hazırlık

- [ ] İzleme ve uyarı kararı
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: başarısız WAL arşivi, eski yedek, dolan disk ve eksik düğüm uyarı üretir
  - Acceptance: artan replikasyon gecikmesi, uzun süren işlem, `max_connections` sınırına yaklaşma, transaction ID yaşı (wraparound) ve checksum hatası uyarı üretir
  - Acceptance: sertifikalar bitmeden en az 30 gün önce uyarı gelir (üç düğümünki aynı gün biter)

- [ ] Uygulamanın bağlanma biçimi
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: tabloların sahibi ile uygulamanın rolü ayrı; uygulama rolü tablo silemez, başka veritabanına bağlanamaz ve bağlantı sınırını aşamaz
  - Acceptance: 30 dakikadan uzun süren sessiz sorgu ve boşta bekleyen havuz bağlantısı HAProxy'de denenir; `timeout client/server` buna göre ayarlanır ya da sınır yazılır
  - Acceptance: devralma sırasında örnek istemci yeniden bağlanır; `COMMIT` cevabı gelmeyen işlemin yazılmış olabileceği ve nasıl ele alınacağı `docs/OPERASYON.md`'de

- [ ] Geri yükleme provası düzenli ve otomatik
  - Uses: geri yükleme kutucuğunda yazılan adımlar
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: tek komut son yedeği ayrı ve geçici bir dizine açar, PostgreSQL'i başlatır, `pg_amcheck` çalıştırır ve sonucu döner; çalışan kümeye ve arşive yazmaz
  - Acceptance: depodaki bir dosya bozulunca `pgbackrest verify` ya da prova bunu yakalar
  - Acceptance: aylık çalışır; son başarılı prova 40 günden eskiyse uyarı gelir

- [ ] Silinemeyen ikinci yedek kararı
  - Neden: 004, bir düğümü ele geçirenin yedeği de silebileceğini söylüyor
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: S3 nesne kilidi, ayrı pgBackRest sunucusu ya da depo tarafında snapshot arasından seçim karar kaydında
  - Acceptance: düğümlerdeki yetkiyle ikinci kopya silinemez; küme yalnızca ondan geri kurulur

- [ ] Üç gerçek makine (VM) üzerinde kurulum
  - Run: opus/high
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: ağ kablosu çekilen primary yazmayı bırakır, yenisi terfi eder
  - Acceptance: sertifika yenileme adımları denenir ve yazılır; watchdog kararı verilir

- [ ] Yük altında kararlılık
  - Neden: etcd ve PostgreSQL aynı diski paylaşıyor; yavaşlayan disk gereksiz devralma başlatabilir
  - Run: opus/high
  - Agents: test-runner
  - Acceptance: VM'lerde, RAM'den büyük veriyle bir saat `pgbench` ve aynı anda tam yedek → lider değişmez, WAL arşivi geride kalmaz
  - Acceptance: TPS ve p95 gecikme, senkron replikasyonun bedeliyle birlikte yazılır; etcd'ye ayrı disk gerekip gerekmediğine karar verilir

- [ ] Phase closure: security and tests
  - Run: sonnet/medium
  - Agents: test-runner → security-reviewer opus/high
  - Acceptance: tests pass → `python3 -B image/test_cluster.py`
  - Acceptance: lab'da duman turu: kur, primary'yi kapat, geri getir → üç düğüm `cluster.py healthy`
  - Acceptance: format and lint clean → `shellcheck scripts/*.sh image/entrypoint.sh`
  - Acceptance: imaj taraması temiz → `trivy image --severity CRITICAL,HIGH <image>`
  - Acceptance: no secret leaks → every match is looked at and none is a real value (code such as `password=payload.password` matches too; name the matches in **Verification**, a secret's value is never printed there) (Phase 1 scans the whole history, later phases start at the previous `chore: close phase` commit):
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log -p $r -- . ':!.env.example' | grep -nEi "^\+.*(password|secret|token|api[_-]?key)[a-z_]*[[:space:]]*[:=][[:space:]]*[\"']?[^\$\"'[:space:]<{][^[:space:]]{5,}" | grep -vE 'environ|getenv|process\.env'`
  - Acceptance: `security-reviewer` returns PASS on the files changed in this phase (all of `security.md`, and `web.md` and `scripts.md` if present); findings are fixed or written to a decision record. Files:
    `r=$(git log --grep='^chore: close phase' -1 --format=%H); [ -n "$r" ] && r="$r..HEAD"; git log --name-only --format= $r | sort -u`
  - Acceptance: the re-check of the `close-phase` skill is done: review findings fixed or boxed, recurring kinds proposed as mechanisms
  - Acceptance: `.env.example` (if the project reads env variables) and `docs/MAP.md` up to date; a `MAP.md` directory line that has grown into a file list is cut back to its purpose
  - Acceptance: every `TODO` in code is done or turned into a box → `git grep --untracked -n "TODO" -- . ':!.claude' ':!docs' ':!*.md'`
