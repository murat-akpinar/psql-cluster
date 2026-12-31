# 008 - Log'da kişisel veri

_Date: 2026-12-31 · Status: accepted_

## Context
PostgreSQL hata satırının `DETAIL` bölümü satır değerlerini yazar: `Key (email)=(ali@example.com) already exists.` Değer `$1` ile bağlansa da olur; `log_parameter_max_length = 0` bunu engellemez. Atılabilir bir 18.7'de denendi.

## Decision
`log_error_verbosity = terse`.

## Rationale
Tek ayarla `DETAIL` log'a hiç düşmez; istemci hatanın tamamını almaya devam eder.

## Alternatives
- Varsayılanda bırakmak — hata ayıklamak kolay kalır, e-posta ve satır içerikleri log'da durur.
- Log'u sonradan maskelemek — her veri türü için kural ister, kaçırdığı görünmez.

## Consequences
- `HINT`, `CONTEXT` ve deadlock ayrıntıları da log'dan gider; gerekince geçici açılır (`docs/OPERASYON.md`).
- Kabul edilen risk: sorgu metnine gömülü değerler, yavaş ya da hatalı sorguda yine yazılır. Uygulama değerleri `$1` ile bağlamalı.
- Kabul edilen risk: hatanın ana satırı değeri taşıyabilir, `$1` ile bağlansa da: `invalid input syntax for type bigint: "ali@example.com"`. Bunu gizleyen bir ayar yok; uygulama değerin türünü göndermeden önce denetlemeli.
- Kurulu kümede `patronictl edit-config` ile bir kez verilir.
