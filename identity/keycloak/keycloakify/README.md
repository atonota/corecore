# Keycloakify iskeleti (giriş teması)

Bu klasör giriş temasının Keycloakify iskeletidir. Bu işi Keycloakify karar notu (D-17) anlatır.

Giriş ekranlarından altısı yazıldı (G-80, AJA-6228). Tasarım AJA-6227 işindedir. Karar notunun P4 parçası beş temel sayfayı ekledi (AJA-4508). Öteki sayfalar henüz boş döner. Canlı tema bugün de eski FTL temasıdır. Geçiş karar notunun P8 parçasıdır.

Karar notu `frappesetup` deposundadır: [0021-keycloakify-login-screens.md](https://github.com/karacaismail/frappesetup/blob/main/backend/docs/decisions/0021-keycloakify-login-screens.md). Bu depodaki `docs/decisions/0021-g43-settings-floor.md` dosyası başka bir karardır.

- `keycloakify` sürümü tam `11.16.4` olur. Başında `^` veya `~` olmaz.
- Tema adı `atonota` kalır.
- Derleme yalnız `all-other-versions` arşivini üretir. Bu arşiv Keycloak 26 içindir.
- Sürüm değişince bütün tema testleri koşar. Bir PR Keycloak ya da Keycloakify sürüm satırını değiştirebilir. Bu PR'da CI'daki `theme-tests` işi tam takımı koşar. Karar `identity/keycloak/bin/theme_version_change.py` dosyasındadır (AJA-4514).
- Keycloak 27 desteği henüz yoktur. Konu Keycloakify deposunda açık kayıt 1059'dur.
- Hesap sayfasının "Multi-Page" seçeneği kapalıdır. Arşivde Java sınıfı olmaz (G-152).

## Komutlar

1. `npm ci` komutuyla bağımlılıkları kurun.
2. `npm run build-keycloak-theme` komutuyla arşivi üretin. Maven ve JDK 21 gerekir. Maven yalnız arşivi paketler.
3. `npm test` komutuyla testleri koşun. Arşiv testi önce 2. adımı ister.
4. `npm run test:e2e:hizli` komutu ekranları 320 px genişlikte ve Chromium'da dener. Yerelde komutu ortak test kilidiyle koşun. Tam matrisi (Chromium ve WebKit, altı genişlik) CI'daki `login-screens` işi koşar.
5. `npm run audit` komutuyla bilinen açıkları denetleyin. Komut `npm audit` olur. Komut geliştirme bağımlılıklarını da tarar. Arşivi Vite üretir.

## E-posta teması

E-posta teması bu arşive taşındı (AJA-4511). Bu iş karar notunun P7 parçasıdır.

- Şablonlar `src/email` klasöründedir. Keycloakify bu klasörü arşive olduğu gibi koyar.
- Şablonlar FTL olarak kalır. FTL, Keycloak'ın kullandığı şablon dilidir. E-posta React ile yazılmaz ve betik çalıştırmaz.
- Realm'de e-posta temasının adı `atonota` olur.
- Renk ve yazı değerleri ortak tasarım dosyasından gelir. Dosya `design/shared/tokens.json` dosyasıdır.
- `node design/shared/build-css.mjs` komutu değerleri `html/template.ftl` dosyasına yazar. Komutu deponun kökünden çalıştırın.
- `tests/email.test.js` testi üç şeyi ölçer. E-postada altyapı adı geçmez. Renkler panelin değerleriyle aynıdır. Arşivde e-posta teması vardır.

Örnek: panelin vurgu rengi değişirse e-posta düğmesi de aynı rengi alır.

## Ekranlar

| Ekran | Sayfa | Dosya |
| --- | --- | --- |
| Giriş | `login.ftl` | `src/login/pages/Login.tsx` |
| Kayıt | `register.ftl` | `src/login/pages/Register.tsx` |
| Parola unutma | `login-reset-password.ftl` | `src/login/pages/ResetPassword.tsx` |
| Yeni parola | `login-update-password.ftl` | `src/login/pages/UpdatePassword.tsx` |
| Tek kullanımlık kod | `login-otp.ftl` | `src/login/pages/LoginOtp.tsx` |
| Doğrulama uygulaması kurulumu | `login-config-totp.ftl` | `src/login/pages/LoginConfigTotp.tsx` |
| Doğrulama cihazı seçimi | `login-reset-otp.ftl` | `src/login/pages/LoginResetOtp.tsx` |
| Kurtarma kodu kurulumu | `login-recovery-authn-code-config.ftl` | `src/login/pages/LoginRecoveryAuthnCodeConfig.tsx` |
| Kurtarma kodu girişi | `login-recovery-authn-code-input.ftl` | `src/login/pages/LoginRecoveryAuthnCodeInput.tsx` |
| Giriş yolu seçimi | `select-authenticator.ftl` | `src/login/pages/SelectAuthenticator.tsx` |
| Geçiş anahtarıyla giriş | `webauthn-authenticate.ftl` | `src/login/pages/WebauthnAuthenticate.tsx` |
| Geçiş anahtarı kaydı | `webauthn-register.ftl` | `src/login/pages/WebauthnRegister.tsx` |
| Geçiş anahtarı hatası | `webauthn-error.ftl` | `src/login/pages/WebauthnError.tsx` |
| Koşullu geçiş anahtarı | `login-passkeys-conditional-authenticate.ftl` | `src/login/pages/LoginPasskeysConditionalAuthenticate.tsx` |
| Hesap bağlama onayı | `login-idp-link-confirm.ftl` | `src/login/pages/LoginIdpLinkConfirm.tsx` |
| Bağlı hesabı değiştirme | `login-idp-link-confirm-override.ftl` | `src/login/pages/LoginIdpLinkConfirmOverride.tsx` |
| E-postayla hesap bağlama | `login-idp-link-email.ftl` | `src/login/pages/LoginIdpLinkEmail.tsx` |
| İlk giriş profil kontrolü | `idp-review-user-profile.ftl` | `src/login/pages/IdpReviewUserProfile.tsx` |
| Hesap bağlama adımı | `link-idp-action.ftl` | `src/login/pages/LinkIdpAction.tsx` |
| Kullanım koşulları | `terms.ftl` | `src/login/pages/Terms.tsx` |
| Profil güncelleme | `login-update-profile.ftl` | `src/login/pages/LoginUpdateProfile.tsx` |
| Kuruluş seçimi | `select-organization.ftl` | `src/login/pages/SelectOrganization.tsx` |
| Onay | `login-oauth-grant.ftl` | `src/login/pages/LoginOauthGrant.tsx` |
| Yeniden giriş | `login.ftl` ya da `login-password.ftl`, kullanıcı belliyse | `src/login/pages/Reauth.tsx` |
| E-posta doğrulama | `login-verify-email.ftl` | `src/login/pages/LoginVerifyEmail.tsx` |
| Süresi dolan sayfa | `login-page-expired.ftl` | `src/login/pages/LoginPageExpired.tsx` |
| Çıkış | `logout-confirm.ftl` | `src/login/pages/LogoutConfirm.tsx` |
| Hata | `error.ftl` | `src/login/pages/Error.tsx` |
| Bilgi | `info.ftl` | `src/login/pages/Info.tsx` |

Her ekranın dört durumu vardır: boş, hata, yükleniyor ve başarılı.

Son beş sayfa yalnız bilgi verir ya da bağlantı sunar. Bu sayfaların tek durumu vardır. Çıkış sayfasının yükleniyor durumu da vardır.

- Metinler `src/login/messages.ts` dosyasındadır. Türkçe birinci dildir.
- Sunucunun yazdığı iletiler `src/login/i18n.ts` dosyasındadır. Örneğin süresi dolan bağlantının hatası buradadır. Derleme bu dosyadan temanın ileti dosyalarını üretir. Metinler eski temadan taşındı. `tests/messages.test.js` iki dili ve eski temayı eşit tutar.
- Stil `src/login/idpass.css` dosyasındadır. Token bölümünü `design/shared/build-css.mjs` yazar.
- Odak kipi `src/login/focus.ts` dosyasındadır. Kip eski temadaki betikle aynıdır.
- Önizleme sayfası `dev/preview.html` adresidir. Örnek: `npx vite --config vite.preview.config.ts`, sonra `/dev/preview.html?screen=login&state=error`. Bu sayfa arşive girmez.

### Yeniden giriş

Hassas işten önce kişi parolasını yeniden girer. Bu, proje sahibinin 2 Aralık 2026 Çarşamba günkü kararıdır.

1. Uygulama sunucuya `kc_action` ve `prompt=login` ile gelir.
2. Sunucu kullanıcısı belli giriş formunu gösterir.
3. Ekran `kc_action` değerinden işin adını yazar. Örneğin `UPDATE_PASSWORD` için "Parolanızı değiştirmek için parolanızı yeniden girin." yazar.
4. İşin adı bilinmezse ekran genel metni yazar.

Ekran adımı atlatan bir bağlantı göstermez. Adımı zorunlu kılan sunucudur. Ekran bu kuralı tek başına sağlamaz.

### Deneme sayfası

Ürün adı temaya yazılmaz. Ekran adı realm'in görünen adından (`displayName`) okur. Realm dosyası bu adı `IDENTITY_BRAND_NAME` değişkeninden alır. Değişkenin değeri `brand.env` dosyasındaki `PRODUCT_NAME` satırıdır. Testler adı bilerek "Sample Brand" yapar. Görünen ad boşsa ekran yalnız marka işaretini gösterir.

"Hesap açın" bağlantısı `IDPASS_TRIAL_URL` tema değişkenine gider. Değişken boşsa bağlantı realm kayıt sayfasına gider. Kayıt kapalıysa bağlantı görünmez.
