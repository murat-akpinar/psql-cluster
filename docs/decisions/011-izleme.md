# 011 - İzleme ve uyarı

_Date: 2026-12-31 · Status: accepted; sertifika denetimi 2027-01-01'den beri servislerin sunduğuna da bakar_

## Context
`healthy` ve `backup-check` yalnızca çağrılınca yanıt verir. Arşiv durunca, disk dolunca ya da bir düğüm gidince kimsenin haberi olmuyordu.

## Decision
Her düğümde hep açık bir `monitor` servisi (`image/monitor.py`) dakikada bir bakar; süren sorunu ntfy'ye yollar, isteğe bağlı olarak dışarıdaki bir nabız adresine ping atar.

## Rationale
İstenen şey uyarı, grafik değil. Var olan denetimler yeniden kullanılır; yeni makine, exporter ya da ayrı imaj gerekmez.

## Alternatives
- Prometheus + Alertmanager — grafik ve geçmiş verir, ama dördüncü makine ve bakılacak birkaç imaj daha ister; yedek denetimi yine elle yazılırdı.
- Var olan bir Prometheus'a bağlanmak — bu depo tek başına yetmez olurdu.
- Profil ile açmak — eski `.env`'lerde izleme sessizce kapalı kalırdı.

## Consequences
- Sorun 3 dakika sürünce haber verilir (yedek: ilk haber 1 saat sonra), sürerse günde bir yinelenir, 3 dakika görülmeyince bitmiş sayılır.
- Mesaj tek tek sorunların başını ve sonunu değil, denetimin o anki bütün sorunlarını yazar: `backup-check` gibi denetimler ilk bulduğu sorunu döndürür, biri ötekini gizleyince "bitti" demek yanıltırdı.
- Kümenin tamamını ilgilendireni yalnızca lider söyler; lider yoksa her düğüm söyler. Lider değişirse yeni lider sorunu yeniden bildirir; o arada biten sorunun "resolved" bildirimi gelmez. `monitor` yeniden başlayınca da böyledir.
- Uyarı kümenin dışına çıkar: sorgu metni ve kullanıcı verisi taşımaz, düğüm, veritabanı ve üye adlarını taşır.
- `monitor` ölürse ya da üç düğüm birden giderse bunu yalnızca `HEARTBEAT_URL`'nin arkasındaki servis fark eder. Uyarı gönderilemezken nabız da durur.
- ntfy'ye ulaşılamazken başlayıp biten sorun bildirilmez, yalnızca log'da kalır.
- Sertifika denetimi dosyaya bakar, servisin sunduğuna değil.
- İmaja `ca-certificates` eklendi: ntfy'ye HTTPS için.
- Geçmiş ve grafik yok; gerekirse yeni bir karar yazılır.
