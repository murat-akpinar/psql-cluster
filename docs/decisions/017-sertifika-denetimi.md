# 017 - Sertifika denetimi servislerin sunduğuna da bakar

_Date: 2027-01-01 · Status: accepted · supersedes 011'in "Sertifika denetimi dosyaya bakar" sonucu_

## Context
011 yalnızca sertifika dosyasına bakılmasını yazıyordu. Dosya yenilenip servis yeniden yüklenmezse uyarı kapanıyor, servis eski sertifikayı sunmayı sürdürüyordu.

## Decision
`monitor` dosyaya ek olarak servislerin (PostgreSQL 5432, Patroni 8008) sunduğu sertifikaya da bakar; uyarı ikisi de yeni olana kadar sürer.

## Rationale
Süresi dolunca bağlantıyı kesen, dosyadaki değil sunulan sertifikadır.

## Alternatives
- Yalnızca dosya — yeniden yüklemesi unutulan yenilemeyi kaçırır.

## Consequences
- Bir servis yanıt vermiyorsa denetim "bilinmiyor" sayılır; açık sertifika uyarıları o sırada bitti sayılmaz.
- 011'in geri kalanı geçerlidir.
