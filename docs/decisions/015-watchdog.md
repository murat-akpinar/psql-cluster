# 015 - Watchdog kullanılmıyor

_Date: 2027-01-01 · Status: accepted_

## Context
Patroni donar ama PostgreSQL çalışmayı sürdürürse kilit düşer, başka düğüm terfi eder ve bir süre iki primary olur. Watchdog, Patroni'den ses gelmeyince makineyi yeniden başlatarak bunu önler.

## Decision
Watchdog açılmaz; onaylanmış yazmayı bu durumda da strict senkron replikasyon (002) korur.

## Rationale
Terfi edebilen tek düğüm senkron replikadır. Terfi edince eski primary'nin beklediği onay gelmez, orada `COMMIT` dönmez. Üç sanal makinede sürekli yazarken denendi:

| Deneme | Eski primary | Yeni primary | Onaylanan satır | Eksik |
|---|---|---|---|---|
| Ağ kablosu çekildi | hiçbir yazma onaylanmadı, 11 saniyede kapandı | 41 saniyede | 38 | 0 |
| Patroni donduruldu (`SIGSTOP`) | terfiden sonra hiçbir yazma onaylanmadı; Patroni çözülünce kapandı | yaklaşık 35 saniyede | 103 | 0 |

İkisinde de eski primary `pg_rewind` ile kendiliğinden replika oldu.

## Alternatives
- `softdog` — çekirdek modülü ve container'a `/dev/watchdog` ister; makineyi, üzerindeki etcd ile birlikte yeniden başlatır. Yük altında yavaşlayan bir düğüm gereksiz yere kapanabilir.
- Donanım watchdog'u (iLO, iDRAC) — makineye özel; bu depo ortak bir ayar veremez.

## Consequences
- Donmuş primary'ye **doğrudan 5432'den** bağlı istemci, Patroni çözülene kadar eski veri okuyabilir. HAProxy, yanıt vermeyen düğümü düşürür.
- Yanıt beklerken iptal edilen `COMMIT` başarılı görünür ama kaybolabilir (`docs/OPERASYON.md`, Devralmada istemci); watchdog olsa bu pencere kısalırdı.
- 002 gevşetilirse (strict kapatılırsa) bu karar geçersizdir, watchdog yeniden değerlendirilir.
