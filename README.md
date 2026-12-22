# corecore

corecore, Frappe 16 ile SaaS uygulamaları geliştirmek için ortak bir temeldir.
SaaS, müşterinin internet üzerinden hizmet olarak kullandığı yazılımdır.
Her şirketin ayrı bir sitesi ve veritabanı vardır.

## Geliştirici görevleri

[Ürün planından](https://karacaismail.github.io/frappesetup/) bir ürün ve aşama seçin.
Bir alt görev için tek bir küçük değişiklik isteği (PR) açın.
Her görevde uygulama adımları, kapsam dışı işler ve kabul ölçütleri bulunur.

- [corecore görevleri](https://karacaismail.github.io/frappesetup/corecore/) şirket kurulumu, üyelik, yetki ve aboneliği kapsar.
- [idpass görevleri](https://karacaismail.github.io/frappesetup/idpass/) Keycloak ile ortak girişi ve hesap kurtarmayı kapsar.

İlk kullanılabilir sürümde corecore kendi Frappe hesaplarını kullanır.
[Ortak giriş bağlantısı](https://karacaismail.github.io/frappesetup/corecore/#post-mvp) sonraki aşamaya aittir.
Plan, biten işlerin listesini göstermez.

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
| Giriş ekranını ve kimlik ayarlarını inceleyin. | [Keycloak](identity/keycloak/) |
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
