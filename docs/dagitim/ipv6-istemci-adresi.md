# IPv6 istemcinin gerçek adresi Caddy'ye ulaşsın: çözüm planı

Bu belge AJA-507 işinin planıdır. İş AJA-504 işinin 3. parçasıdır.

Bu belge yalnız plandır. Bu belge hiçbir sunucuyu değiştirmez. Canlı adımlar ayrı bölümdedir. Her canlı adım proje sahibinin yazılı onayını bekler.

## Sorun

Caddy, sitelerin önündeki vekildir. Vekil, isteği alıp arkadaki servise ileten programdır.

- Caddy, IPv6 ile gelen kişiyi Docker ağ geçidi adresinden görür. Ağ geçidi adresi, sunucunun Docker ağındaki kendi adresidir.
- `deploy/compose/site.caddy.template` dosyası bu durumu yazar.
- Bu yüzden adres başına konan sınırlar bütün IPv6 kullanıcılarında ortak çalışır.
- Örneğin hesap kurtarma isteğinin sınırı bir adres için saatte 5 istektir. Bir saldırgan bu 5 isteği harcarsa bütün IPv6 kullanıcıları bir saat bekler.
- Keycloak'ın e-posta bağlantısı sınırı da aynı sorunu yaşar. `docs/decisions/0003-keycloak-extensions.md` dosyası bunu yazar.

## Sorunun nedeni

Kenar vekili Caddy kabıdır. Kap, Docker'ın çalıştırdığı yalıtılmış programdır.

- `deploy/compose/edge.yaml` dosyası 80 ve 443 portlarını kaba yönlendirir.
- Kap yalnız `atonota-edge-<ortam>` ağlarına bağlıdır. `remote/apply` betiği bu ağları `docker network create` komutuyla açar.
- Bu ağların IPv6 adresi yoktur.
- Bu durumda Docker, IPv6 isteğini `docker-proxy` aracıyla karşılar. Bu araca `userland-proxy` da denir.
- Araç isteği kaba IPv4 ile yeniden gönderir. Kap da isteği ağ geçidi adresinden görür.

Ağın IPv6 adresi olursa Docker isteği adres çevirisiyle kaba iletir. Adres çevirisi, paketin hedefini değiştirip kaynağını koruyan güvenlik duvarı kuralıdır. O zaman Caddy kişinin gerçek IPv6 adresini görür.

## Seçenekler

1. Kenar ağına IPv6 adresi verin. Bu plan bu seçeneği önerir.
   - Değişiklik yalnız kenar ağlarını etkiler.
   - Docker 27 ve sonraki sürümlerde `ip6tables` ayarı kendiliğinden açıktır. Bu ayar IPv6 güvenlik duvarı kurallarını Docker'a kurdurur.
   - Docker 27 ve sonraki sürümler IPv6 alt ağını kendisi seçebilir. Alt ağ, ağa ayrılan adres aralığıdır.
2. Seçenek 1 sonuç vermezse `userland-proxy` aracını kapatın.
   - Bu ayar `/etc/docker/daemon.json` dosyasına yazılır.
   - Ayarın değişmesi Docker'ın yeniden başlamasını ister. Sunucudaki bütün kaplar kısa süre durur.
3. Son çare olarak Caddy kabını `network_mode: host` ile çalıştırın.
   - Bu seçenek kapı sunucunun ağına doğrudan bağlar.
   - Depodaki testler bu ayarı bugün reddeder. Örneğin `deploy/tests/test_network_boundary.py` böyledir.
   - Bu seçenek ayrı bir tasarım kararı ister.

Sunucudaki Docker sürümü bu depoda yazılı değildir. Sürüm canlı adımda okunur. Sürüm 27'den eskiyse seçenek 1 için `daemon.json` ayarı da gerekir.

Alpha sunucusu `loopback` kipinde çalışır. Bu kipte sunucunun kendi vekili gerçek adresi `X-Forwarded-For` başlığına yazar. Bu yüzden sorun yalnız `public` kipteki sunucularda vardır.

## Depodaki adımlar

Bu adımlar yalnız depoyu değiştirir. Hiçbiri sunucuya bağlanmaz. Bu adımlar ayrı bir PR'da yapılır. O PR canlı adım 1'in sonucunu bekler.

1. `remote/apply` betiğine bir ortam ayarı ekleyin.
   - Ayarın adı `ATONOTA_EDGE_IPV6` olsun. Varsayılan değer `0` olsun.
   - Değer `1` ise betik kenar ağını `docker network create --ipv6` ile açsın.
   - Örneğin yalnız deneme sunucusunun ortam dosyası `ATONOTA_EDGE_IPV6=1` taşısın.
2. Var olan ağı denetleyin.
   - Ayar `1` ise ve ağda IPv6 yoksa betik dursun.
   - Betik ağı kendisi silmesin. Ağı silmek kesinti doğurur. Bu kararı bir kişi verir.
3. Kimlik servisinin güvendiği alt ağ listesini denetleyin.
   - IPv6 açılınca ağın iki alt ağı olur. Biri IPv4, öteki IPv6 alt ağıdır.
   - `settings.py edge-trust subnet` komutu iki alt ağı virgülle birleştirir. IPv6 alt ağı en çok /64 olabilir.
   - Bu davranışı bir testle sınayın.
