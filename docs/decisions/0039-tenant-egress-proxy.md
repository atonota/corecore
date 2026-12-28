# Karar notu 0039. Kiracı çıkış vekili

Not 27 Aralık 2026 Pazar günü yazıldı. Not bir öneridir. Kararı ürün sahibi verir.

Çıkış vekili, kiracı adına dışarıya bağlanan ara sunucudur. Kiracı, ürünü kullanan şirkettir.

## Sorun

Kiracı kapları `x-tenant-egress` tanımını kullanır. Tanım `deploy/compose/stack.yaml` dosyasındadır.

1. Kap açılırken güvenlik duvarı kuralını yazar.
2. Kap sonra `NET_ADMIN` yetkisini bırakır. Bu yetki ağ kuralını değiştirir.
3. Kural adları değil, o anki IPv4 adreslerini taşır.

Bu yüzden iki sorun çıkar:

- Bir hizmetin adresi değişirse bağlantı kesilir. Kapları yeniden başlatmak gerekir.
- Sonradan eklenen müşteri webhook adresi kurala giremez. Webhook, başka sisteme gönderilen bildirimdir.

## Seçenekler

### Seçenek 1: çıkış vekili

Kiracı isteği vekile gönderir. Vekil her istekte izin listesini okur ve adı yeniden çözer.

Güvenlik sınırı şöyledir:

- Vekil hiçbir ağ yetkisi istemez. Kiracı kapları da çalışırken yetki almaz.
- Vekil ele geçirilirse saldırgan vekilin ulaştığı her adrese ulaşır. Kiracı kaplarının kurallarını değiştiremez.
- Vekil özel ağ adreslerini reddeder. Bulut sunucusunun iç bilgi adresini de reddeder.
- Vekil şifreli bağlantının içini görmez. Yalnız adı ve kapı numarasını denetler.
- Tek vekil bütün siteleri karşılar. Bir site için açılan adres öteki sitelere de açılır.

### Seçenek 2: ayrı yetkili yardımcı

Yardımcı, `NET_ADMIN` yetkisini taşıyan ayrı bir kaptır. Adresleri yeniden çözer ve kuralı yeniler.

Güvenlik sınırı şöyledir:

- Yardımcı kiracı kabının ağ alanına girer. Yetki kap çalıştığı sürece açık kalır.
- Yardımcı ele geçirilirse saldırgan bütün çıkış kurallarını kaldırabilir.
- Beş kiracı kabının beş ayrı ağ alanı vardır. Her biri için bir yardımcı gerekir.
- Kural yine IP adresine bakar. Aynı adresi paylaşan iki hizmet birlikte açılır.
- Adres değişimiyle kuralın yenilenmesi arasında kesinti olur.
- Yardımcı düzenli aralıkla çalışmak zorundadır. Deponun zamanlanmış iş yasağı buna izin vermez.

### Karşılaştırma

| Soru | Çıkış vekili | Yetkili yardımcı |
| --- | --- | --- |
| Çalışırken ağ yetkisi gerekir mi | Hayır | Evet |
| İzin neye bakar | Ada ve kapı numarasına | IP adresine ve kapı numarasına |
| Adres değişince ne olur | Sonraki bağlantı yeni adrese gider | Yenilemeye kadar bağlantı kesilir |
| Kaç ek kap gerekir | 1 | 5 |
| Uygulama kodu değişir mi | Evet, `safe_fetch` değişir | Hayır |

## Öneri

Çıkış vekilini seçin. Vekil çalışırken yetki istemez ve ada göre karar verir.

