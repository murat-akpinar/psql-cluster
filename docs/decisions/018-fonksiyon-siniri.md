# 018 - Fonksiyon sınırının istisnaları

_Date: 2027-01-01 · Status: accepted_

## Context
`.claude/rules/security.md` bir fonksiyona en çok 50 satır ve 5 parametre izin verir. Faz 4'ün güvenlik incelemesi sınırı aşan eski yerler buldu: `check-upgrade.sh` içindeki `database_sql` (84 satır) ve `collation_sql` (61 satır) ile testlerdeki beş yardımcı. Hiçbiri hata ya da açık değil.

## Decision
İki yer sınırdan muaftır:
- Gövdesi yalnızca tek bir SQL sorgusu olan kabuk fonksiyonu, satır sınırından.
- Testlerde, fazla parametrelerinin varsayılan değeri olan yardımcı, parametre sınırından.

## Rationale
Sınır, dallanan kodu okunur tutmak içindir. Tek sorguda dal yoktur, bölmek bağlı CTE'leri birbirinden ayırır. Test yardımcısında çağıran yalnızca denediği durumu adıyla yazar; parametreleri bir nesnede toplamak bunu kısaltmaz.

## Alternatives
- SQL'i `.sql` dosyalarına taşımak — betik tek dosya olmaktan çıkar, sorgular aynı uzunlukta kalır.
- Test yardımcılarını nesnelere bölmek — çalışan testler yalnızca biçim için değişir.

## Consequences
- Dalı ya da döngüsü olan her fonksiyon için sınır sürer.
- Sınırı denetleyen otomatik bir araç yok; faz kapanışındaki inceleme bakar.
