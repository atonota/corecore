# Karar notu 0030: yanıt başlıkları, çerezler ve hata yanıtı altyapıyı ele vermez

- Durum: kabul edildi.
- Tarih: 22 Aralık 2026 Salı.
- Kaynak iş: AJA-5416. Bu iş beyaz etiket bulgusunun B3 maddesidir.
- Karar yetkisi: proje sahibi kararları ajana bıraktı (D-10).

Beyaz etiket, ürünün arkasındaki yazılımı dışarıya göstermemesi demektir. Çatı, uygulamanın üstüne kurulduğu yazılımdır. Kimlik sunucusu, giriş ekranını ve oturumu yöneten yazılımdır. Edge, internetten gelen isteği karşılayan ön sunucudur.

B3 bulgusunun dört maddesi vardır. Her madde aşağıda ayrı bir bölümdür. Her bölüm kararı ve kanıtı yazar.

## 1. Yanıt başlıkları

Edge, adı çatı adını içeren bütün yanıt başlıklarını siler. Büyük ve küçük harf fark etmez. Örneğin izleme açıkken eklenen istek kimliği başlığı silinir. Edge, yolları çatı adını taşıyan `Link` başlığını da siler.

İstek başlıklarına dokunulmaz. Örneğin tarayıcının gönderdiği CSRF başlığı uygulamaya ulaşır.

Bu iş PR #285 ile birleşti. Kanıt `deploy/tests/test_edge_headers.py` testidir.

## 2. Bilgi çerezleri

Çatı, giriş sonrası oturum çerezinin yanına beş bilgi çerezi yazar. Bu çerezler kullanıcı türünü, tam adı, kullanıcı kimliğini, resmi ve dili taşır. Bu beş çerez çatıya özgü bir settir. Üçü kişisel veri taşır.

Panel bu çerezlerin hiçbirini okumaz. Panel kullanıcıyı ve dili açılış verisi ucundan alır. Giriş sayfamızın betiği de çerez okumaz.

Karar şudur:

1. Bilgi çerezleri yanıta hiç yazılmaz.
2. Süzgeci edge değil, uygulama kancası uygular.
3. Oturum çerezi aynı kalır.

Uygulama kancasının nedeni şudur. Kanca, çerezi yanıta yazılmadan önce kaldırır. Çıkıştaki silme komutunu da kaldırır. Edge ise tek bir çerezi güvenli biçimde ayıklayamaz.

Kalan etki şudur. Yalnız platform yöneticisinin kullandığı çatı sayfaları bu çerezleri okur. Bu sayfalar artık genel bir kişi resmi gösterir.

Bu iş PR #287 ile yapıldı. PR açılış anında birleşmemişti. Kanıt `identity/tests/test_info_cookies.py` testidir. Test çerez adlarını yalnız SHA-256 özetiyle saklar.

## 3. Giriş yapmamış kişinin hata yanıtı

Giriş yapmamış kişi bir API hatası alırsa yanıt genel bir metin taşır. Yanıtta çatının iç sınıf adı bulunmaz. İz kaydı ve iç ileti anahtarı da bulunmaz. Durum kodu aynı kalır. Giriş yapmış kişinin hata yanıtı değişmez.

Bu iş PR #288 ile birleşti. Kanıt `shell/test_guest_error_response.py` testidir. Test yerel test sitesinde 19 durumda geçti.

## 4. Kimlik sunucusunun çerez adları

Kimlik sunucusu kendi çerezlerini yazar. Bu çerezlerin bazıları ürün adıyla başlar. Örneğin oturum, kimlik, dil ve "beni hatırla" çerezleri böyledir. Öteki çerezler yeniden başlatma ve giriş oturumu çerezleridir.

Karar şudur: çerez adları değişmez.

Gerekçeler şunlardır:

1. Sürüm 26.8.2 kaynağında çerez adları sabittir. Adlar `CookieType` sınıfının sabitleridir. Sınıf `final` tanımlıdır ve kurucusu özeldir. Adı değiştiren bir eklenti noktası yoktur.
2. Adı değiştirmek için sunucunun kodunu değiştirmek gerekir. Bu, M-4 kuralına aykırıdır. Bu kural hazır yazılımın kodunu değiştirmeyi yasaklar.
3. Edge adı değiştiremez. Edge yanıttaki çerez adını değiştirirse tarayıcı yeni adı geri gönderir. Edge bu kez isteği de değiştirmelidir. Ama edge istek başlıklarına dokunmaz.
4. İki çerez tarayıcıda betikle okunur. Biri oturum durumunu, öteki giriş oturumunun özetini taşır. Ad değişirse giriş sayfası bu çerezleri bulamaz ve giriş bozulur.

Edge bu yüzden çerezlere dokunmaz. Test `dev/tests/test_white_label_cookie_decision.py` bunu denetler. Edge ayarına çerez kuralı eklenirse test düşer.

### Kalan risk

Kalan risk orta değil, düşüktür. Nedenleri şunlardır:

1. Kimlik sunucusu çerezlere alan adı yazmaz. Bu yüzden çerezler yalnız giriş adresine gider. Panel adresi bu çerezleri hiç görmez.
2. Giriş adresinin yolları ve kimlik keşif belgesi de sunucuyu tanıtır. Bu belge, programların okuduğu açık ayar belgesidir. Çerez adını değiştirmek bu izleri kapatmaz.

Kimlik sunucusu sürüm yükseltilince bu kararı yeniden denetleyin. Örneğin yeni sürüm çerez adı ayarı getirirse ad değiştirilebilir.