Vekilin kodu [PR 846](https://github.com/atonota/corecore/pull/846) ile ana dala girdi. İkinci bir vekil yazmayın.

## Vekilden önce kapanacak eksikler

PR 846 kodu 27 Aralık 2026 Pazar günü okundu. Beş eksik bulundu.

1. **Müşteri webhook'u vekile uğramaz.** Uygulama webhook'u `platform_core/net/safe_fetch.py` ile gönderir.
   - Bu kod `trust_env = False` ayarını taşır ve hedefe doğrudan bağlanır.
   - Yerel denemede düz `requests` isteği vekile gitti. `safe_fetch` isteği vekile gitmedi.
   - Bu yüzden kiracının güvenlik duvarı webhook'u yine durdurur.
   - `safe_fetch` isteği vekil üzerinden göndermelidir. Adres denetimi korunmalıdır.
2. **Webhook adresi iki yerde durur.** Müşteri adresi `PLT Event Subscription` kaydına yazar. Vekil `egress_webhook_urls` site ayarını okur.
   - İki yer kendiliğinden eşitlenmez. Müşteri adres ekleyince DevOps sorumlusu ayarı da yazar.
   - Güvenli başlangıç budur. Müşteri kendi izin listesini genişletemez.
3. **Doğrudan yol açık kalır.** Güvenlik duvarı eski hizmet adreslerine de izin verir. PR'daki yorum yalnız vekile izin verildiğini söyler.
   - Yorumu düzeltin ya da doğrudan HTTPS izinlerini kaldırın.
4. **İzin listesi ortaktır.** Aynı yığında birden çok site varsa adresler ortak listeye girer.
   - Ortak liste kabul edilmiyorsa her site için ayrı vekil gerekir.
5. **DNS yolu açık kalır.** Kap, iç DNS hizmetine her adı sorabilir. Bu yolla az miktarda veri dışarı çıkabilir.
   - Bu risk bugün de vardır. Vekil bu riski kapatmaz.

İlk eksik kapanmadan müşteri webhook'u çalışmaz. Bu eksik birleştirmeden önce kapanmalıdır.

### İlk eksiğin durumu

Bu bölüm 28 Aralık 2026 Pazartesi günü eklendi. İlk eksik kodda kapandı.

- `safe_fetch` önce hedefin adresini denetler. Özel ağ adresini vekile sormadan reddeder.
- Sonra `TENANT_EGRESS_PROXY` değerindeki vekile bağlanır. Vekile IP adresini değil, adı ve kapı numarasını verir.
- Vekil kapalıysa ya da isteği reddederse istek hata verir. Kod hedefe doğrudan bağlanmaz.
- Değer boşsa kod hedefe doğrudan bağlanır. Geliştirme ortamında durum böyledir.
- `trust_env = False` ayarı kalır. Kod, genel vekil değişkenlerini okumaz.

Aynı yolu şu işler de kullanır:

- uzaktan resim alma,
- denetim kaydı gönderme,
- Frappe'nin kendi webhook kaydı, Slack bildirimi ve otomasyonun webhook adımı,
- ölçüm hizmetlerine istek. Adresleri `measurement_vendor_urls` ayarındadır.

Bu işlerin hedef adresleri de vekilin izin listesinde olmalıdır.
DevOps sorumlusu listede olmayan adresi `TENANT_EGRESS_PROXY_ALLOW` alanına yazar.
Bu alan değişince DevOps sorumlusu `tenant-egress-proxy` kabını yeniden oluşturur.
Resim adresi ve otomasyon adresi başka bir ada yönlenebilir. O adı da listeye yazın.

Deneme tek bilgisayarda yapıldı. Vekil hiçbir sunucuda denenmedi.

## alpha denemesi

alpha bugün kiracısız kiptedir. `deploy/environments/alpha.env` dosyası `ATONOTA_TENANTLESS=1` satırını taşır. Bu kipte kiracı kabı yoktur. Bu yüzden vekil bugünkü alpha'da denenemez.

Deneme şu sırayla ilerler:

1. Geliştirici denemeyi önce canlıya eş yerel ortamda yapar. Ortam `deploy/parity/` klasöründedir.
2. Ürün sahibi alpha'nın kipini değiştirip değiştirmeyeceğine karar verir. Karar olumsuzsa deneme beta'da yapılır.
3. DevOps sorumlusu ortamın yedeğini alır ve sürümü kurar.
4. DevOps sorumlusu aşağıdaki denemeleri elle yapar.

| Deneme | Beklenen sonuç |
| --- | --- |
| İzinli webhook adresine gerçek uygulama yolundan bildirim gönderin | Alıcı bildirimi alır |
| İzinli olmayan bir adrese bildirim gönderin | Vekil 403 döner. Kayıtta ad ve kapı numarası görünür |
| Vekili atlayıp izinsiz bir adrese doğrudan bağlanın | Bağlantı kurulmaz |
| İzinli bir adı özel ağ adresine yönlendirin | Vekil 403 döner |
| `169.254.169.254` adresini isteyin | Vekil 403 döner |
| `egress_webhook_urls` ayarına yeni bir adres ekleyin | Yeni adres açılır. Hiçbir kap yeniden başlamaz |
| İzinli deneme alıcısının IP adresini değiştirin | Bildirim yeni adrese ulaşır |
| Vekili durdurun | Webhook hata verir. Giriş ve e-posta çalışır |

Özel ağ adresi ve `169.254.169.254` denemelerinde isteği doğrudan vekile gönderin.
Uygulama bu adresleri vekile sormadan reddeder. Bu yüzden uygulama yolunda 403 görünmez.

Yalnız deneme verisi kullanın. Alıcı, ekibin kendi deneme sunucusu olmalıdır.

## Geri dönüş

DevOps sorumlusu önceki sürüm paketine döner. Adımlar `deploy/runbooks/rollback.md` dosyasındadır. Vekil veri yazmaz. Bu yüzden veri geri yüklemek gerekmez.

## Denenmeyenler

- Vekil hiçbir sunucuda çalıştırılmadı.
- Seçenek 2 için kod yazılmadı. Değerlendirme tasarım üzerinden yapıldı.
- PR 846 birleşti. 2, 3, 4 ve 5 numaralı eksikler açık kalır.
