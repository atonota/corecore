# G-28: kullanıcı adına Press işlemi

Bu not G-28 kaleminin yerel kodunu ve canlı adımlarını anlatır.
Görev kimliği AJA-2498 olur. Görev AJA-2205 özelliğinin parçasıdır.

## Yerel değişiklik

Press aracı artık üç kimlik biçimi tanır.
Biçimi `press.identity` ayarı seçer.

- `own_user` kullanıcının kendi Press API anahtarıdır. Eski davranış budur.
- `service_account` ayrı servis hesabıdır. Bu hesap yalnız operasyon araçlarında çalışır.
- `delegated` kullanıcıya bağlı Press OAuth2 iznidir.

OAuth2, kullanıcının parolasını paylaşmadan sınırlı erişim vermesini sağlar.
Erişim izni, Press'in kendi OAuth2 sağlayıcısından gelir.
Frappe bu izni `Authorization: Bearer <izin>` başlığıyla kabul eder.

Kullanıcı izni şu kurallara uyar:

1. İzin yalnız bellekte durur. Diske, çıktıya ve öneri kaydına yazılmaz.
2. Yenileme izni kabul edilmez.
3. İzin tek bir Press adresine bağlıdır. Başka adres reddedilir.
4. Süresi geçen izin reddedilir. Bu durumda Press'e istek gitmez.
5. Press her araç çağrısında izni veren kullanıcıyı söyler. Kullanıcı farklıysa araç durur.
6. Onaylanan öneri kullanıcıya bağlıdır. Başka kullanıcının izniyle yürütülmez.

Keycloak girişi Press izni yerine geçmez.
Keycloak belirteci imzalı bir JWT'dir. JWT, imzalı alanlar taşıyan bir belirteç biçimidir.
Press izni ise Press sitesinin ürettiği düz bir dizgidir.
Araç JWT biçimini reddeder. Araç, Press dışındaki bir yayıncıyı da reddeder.
İzin yoksa araç API anahtarı dosyasına geri dönmez.

Kod `tools/press-ai/press_ai/delegation.py` dosyasındadır.
Testler `tools/press-ai/tests/test_delegation.py` dosyasındadır.
Testler sahte Press kullanır. Canlı Press çağrısı yoktur.

## Canlı adımlar

Canlı ortam değişikliği bu teslimin kapsamında değildir.
DevOps sorumlusu şu adımları hazırlık ortamında yapar:

1. Press'te yeni bir "OAuth Client" kaydı açın.
2. İzin türünü "Authorization Code" seçin.
3. Dönüş adresine panelin izin sayfasını yazın. Panel akışı `atonota-web` kapsamındadır.
4. İstemci sırrını yalnız sır deposuna yazın. Sırrı depoya ve rapora yazmayın.
5. Press'in erişim izni süresini kontrol edin. Süre kısa olmalıdır.
6. Ajanı `press.identity` değeri `delegated` olacak biçimde ayarlayın.
7. Ajanın `press.credentials` değerini `{"source": "delegated_grant"}` yapın.
8. Servis hesabı için ayrı ayar dosyası kullanın. O dosyada `principal` değeri `operator` olmalıdır.

## Doğrulama ölçütü

Hazırlık ortamında şu sonuçlar görülmelidir:

1. Kullanıcı izin verince ajan Press'e o kullanıcı adına bağlanır.
2. Press günlüğünde işlemi yapan kullanıcı, izni veren kullanıcıdır.
3. Süresi geçen izinle ajan hiçbir istek göndermez.
4. Kullanıcı izni Press'te iptal edince sonraki çağrı reddedilir.
5. Keycloak belirteci ile yapılan istek reddedilir.
6. Servis hesabı kullanıcı araçlarında reddedilir.
7. Ajan çıktısında ve öneri kayıtlarında izin değeri bulunmaz.

Bu denemelerin durumu `not_run` olur.
Gerçek okurla denenmedi.
