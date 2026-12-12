# Backend

Bu klasör platformun sunucu kodunu tutar. Karar sitesi deponun kökündedir. Backend ondan ayrı geliştirilir.

- Ajan talimatları [AGENTS.md](AGENTS.md) dosyasındadır.
- Seviye, sürümler ve kararlar [proje kaydındadır](PROJE-KAYDI.md).
- Bileşenlerin ortak adları [sözleşmeler](docs/sozlesmeler.md) dosyasındadır.
- Bu depo [MIT lisansı](LICENSE) ile paylaşılır.

Uygulamanın adı corecore.
Ürünün ve teknik web sitesinin adresi `corecore.dev`.
Müşteriye dönük tanıtım sitesinin adresi `corecore.app`. Bu site MVP işi değildir.

Kimlik ürününün adı idp pass. Ürün Keycloak üzerinde çalışır.
Kimlik ürününün alan adı `idpass.dev`.
Giriş ekranı `login.idpass.dev` adresinde.
Program geçidi `api.idpass.dev` adresinde.

## Yerel geliştirme ortamı

Komutları depo kökünde çalıştırın. Ortam, Colima'nın `factory` profilini kullanır.
Pane, çakışmaları önlemek için her çalışma alanına ayrı bir `PANE_PORT` verir.

1. Ortamı `backend/dev/bin/ac` ile açın.
2. Komutun yazdığı kiracı adresini tarayıcıda açın.
   Site ilk istekte yanıt vermezse birkaç saniye sonra tekrar deneyin.
3. `backend/dev/bin/test platform_core` ile kurulum testlerini çalıştırın.
4. İşiniz bitince `backend/dev/bin/kapat` ile ortamı kapatın.

Açma komutu yerel parolaları `backend/dev/.env` dosyasına yazar.
Yeni çalıştırmalarda aynı parolaları kullanır.
Kapatma komutu veritabanı birimlerini korur.

Kiracı adresinde `kiraci1.localhost` adını kullanın.
Frappe, adresin bu bölümünden siteyi seçer.
Açma komutu yerel bağlantı için SSH tünelini de başlatır.
Tüneli ayrı açmak için `backend/dev/bin/tunnel open` komutunu kullanın.
Farklı portlar gerekirse önce `backend/dev/bin/tunnel close` komutunu çalıştırın.
Sonra `backend/dev/bin/tunnel open` komutuna gereken tüm portları yazın.

Test komutu `test-platform-core.localhost` sitesini kullanır.
`allow_tests` ayarı yalnız test sitesinde açıktır.
Bu ayar Frappe'nin testleri çalıştırmasına izin verir.
[Proje kaydında](PROJE-KAYDI.md) “Denetim komutları” bölümünü açın.
