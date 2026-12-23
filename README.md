# corecore

corecore, Frappe 16 ile SaaS (Software as a Service — hizmet olarak yazılım) uygulamaları geliştirmek için ortak bir temeldir.
Her şirketin ayrı bir sitesi ve veritabanı vardır.

## SDK (Software Development Kit — yazılım geliştirme kiti)

[Modül kaydı, alan izinleri ve arayüz üretimi](apps/platform_core/platform_core/sdk/README.md) için örnekleri açın. Yerel davranış testleri için depo kökünden aşağıdaki komutları çalıştırın.

```bash
cd apps/platform_core
python3 -B -m unittest platform_core.sdk.test_sdk platform_core.sdk.test_genui
```

## İki ürün, iki sorumluluk

[Ürün planında](https://karacaismail.github.io/frappesetup/) iki ürün vardır. Her ürünün kendi görev listesi vardır.

| Ürün | Yanıtladığı soru | Kapsam |
| --- | --- | --- |
| [corecore](https://karacaismail.github.io/frappesetup/corecore/) | Hangi şirkette ne yapabilirim? | Şirket kurulumu, verilerin ayrılması, üyelik, izinler, yedekleme ve abonelik |
| [idpass](https://karacaismail.github.io/frappesetup/idpass/) | Kimliğimi nasıl doğrularım? | Keycloak ile giriş, hesap kurtarma, ek doğrulama ve oturum kapatma |

Örneğin bir çalışan idpass ile giriş yapabilir. corecore, çalışanın üyesi olmadığı şirketin kayıtlarını açmaz.

Kullanıcı kimliğini idpass doğrular.
Frappe siteye bağlı oturumu yönetir. corecore üyeliği ve izinleri denetler.
Geliştirme sırasında kimlik doğrulama yanıtını yalnız testte taklit edin.
Görevler her üründe beş aşamaya ayrılır. Bir aşamadan tek bir görev seçin.
Görevin amacı, uygulama adımları ve iki kabul ölçütü aynı sayfadadır.
Örneğin [üye daveti](https://karacaismail.github.io/frappesetup/tasks/CC-08/) corecore kapsamındadır.
[Yönetici girişinde ek doğrulama](https://karacaismail.github.io/frappesetup/tasks/ID-09/) idpass kapsamındadır.
Plan ürünün hedeflerini anlatır. Tamamlanan değişiklikleri depo geçmişinde bulabilirsiniz.

## Ürün adresleri

- Ürünün ve teknik web sitesinin adresi `corecore.dev` olur.
- Müşteriye dönük tanıtım sitesi için `corecore.app` ayrıldı.
- idpass giriş ekranının adresi `login.idpass.dev` olur.
- Uygulamalar idpass hizmetine `api.idpass.dev` adresinden bağlanır.

## Kod nerede?

| Yapacağınız iş | Başlangıç noktası |
| --- | --- |
| Üyelik ve erişim kurallarını inceleyin. | [Şirket uygulaması](apps/platform_core/platform_core/) |
| Şirket kurulumunu ve planları inceleyin. | [Press eklentisi](apps/press_tr/) |
| Giriş ekranını ve kimlik ayarlarını inceleyin. | [idpass geliştirici kaynakları](https://karacaismail.github.io/frappesetup/idpass/#rules) |
| Kullanıcı bilgilerinin nasıl aktarıldığını inceleyin. | [Hesap eşitleme](identity/identity_sync/) |
| Uygulamanın aldığı ve gönderdiği verileri inceleyin. | [İstek ve yanıt tanımları](contracts/) |

## Yerel deneme

Komutları depo kökünde aynı terminalde çalıştırın.
Bu örnek Mac üzerinde Colima kullanır. Bu örnek `factory` profilini kullanır.
Yalnız deneme verisi kullanın.

1. Birbirini izleyen 10 boş bağlantı noktası seçin.
   İlk sayı 1000 ile 65526 arasında olmalıdır.
   Aşağıdaki örnek 5070 ile 5079 arasını kullanır.
2. İlk sayıyı `export PANE_PORT=5070` komutuyla ayarlayın.
3. Ortamı `dev/bin/start` komutuyla açın.
4. Komutun yazdığı adresi tarayıcıda açın.
   Örnekte adres `http://tenant1.localhost:5071` olur.
5. Testleri `dev/bin/test platform_core` komutuyla çalıştırın.
   Testler ayrı bir sitede çalışır.
6. İşiniz bitince `dev/bin/stop` komutunu çalıştırın.
   Bu komut veritabanını korur.

Yerel parolalar `dev/.env` dosyasında kalır. Bu dosyayı Git'e eklemeyin.

## Teknik belgeler

- [Proje kaydı](PROJECT-RECORD.md) sürümleri ve teknik kararları açıklar.
- [Ortak sözleşmeler](docs/contracts.md) bileşenlerin nasıl haberleştiğini açıklar.
- [Çalışma kuralları](AGENTS.md) geliştirme ve denetim adımlarını açıklar.
- [MIT lisansı](LICENSE) kodun kullanım koşullarını açıklar.
