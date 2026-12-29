# Karar notu 0047: idpass ile Corecore arasında ürün sahipliği

Karar tarihi 28 Aralık 2026 Pazartesi günüdür. Bu not ARCH-01 ve CC-P656 işleri içindir.

Proje sahibi kararları ajana bıraktı (D-10). Ajan en güvenli ve en yalın seçeneği seçti. Proje sahibi kararı değiştirebilir.

Bu not üç notu düzeltir ve birleştirir:

- [0028 numaralı not](0028-idp-pass-frappe-layer.md): bağımlılık yönü ve adresler.
- [0038 numaralı not](0038-idpass-organization-membership-source.md): kuruluş üyeliğinin kaynağı.
- [0046 numaralı not](0046-identity-provider-and-console.md): varsayılan giriş ve paneldeki Kimlik bölümü.

## Sorun

Notlar sahipliği farklı sözlerle anlatıyordu.

- 0028, ticari katmanı (G-166, P2) idpass'in giriş bağına karıştırıyordu.
- Geliştirici yönergesi "corecore şirket üyeliğini denetler" diyordu. 0038 ise üyeliğin kaynağını idpass yaptı.
- Kodda giriş modülü (`identity/sign_in.py`) Kimlik bölümünün dosyasını (`identity/console.py`) içe aktarıyordu. Bu dosya idpass müşterilerini, uygulamalarını ve kullanımını okur. Böylece giriş kodu idpass'in ticari kısmına bağlanıyordu.

## Karar: her konunun tek sahibi vardır

| Konu | Sahip | Açıklama |
| --- | --- | --- |
| Giriş | idpass | OIDC ile doğrular. OIDC, uygulamaların girişi doğruladığı ortak kuraldır. |
| Hesap | idpass | Kişinin `(issuer, sub)` kimliği idpass'ten gelir. |
| Kuruluş üyeliği | idpass | Esas kayıt idpass'tedir. Corecore'daki kayıt yalnız yansımadır (0038). |
| Kiracı (tenant) | Corecore | Kiracı, kendi sitesi ve verisi olan müşteridir. Site, şirket ve modül listesi Corecore'dadır. |
| Kayıt izinleri | Corecore | Rol, şirket ayrımı ve kayıt izni Corecore'da denetlenir. |
| idpass müşteri kaydı (CRM) | idpass | CRM, müşteri ilişkileri kaydıdır. idpass'in kendi müşterileri ve uygulamaları idpass'te kalır. |
| idpass aylık gelir (MRR) ve kullanım | idpass | MRR, düzenli aylık gelirdir. Paket, kullanım ve tahsilat idpass'in işidir. |

Bu tablonun sonuçları şunlardır:

1. Corecore üyeliği idpass'ten okur. Üyeliği kendisi açmaz ve değiştirmez.
2. idpass Corecore kiracısına ve kayıt iznine karar vermez. Token'daki kuruluş bilgisi Corecore'da izin vermez (G-77).
3. Modüller birbirine yalnız açık sözleşmeyle erişir. Sözleşme `dev/module-boundaries.json` dosyasındadır.

## Karar: ticari kullanım giriş bağımlılığı değildir

Corecore'un idpass'e iki ayrı bağı vardır.

| Bağ | Ne için | Kesilirse |
| --- | --- | --- |
| Giriş bağı | Giriş, hesap ve üyelik | Giriş durur. Acil yol 0046'dadır. |
| Ticari bağ | Paneldeki Kimlik bölümü: müşteri, uygulama ve kullanım (CRM ve MRR) | Yalnız bu bölüm kapanır. Giriş sürer. |

- Giriş kodu ticari bağın koduna bağlanmaz.
- Kimlik bölümünün adresi ve giriş kapsamı `identity/console_address.py` dosyasındadır. Giriş yalnız bu dosyayı okur.
- Bölümün işlemleri `identity/console.py` ve `api/identity_console.py` dosyalarındadır.
- `dev/module-boundaries.json` içindeki `separated_imports` listesi bu ayrımı denetler. Giriş dosyası bu iki dosyayı içe aktarırsa `dev/check_boundaries.py` `SEPARATED` hatası verir.
- 0028'deki üçüncü açık soru böyle kapanır. idpass'in tahsilatı Corecore girişine bağlı değildir. idpass ticari katmanı SDK ile kullanırsa bu, idpass'in kendi sitesinde olur.

Bir bağ hâlâ vardır. Kimlik bölümü açıkken giriş `aud-identity-console` kapsamını ister. Keycloak bu kapsamı bilmezse girişi reddeder. Kurulum sırası 0046'nın 3. bölümündedir. Sorun çıkarsa `identity_console_url` ayarı silinir ve giriş hemen düzelir.

## Kapsam dışı

- Üçüncü taraf kaynakları değişmedi.
- Başka kimlik sağlayıcısı, Marketplace ve toptan taşıma bu notun işi değildir.

## Testler

- `apps/platform_core/platform_core/tests/test_arch_01.py`: Yalıtılmış örnekte giriş dosyasının Kimlik bölümünü içe aktarmasını reddeder. Gerçek kodda giriş yalnız adres dosyasını okur. Bu notun sahiplik tablosunu ve karar numaralarının tekliğini denetler.
- `apps/platform_core/platform_core/identity/tests/test_identity_console.py`: İki kurumu ve yetkisiz rolü sınar. İkinci kurumun yöneticisi ilk kurumun kaydını göremez. Bölüm kapalıyken giriş değişmez.
