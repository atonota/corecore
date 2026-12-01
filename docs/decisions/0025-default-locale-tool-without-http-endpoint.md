# Varsayılan dil komutu için HTTP ucu açılmaz

Karar tarihi 1 Aralık 2026 Salı günüdür. Bu karar AJA-1777 kapsamındadır.

Bu not D-9 kuralının bir istisnasıdır. Kararı Team A PO verdi. Proje sahibi kararı değiştirebilir.

## Kural

D-9 kuralı, elle başlatılan her komut için bir HTTP ucu ister.
HTTP ucu, bir programın ağ üzerinden çağırdığı sunucu adresidir.

Bu karar tek bir komutu bu kuralın dışında tutar.
`identity/keycloak/bin/set-default-locale.py` komutu için yeni HTTP ucu yazılmaz.

## Komutun işi

Komut var olan `platform` realm'inin varsayılan dilini değiştirir.
Realm, Keycloak'taki kullanıcı ve ayar grubudur.
Komut değeri realm dosyasından alır. Bu değer bugün `en` değeridir.

## Gerekçe

1. Komut Keycloak realm kaydına tek bir alan yazar. Bu alan varsayılan dildir. Alanın adı `defaultLocale` olur.
2. Keycloak bu işi kendi yönetim API'siyle zaten yapar. Komut da bu API'yi çağırır. Yapay zekâ aynı işi aynı API ile yapabilir.
3. Komut Keycloak yönetici kimliğini kullanır. Bizim yazacağımız ek bir uç bu yetkiyi ikinci bir yoldan ağa açardı.
4. Komut bir kurulum adımıdır. Komut bir kez çalışır. Komut yazdıktan sonra sonucu kendisi doğrular.

## Kapsam dışı

- Kullanıcının kendi seçtiği dil bu kararda yoktur. Komut bu dile dokunmaz.
- Keycloak'ın öteki ayarları bu kararda yoktur.
- Bu karar başka komutlara istisna vermez.

Komutun kullanımı [Keycloak kurulum belgesindedir](../../identity/keycloak/README.md#mevcut-realmde-varsayılan-dili-en-yapma).
