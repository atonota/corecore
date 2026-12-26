# Türkiye sunucusundan e-Belge gönderimi

DevOps sorumlusu iki sunucuyu ayrı kurar. Her kurulum yalnız kendi şirketimizin faturalarını kabul eder.
Ana sistem, gönderimden önce kullanıcının şirket üyeliğini ve fatura iznini denetler.
Yalnız yetkili fatura uygulaması istemci anahtarını kullanır. Kullanıcı tarayıcısı bu anahtarı almaz.

## Türkiye sunucusunu hazırlayın

1. Mali mührü yalnız Türkiye sunucusuna bağlayın.
2. Gelir İdaresi Başkanlığı (GİB) ayarlarını yerel mühür yazılımına girin.
3. Mühür yazılımında `/etc/atonota/invoice/sign/gib.sock` bağlantısını açın.
4. Bağlantıya yalnız servis hesabının erişmesine izin verin.

Mühür yazılımı ayrı bir bağımlılıktır. Yazılım, yerel Unix soketinde HTTP ile `POST /invoices` alır.
Gövde tek bir UTF-8 UBL faturasıdır. UBL, faturanın XML biçimidir.
Yazılım faturayı doğrular, imzalar ve GİB'e gönderir.
Başarılı gönderimde yazılım `200` ve `{"receipt":"makbuz-numarası"}` döndürür.
Yazılım aynı fatura kimliğiyle (UUID) gelen tekrarda önceki makbuzu döndürmelidir.
Bu koşul, imzadan hemen sonra bağlantı koparsa ikinci gönderimi önler.
Bu bağlantı yoksa servis faturayı bekletir.

## İki sunucuyu yapılandırın

1. Her sunucuda ayrı bir servis hesabı kullanın. Kullanıcı ve grup numarası 1000 olmalıdır.
2. Hesaba `/var/lib/atonota/invoice` klasöründe yazma izni verin.
3. Klasöre yalnız bu hesap erişsin. Kalıcı diski ve yedeklerini şifreleyin.
4. Her sunucuda `deploy/compose/invoice.env.example` dosyasını `/etc/atonota/invoice.env` yoluna kopyalayın.
5. `INVOICE_ISSUER` alanına şirketimizin vergi numarasını yazın.
6. Türkiye sunucusunda `INVOICE_ROLE=turkey` seçin. `INVOICE_TARGET` değerini silin.
7. Türkiye sunucusunda `INVOICE_BIND` değerini özel ağ adresine ayarlayın.
8. Yalnız ana sunucudan gelen bağlantılara izin verin.
9. Ana sunucuda `INVOICE_ROLE=main` değerini koruyun.
10. `INVOICE_TARGET` alanına Türkiye servisinin HTTPS adresini yazın. Adrese portu ekleyin.

Her iki uç birbirinin sertifikasını doğrular. Her bağlantıda ayrı anahtar kullanın.
Aşağıdaki yollar `/etc/atonota/invoice` altında bulunur.

| Dosya | İçerik |
| --- | --- |
| `in/cert.pem`, `in/key.pem` | Sunucunun adresiyle eşleşen sertifika ve özel anahtar |
| `in/peer.pem` | Yalnız izin verilen istemcinin açık sertifikası |
| `out/cert.pem`, `out/key.pem` | Yalnız ana sistemde Türkiye bağlantısının istemci sertifikası ve anahtarı |
| `out/trust.pem` | Yalnız ana sistemde Türkiye sunucusunun sertifikasını doğrulayan kök sertifika |

Özel anahtarları yalnız servis hesabı okuyabilsin. Ana sunucuya mühür dosyası kopyalamayın.
Her sitede ayrı disk, anahtar ve servis kullanın. Aynı diskte tek servis çalıştırın.

## Servisleri başlatın

Önce Türkiye sunucusunda çalıştırın. Ardından ana sunucuda çalıştırın.
`PYTHON_IMAGE` için onaylı Python 3.14 imajının sabit özetli adresini kullanın.

```sh
docker build --build-arg PYTHON_IMAGE="${PYTHON_IMAGE:?}" -t invoice-relay:1 -f deploy/compose/invoice.Dockerfile deploy
docker compose --env-file /etc/atonota/invoice.env -f deploy/compose/invoice.yaml up -d
```

## Gönderimi doğrulayın

Ana uygulama yalnız faturayı gönderir. Sözleşme `contracts/invoice_relay.openapi.yaml` dosyasındadır.
Denemede yalnız test mührü ve örnek fatura kullanın.

```sh
curl --cacert ca.pem --cert client.pem --key client.key -H 'Content-Type: application/xml' --data-binary @invoice.xml https://localhost:8443/invoices
```

Sertifika olmadan bağlantı reddedilmelidir. Servis `200` döndürürse ana uygulama makbuzu kaydeder.
Servis `202` döndürürse fatura diskte bekler. Otomatik gönderim yoktur.
DevOps sorumlusu bağlantıyı düzelttikten sonra `pending` değerini `UUID` değişkenine yazar.
Ardından şu komutu ana sunucuda çalıştırır.

```sh
curl --cacert ca.pem --cert client.pem --key client.key -d '' "https://localhost:8443/retry/${UUID:?}"
```

Yanıt gelmezse özgün faturayı saklayın. Aynı dosyayı aynı kimlikle tekrar gönderin.
`409` gelirse aynı kimlikle farklı içerik gönderilmiş olabilir. Faturayı kontrol edin.
Geri dönüşte servisi durdurun. Veri klasörünü koruyun. Önceki imajı aynı ayarlarla başlatın.
