# 016 - etcd'ye ayrı disk gerekmiyor

_Date: 2027-01-01 · Status: accepted_

## Context
etcd ile PostgreSQL aynı diski paylaşır. etcd her yazmada `fsync` bekler; disk yavaşlarsa Patroni lider kilidini yenileyemez ve gereksiz bir devralma başlayabilir.

## Decision
etcd PostgreSQL ile aynı diskte kalır; Patroni ve etcd'nin süreleri değişmez.

## Rationale
Üç sanal makinede bir saat `pgbench` (RAM'in 2,5 katı veri) ve aynı anda 10 dakikada bir tam yedekle denendi. Üç düğüm ve yedek makinesi tek bir NVMe'yi başka işlerle paylaşıyordu; gerçek kurulumdan daha zor bir durum.

| Ölçülen | Sonuç |
|---|---|
| PostgreSQL lideri | değişmedi |
| etcd `fsync` | yarısı 16 ms, %95'i 128 ms, %99'u 512 ms altında; 7600 yazmanın 19'u 1 saniyeyi geçti, hiçbiri 4 saniyeyi geçmedi |
| etcd'nin kendi lideri | bir kez değişti, Patroni etkilenmedi |

Patroni etcd'yi 10 saniye dener (`retry_timeout`), kilit 30 saniye geçerlidir (`ttl`). En kötü duraklama bunun yarısından kısa kaldı.

## Alternatives
- etcd'ye ayrı disk — duraklamayı azaltır, ama her makineye ikinci disk ister ve ölçülen bir sorunu çözmez.
- etcd'nin `heartbeat-interval` ve `election-timeout` değerlerini büyütmek — etcd'nin kendi lideri daha az değişir, ama gerçekten ölen bir düğüm daha geç fark edilir. Lider değişimi Patroni'ye yansımadığı için gerekmedi.

## Consequences
- Ölçüm NVMe üzerindedir. **Dönen diskte ya da yavaş bir ağ diskinde denenmedi**; orada kurmadan önce aynı deneme yapılır (`docs/OPERASYON.md`, Yük altında ölçüm).
- Yük altında etcd log'unda `slow fdatasync` ve `failed to send out heartbeat on time` görülür; tek başına sorun değildir.
- Yük altında gereksiz devralma görülürse ya da `fsync`'in %99'u 1 saniyeyi geçerse bu karar yeniden açılır.
