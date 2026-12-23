# Hesap API'si

Bu paket kimlik ürününün hesap API'sidir. Ürün adı `brand.env` dosyasındaki `PRODUCT_NAME` ayarıdır. Kişi bu API ile kendi oturumlarını görür. Kişi kendi oturumunu da kapatır. Bu iş karar notu 0024'ün 1. özelliğidir. Kaynak iş AJA-5859 kaydıdır.

Paket yalnız standart Python kitaplığını kullanır. Belirteci ortak `oidc_verify` kitaplığı doğrular.

## Yollar

API'nin iki yolu vardır. İki yol da `/v1/` ile başlar.

| Yol | Yöntem | Kapsam | İş |
| --- | --- | --- | --- |
| `/v1/sessions` | GET | `account.sessions.read` | Kişinin açık oturumlarını listeler. |
| `/v1/sessions/revoke` | POST | `account.sessions.revoke` | Kişinin bir oturumunu kapatır. |

Sözleşme `contracts/account_api.openapi.json` dosyasındadır.

## Oturum listesi

Liste her oturum için yalnız şu bilgileri verir:

- oturum kimliği,
- bu oturumun şu anki oturum olup olmadığı,
- cihaz türü,
- başlama ve son görülme zamanı,
- yaklaşık yer.

Cihaz türünü panel istemcisi belirler. Örneğin `panel-mobile=mobile` ayarı telefon oturumunu "mobile" yapar. Ayarda olmayan istemci "unknown" olur.

Yaklaşık yer bir ağ adresidir. API tam IP adresini göstermez. IPv4 adresi /24 ağı olur. Örneğin 203.0.113.45 adresi "203.0.113.0/24" olur. IPv6 adresi /48 ağı olur.

## Güvenlik kuralları

1. API kişiyi yalnız belirteçteki `(iss, sub)` çiftinden okur. Gövdedeki kullanıcı kimliğini yok sayar.
2. API belirteci her çağrıda denetler. İmzayı, hedefi (`aud`) ve panel istemcisini (`azp`) denetler.
3. Her yolun kendi kapsamı vardır. Belirteçte o kapsam yoksa API 403 döner.
4. Belirtecin oturumu kapandıysa API 401 döner.
5. Servis hesabının belirteci hesap işi yapamaz. API bu belirteçle 403 döner.
6. Kişi kendi oturumunu kapatırken yeniden giriş yapmaz.
7. Her yanıt `Cache-Control: no-store` başlığını taşır.
8. API parola özetini, doğrulama sırrını, kurtarma kodunu ve oturum belirtecini döndürmez.
9. API toplu kullanıcı listesi sunmaz.

## Denetim kaydı

API her çağrıyı `account_api.audit` kaydına yazar. Reddedilen çağrılar da yazılır. Her satır bir JSON nesnesidir. Satırda panel, kullanıcı, iş, sonuç ve zaman vardır. Satırda belirteç ve IP adresi yoktur.

## Kimlik sunucusu bağlantısı

API Keycloak'ı yalnız iç ağdan çağırır. Keycloak adresi açık internette bir adres olursa servis başlamaz. İç ağ adresine örnekler: `http://keycloak:8080`, `http://10.0.0.5` ve `http://keycloak.internal`.

API Keycloak'ı kendi servis istemcisiyle çağırır. Bu istemci başka iş için kullanılmaz. Panel istemcisi ve `site-` ile başlayan istemci kabul edilmez. `identity-sync` ve `admin-cli` istemcileri de kabul edilmez.

API Keycloak'ta yalnız iki iş yapar:

1. Bir kişinin oturumlarını okur.
2. Bir oturumu siler.

## Ayarlar

| Ortam değişkeni | Anlamı |
| --- | --- |
| `ACCOUNT_API_ISSUER` | Belirteci veren adres. |
| `ACCOUNT_API_AUDIENCE` | Belirteçteki hedef adı. Örneğin `account-api`. |
| `ACCOUNT_API_PANEL_CLIENTS` | Virgülle ayrılmış panel istemcileri. |
| `ACCOUNT_API_KEYCLOAK_URL` | Keycloak'ın iç ağ adresi. |
| `ACCOUNT_API_REALM` | Realm adı. |
| `ACCOUNT_API_CLIENT_ID` | API'nin kendi servis istemcisi. |
| `ACCOUNT_API_CLIENT_SECRET` | Bu istemcinin sırrı. Sırrı dosyaya yazmayın. |
| `ACCOUNT_API_DEVICE_TYPES` | İsteğe bağlıdır. Örneğin `panel-web=web,panel-mobile=mobile`. |
| `ACCOUNT_API_HOST`, `ACCOUNT_API_PORT` | Dinleme adresi. Varsayılan değer `127.0.0.1:8095` olur. |

## Testler

Testleri deponun kökünde şu komutla çalıştırın:

```bash
python3.14 -B -m unittest discover -s identity/account_api/tests -t identity/account_api -v
```

CI bu testleri `contract` kapısında çalıştırır. Sözleşme testi yasak bir alan bulursa düşer.

## Bilinen sınırlar

- Keycloak'ın yönetim API'si cihazın tarayıcı bilgisini vermez. Bu yüzden cihaz türü panel istemcisinden gelir.
- Yaklaşık yer bir ağ adresidir. Şehir ya da ülke adı yoktur. Konum veritabanı seçilmedi.
- Realm'e servis istemcisi eklenmedi. Realm dosyası kimlik-realm işinindir. İstemcinin yalnız oturum okuma ve silme yetkisi olmalıdır.
- Servis henüz gerçek Keycloak ile denenmedi.
- Karar notu 0024'ün metni bu depoda bulunamadı. Kurallar AJA-5859 kaydından alındı.