4. `deploy/tests/test_remote.py` dosyasına testler ekleyin. Testler sahte `docker` komutunu kullanır.
   - Ayar `1` ise `--ipv6` bayrağı gönderilmelidir.
   - Ayar `0` ise komut bugünkü gibi kalmalıdır.
   - IPv6'sız var olan ağda betik durmalıdır.
5. Canlı adım 4 başarılı olunca `deploy/compose/site.caddy.template` açıklamasını güncelleyin.
   - Docker'ın `172.16.0.0/12` adresleri yine özel sayılmaz. Bu kural değişmez.

## Canlı sunucudaki adımlar

Bu adımları DevOps sorumlusu yapar. Ajan bu adımları yapmaz. Proje sahibi 26 Kasım 2026 Perşembe günü bir karar verdi. Karar şudur: IPv6 ağ ayarı önce deneme sunucusunda yapılır. Sonuç doğrulanınca prod ortamına uygulanır (AJA-507).

1. **CANLI ADIM.** Deneme sunucusunda Docker ayarlarını okuyun. Bu adım proje sahibinin yazılı onayını bekler.
   - `docker version` komutuyla sürümü okuyun.
   - `/etc/docker/daemon.json` dosyasını okuyun. Dosya olmayabilir.
   - `docker network inspect atonota-edge-<ortam>` komutuyla ağın IPv6 durumunu okuyun.
   - Sunucunun genel IPv6 adresi olduğunu doğrulayın.
   - Bu adım hiçbir şeyi değiştirmez. Sonucu bu belgeye yazın. Sunucu adresini depoya yazmayın.
2. **CANLI ADIM.** Gerekirse deneme sunucusunda Docker ayarını değiştirin. Bu adım proje sahibinin yazılı onayını bekler.
   - Docker 27 veya sonraki sürümdeyse bu adımı atlayın.
   - Docker sürümü 27'den eskiyse `daemon.json` dosyasına `"ip6tables": true` ve `"experimental": true` yazın.
   - Docker yeniden başlar. Sunucudaki bütün kaplar kısa süre durur. Adımı bakım zamanında yapın.
3. **CANLI ADIM.** Deneme sunucusunda kenar ağını IPv6 ile yeniden kurun. Bu adım proje sahibinin yazılı onayını bekler.
   - Önce depodaki adımların PR'ı birleşmiş olmalıdır.
   - Ortam dosyasına `ATONOTA_EDGE_IPV6=1` yazın.
   - Kenar vekilini ve ortamın kaplarını durdurun.
   - Eski `atonota-edge-<ortam>` ağını silin.
   - Sürümü `bin/deploy` ile yeniden gönderin. `remote/apply` ağı IPv6 ile açar.
   - Bu adım sitede kesinti doğurur.
4. **CANLI ADIM.** Deneme sunucusunda sonucu doğrulayın. Bu adım proje sahibinin yazılı onayını bekler.
   - Doğrulama yolu "Doğrulama" bölümündedir.
   - Sonuç olumsuzsa "Geri dönüş" bölümünü uygulayın. Sonra seçenek 2'yi değerlendirin.
5. **CANLI ADIM.** Sonuç olumluysa aynı adımları prod sunucusunda yapın. Bu adım proje sahibinin yazılı onayını bekler.
   - Deneme sunucusunun onayı prod için geçerli değildir. Prod için ayrı onay alın.
   - rc ve prod aynı sunucuda çalışır. Bu yüzden iki ortamın ağı birlikte değişir.

## Doğrulama

DevOps sorumlusu sonucu şöyle doğrular:

1. IPv6 adresi olan bir bilgisayardan istek gönderin. Örneğin `curl -6 https://<site adı>/` komutunu kullanın.
2. Caddy kaydını okuyun. Kayıttaki `remote_ip` alanı isteği gönderen bilgisayarın IPv6 adresi olmalıdır.
3. `remote_ip` alanı Docker ağ geçidi adresi olmamalıdır.
4. Aynı denemeyi IPv4 ile yapın. Örneğin `curl -4 https://<site adı>/` komutunu kullanın. Gerçek IPv4 adresi görünmelidir.
5. Press masası Tailscale dışından yine 404 vermelidir. Örneğin `/app` adresini genel IPv6 ile isteyin.
6. Press masası Tailscale içinden yine açılmalıdır.
7. Sonuçları `pass` ya da `fail` olarak bu belgeye yazın. Adresleri depoya yazmayın.

## Geri dönüş

Sonuç olumsuzsa DevOps sorumlusu şunları yapar:

1. Ortam dosyasındaki `ATONOTA_EDGE_IPV6` değerini `0` yapın.
2. Kenar vekilini ve ortamın kaplarını durdurun.
3. IPv6'lı ağı silin.
4. Sürümü yeniden gönderin. `remote/apply` ağı bugünkü gibi IPv6'sız açar.
5. Docker ayarı değiştiyse `daemon.json` dosyasının eski hâlini geri koyun. Docker'ı yeniden başlatın.

Geri dönüşte de kesinti olur. Bu yüzden geri dönüş de onaylı bakım zamanında yapılır.

## Durum

- Plan 23 Aralık 2026 Çarşamba günü yazıldı.
- Canlı adımların hiçbiri yapılmadı.
- Proje sahibinin onayı bu PR ile istenir.
