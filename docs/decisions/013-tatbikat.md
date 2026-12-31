# 013 - Geri yükleme tatbikatı

_Date: 2026-12-31 · Status: accepted_

## Context
Açılmayan yedek en kötü sonuçtur (`docs/PROJECT.md`), ama yedeğin açıldığı yalnızca bir kez, elle denenmişti. `backup-check` yedeğin yaşına bakar, içine bakmaz.

## Decision
Her düğümde hep açık bir `drill` servisi (`image/drill.py`) durur; yalnızca asenkron replikadaki, 30 günde bir depoyu `pgbackrest verify` ile denetler, son yedeği kendi volume'una geri yükler, bütün arşivi uygulatır, `pg_amcheck` çalıştırır ve kopyayı siler. Son başarılı tatbikat 40 günü geçince `monitor` uyarır.

## Rationale
- Asenkron replika: oradaki disk yükü ne yazmayı ne `COMMIT`'i bekletir. Asenkron replika yoksa lider olmayanlardan adı önce gelen yapar. Küme sağlıklı değilken başlamaz.
- `verify` bütün depoya, tatbikat yalnızca son yedeğe ve sonrasındaki WAL'a bakar; `pg_amcheck` ise yedeğe sağlam sayfalarla girmiş bozuk index'i bulur. Biri ötekinin yerine geçmez.
- Çalışan kümenin veri dizini servise bağlı değildir, depo salt okunur bağlıdır. Açılan kopya ağ dinlemez, arşive yazmaz, abonelik çalıştırmaz.

## Alternatives
- Host'ta cron — üç makinede ayrıca kurulur, unutulursa kimse fark etmez.
- `backup` servisinin içinde — o servise veri dizini bağlıdır; kopyayı silen kod onu görmemeli.
- Ayrı makinede tatbikat — daha gerçekçi, ama dördüncü makine ister.

## Consequences
- Asenkron replikanın Docker diskinde verinin bir kopyası + 1 GB yer gerekir; disk %80'i geçecekse tatbikat başlamadan başarısız sayılır ve haber verilir.
- Başarısızlığı, rolü değişse de olduğu düğüm bildirir; o düğümde başarılı bir tatbikat bitirir. Böylece sıra başka düğüme geçince haber kaybolmaz.
- Rol yalnızca başlarken denetlenir: tatbikat sürerken düğüm senkron replika ya da primary olursa bitene kadar `COMMIT` yavaşlayabilir. Veri kaybettirmez; `docker compose restart drill` durdurur.
- `verify` arşivdeki boşluğu hata saymaz, PostgreSQL de boşluğu arşivin sonu sanır; tatbikat bu yüzden WAL'ın arşivdeki son segmente kadar uygulandığını ayrıca denetler.
- Başarısız tatbikat ertesi gün yinelenir. Yarıda kesilen (yeniden başlatma, güncelleme) başarısız sayılmaz ve o da ertesi gün yinelenir.
- Kayıt düğümde durur. Roller değişip sıra başka düğüme geçerse orada yeni bir tatbikat başlar: ayda birden çok olabilir, az olmaz.
- Kopya şifresizdir ve tatbikat sürerken diskte durur; düğümün kendi veri dizini de öyledir.
- Konteyner başladıktan sonra bağlanan yedek diski salt okunur olmaz (Linux, bağın bayrağını sonradan gelen diske geçirmez); servis yeniden başlayınca olur. `monitor` için de böyledir.
- Tatbikat uygulamanın verisinin doğru olduğunu değil, yedeğin açıldığını ve yapısının sağlam olduğunu gösterir.
