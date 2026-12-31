# 014 - Silinemeyen ikinci yedek

_Date: 2026-12-31 · Status: accepted_

## Context
Depo düğümlere yazılabilir bağlıdır (004): bir düğümü ele geçiren ya da yanlış komut çalıştıran, kümeyle birlikte yedeği de silebilir.

## Decision
Yedek diskinin makinesi, deponun salt okunur snapshot'ını 6 saatte bir kendisi alır ve son 240'ını (60 gün) saklar. Btrfs'te bunu `scripts/snapshot-backup.sh` yapar; ZFS ya da NAS kendi zamanlayıcısını kullanır.

## Rationale
- Snapshot'ı alan ve silen, düğümlerin giremediği makinedir; düğümde bunun için hiçbir yetki ya da parola durmaz.
- Yeni servis, hesap ya da ücret yok. Kümenin arşivleme koduna dokunulmaz.
- Snapshot anlıktır: yedek ya da WAL yazılırken alınan da tutarlıdır (yarım yedek görülürken alınan snapshot'tan küme kuruldu).
- Yaşa göre değil sayıya göre silinir: ileri atlayan bir saat hepsini silemez; geri kalan saatte betik hiçbirini silmeden hata verir. İçinde bitmiş yedek kalmamış depoda da durur. Bu, yanlış komuta karşıdır: sahte bir dosya bırakan saldırganı durdurmaz.
- 60 gün, en yavaş bağımsız uyarıdan (40 gündür başarılı tatbikat yok) uzundur.

## Alternatives
- S3 object lock — yangına ve disk arızasına karşı da korur, pgBackRest sürümlü depodan geri yükler (`repo-target-time`). Dış hesap ve sürekli ücret ister; ikinci depo olarak eklenirse `cluster.py`'deki tek depoya göre yazılmış arşivleme, saklama ve boşluk denetimi değişir. Ev dışında kopya gerekirse ilk seçenek budur.
- Ayrı pgBackRest sunucusu — tek başına korumaz: `tls-server-auth` bir düğüme stanza'nın tamamı için yetki verir, "yaz ama silme" ayrımı yoktur. Yine snapshot gerekirdi.
- `rsync` ile ikinci dizine kopya — her dosya sisteminde çalışır, ama anlık değildir ve ikinci bir tam kopya kadar yer ister.

## Consequences
- Yedek diski Btrfs, ZFS ya da snapshot alabilen bir NAS olmalı; ext4 ve XFS'te bu koruma yoktur.
- **Snapshot aynı disktedir:** silmeye karşı korur, diskin ya da makinenin kaybına karşı korumaz.
- Silinen dosyalar 60 gün daha yer tutar: depo için ayrılan yerin yaklaşık üç katı gerekir. Depoyu doldurup boşaltan bir düğüm diski doldurabilir; `monitor` %80'de haber verir.
- Saldırıdan sonra en çok 6 saatlik WAL eksik kalır.
- Depoyu 60 gün boyunca kimse fark etmeden bozuk tutan biri iyi snapshot'ları eskitir. `backup-check` uyarısını yalnızca lider yollar, ele geçirilen lider onu susturabilir; geriye başka düğümdeki tatbikat uyarısı kalır.
- Koruma, düğümlerden yedek makinesine SSH anahtarı ya da başka bir yönetim yolu olmamasına ve NFS'te `root_squash`'a dayanır. Dizini tek başına paylaşmak sınır değildir: düğümdeki root, tahmin edilen bir NFS dosya tanıtıcısıyla aynı dosya sistemindeki başka dizinlere ulaşabilir. Bu yüzden `/srv/pgbackup` ayrı bir dosya sistemi olmalı. Lab'da depo NFS'siz, yerel bağlandı; NFS ile deneme sanal makine kutucuğundadır.
- Gizliliği korumaz: `.env`'yi okuyan, yedeği de okur.
