# Karar notu 0034. Elektronik imza doğrulayıcısı için paket değerlendirmesi

Karar tarihi 26 Aralık 2026 Cumartesi günüdür. Bu karar CC-P320 kalemi içindir.

Bu not bir T-2 karar notudur. T-2, ürüne yeni paket ya da dış araç eklemeden önce yapılan değerlendirmedir.

Proje sahibi kararları ajana bıraktı (D-10). Ajan en güvenli ve en yalın yolu seçti. Proje sahibi kararı değiştirebilir.

## Sorun

Uygulamaya yüklenen belgeler elektronik imza taşıyabilir. Bugün sistem dosyanın gerçek içerik türünü denetler ama elektronik imzasını doğrulamaz.

Sınır ötesi nitelikli elektronik imza doğrulaması üç imza biçimini kapsamalıdır:

- PAdES, PDF belgeleri içindeki gelişmiş elektronik imza biçimidir.
- XAdES, XML belgeleri içindeki gelişmiş elektronik imza biçimidir.
- CAdES, CMS (Cryptographic Message Syntax, şifreli ileti sözdizimi) kapsayıcısı içindeki gelişmiş elektronik imza biçimidir.

Doğrulama sonucu imzacıyı, UTC (eşgüdümlü evrensel zaman) biçiminde imza zamanını, zaman damgasını ve güven zincirinin durumunu taşımalıdır.

## İhtiyaç

CC-P320 kalemi yalnız sağlayıcı arayüzünü, sahte doğrulayıcıyı ve okuma yetkisine bağlı doğrulama ucunu kapsar. Gerçek güven listesi indirme ve gerçek kriptografik doğrulayıcı sonraki sağlayıcı adımının işidir.

Buna karşın gerçek doğrulayıcı yazılırken hangi paketlerin gerekeceği şimdiden netleştirilmelidir. Python'un standart kitaplığı ve Frappe 16 ile gelen `pypdf` paketi PDF yapısını okur ama kriptografik imza, RFC 3161 zaman damgası ve sertifika iptal zinciri doğrulaması yapmaz.

## Seçenekler

1. Python standart kitaplığı ve kurulu `pypdf` ile yetinmek. Standart kitaplık CMS kapsayıcısını, X.509 güven zincirini, zaman damgası belirtecini ve XML kurallılaştırma (canonicalization) adımlarını doğrulamaz. Bu seçenek gerçek doğrulayıcı ihtiyacını karşılamaz.
2. Gerçek doğrulayıcı eklentisinde PAdES ve CAdES için `pyHanko` (`pyhanko` ve `pyhanko-certvalidator`), XAdES için ise `signxml` paketini kullanmak. `pyHanko` hem gömülü PDF imzalarını (PAdES) hem de ayrık ya da bitişik CMS imzalarını (CAdES), zaman damgalarını ve güven listelerini doğrular. `pyHanko` XML imzalarını çözmediği için XAdES tarafında XML imza doğrulama kitaplığı gerekir.
3. AGPL ya da GPL lisanslı hazır doğrulama sarmalayıcılarını çekirdeğe eklemek. Kural O-12 uyarınca AGPL lisanslı paketler MIT lisanslı `platform_core` içine alınamaz.

## Seçilen yol

İkinci seçenek seçildi ve çekirdek ile sağlayıcı sınırı ayrıldı:

- `platform_core` içinde yalnız standart kitaplığa dayanan `SignatureVerifier` sağlayıcı arayüzü, `FakeSignatureVerifier` sahte doğrulayıcısı ve `verify_file_signature` HTTP ucu bulunur. CC-P320 kapsamında `apps/platform_core/pyproject.toml` dosyasına yeni paket eklenmedi.
- Gerçek doğrulayıcı ayrı bir sağlayıcı sınıfı olarak `signature_verifiers` kancasına bağlanacaktır. Bu sağlayıcı PAdES ve CAdES doğrulaması için `pyHanko` (`pyhanko` ve `pyhanko-certvalidator`) paketini aday olarak kullanacaktır. XAdES doğrulaması gerektiğinde aynı sağlayıcıya `signxml` paketi eşlik edecektir.
- Doğrulayıcı güven listesine ya da iptal kaynağına ulaşamadığında sonucu `invalid` yapmaz; `TrustListUnavailableError` üzerinden `unknown` ve `trust_chain_status: unavailable` döndürür.

## Lisans

- `pyhanko` ve `pyhanko-certvalidator` paketleri MIT lisanslıdır. MIT lisansı açık kaynaklıdır ve `platform_core` uygulamasının MIT lisansıyla tam uyumludur.
- XAdES doğrulaması için aday `signxml` paketi Apache-2.0 lisanslıdır. Apache-2.0 lisansı da ticari dağıtıma ve MIT lisanslı modüllerle birlikte kullanıma izin verir.
- Hiçbir aday paket AGPL ya da GPL koşulu taşımaz (O-12).

## Bakım

- `pyHanko`, Python ekosisteminde PAdES ve ETSI (Avrupa Telekomünikasyon Standartları Enstitüsü) zaman damgası doğrulaması için etkin biçimde bakımı yapılan temel pakettir.
- Gerçek sağlayıcı paketi eklendiğinde sürümler `pyproject.toml` ve `dev/security/requirements.txt` kilit dosyasında özetleriyle sabitlenecek, güvenlik taramasından geçirilecektir.
- Güven listesi ağdan istek anında indirilmeyecek; kiracı ağ sınırı korunacaktır.

## Geri dönüş

Ürün kodu ve HTTP ucu doğrulama paketine doğrudan bağlanmaz. Bütün çağrılar `SignatureVerifier` sözleşmesinden ve sitenin `signature_verifier` ayarından geçer. İleride `pyHanko` yerine başka bir sağlayıcı ya da dış doğrulama hizmeti seçilirse yalnız kancaya kayıtlı sağlayıcı sınıfı değişir; çekirdek arayüz, uç sözleşmesi ve dosya izin denetimi aynı kalır.
