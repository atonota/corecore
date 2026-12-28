# Karar notu 0028: idp pass'in Frappe katmanı ve corecore ile bağı

Bu not önce site deposunda yazıldı. Orada numarası 0023 idi. Bu depoda 0023 numarası başka bir nota aittir. Not 8 Aralık 2026 Salı günü bu depoya taşındı ve 0028 numarasını aldı. Kaynak iş AJA-7358 kaydıdır. Site deposunda iki dosya vardı. İkinci dosya "Depo ayırma" bölümüydü. Bu bölüm notun sonuna eklendi. Bölümlerin metni değişmedi.

Not 30 Kasım 2026 Pazartesi günü yazıldı. Notu Team SAFe System Architect yazdı. Kaynak görev AJA-4525 kaydıdır. Bu bir T-2 notudur: ürün sınırını, bağımlılık yönünü ve adres sözleşmesini belirler.

Ürün sahipliği [0047 numaralı not](0047-idpass-corecore-ownership.md) ile düzeltildi. Giriş, hesap ve üyelik idpass'indir. Kiracı ve kayıt izinleri Corecore'undur. Ticari kullanım giriş bağımlılığı değildir. Aşağıdaki 3. açık soru o notta kapandı.

Bu not bir karar önerisidir. Uygulama işi başlamadı. Orkestratör notu proje sahibine iletir. Not ilk sürümde "corecore, idp pass'i dış müşteri gibi kullanır" diyordu. Proje sahibi bunu değiştirdi. Bu sürüm yeni karara göredir.

## Proje sahibinin kararı (30 Kasım 2026 Pazartesi)

1. corecore ve idp pass birbirine bağlıdır. Bu bilinçli bir karardır.
2. idp pass'in Frappe katmanı corecore SDK ile yazılır. Katman, Keycloak'ta olmayan boşlukları doldurur.
3. Bu katmanın geliştirilmesi corecore SDK'dan sonra gelir.
4. corecore'un varsayılan giriş yöntemi idp pass'tir.
5. Genel ölçüt: "önemli olan mimari yapının sürdürülebilir olması."

## Mevcut durum

- idp pass'in Frappe bağı bugün `platform_core` içindedir: `identity/atonota/decision_api.py`, `identity/atonota/verification_api.py`, `api/atonota_login.py` ve `hooks.py`.
- İş mantığı Frappe'siz `atonota_login` kitaplığındadır. Taşıma bu yüzden ucuzdur.
- Bugün tek realm vardır: `platform`.

## Karar önerisi: dört konu

### 1. Kod bağının yönü: tek yönlü

```
idp_pass  ──kullanır──▶  corecore SDK paketleri
corecore  ──╳──▶  idp_pass   (kod bağı yok)
```

- `idp_pass` uygulaması corecore SDK paketlerini kullanır.
- corecore'un kodu `idp_pass` koduna bağlanmaz.
- `idp_pass`, `platform_core` uygulamasının iç kodunu içe aktarmaz. `platform_core` corecore'un kendi panel ve kiracı kurallarını tutar. İdp pass yalnız SDK sınırından geçer.
- Bir CI denetimi iki yasağı doğrular: corecore'dan `idp_pass`'e içe aktarma yok. `idp_pass`'ten `platform_core` iç koduna içe aktarma yok.
- Açık nokta: SDK paketlerinin sınırı henüz yazılı değil. Hangi kodun SDK'ya, hangisinin `platform_core` içinde kalacağı SDK işinde belirlenir. Bu not o sınırı çizmez.

### 2. Çalışma bağının protokolü: OIDC

- corecore girişi idp pass'ten OIDC ile alır. OIDC, uygulamaların girişi doğruladığı standart yoldur.
- corecore kodu `idp_pass` uygulamasını çağırmaz. Giriş için Keycloak'ın standart uçlarını kullanır.
- Üyelik, işlem kararı ve kimlik kontrolü sonucu gibi ürün hizmetleri için corecore yalnız `api.idpass.dev` HTTP arayüzünü çağırır. Bu da kod bağı değil, protokol bağıdır.

### 3. Varsayılan sağlayıcı değiştirilebilir

- idp pass corecore'un varsayılan giriş sağlayıcısıdır. Zorunlu sağlayıcı değildir.
- Sağlayıcı ayarla seçilir: kimlik veren adres (issuer), istemci kimliği ve istemci gizli anahtarı. Bugünkü `kimlik_yalniz_keycloak` ayarının çizgisi korunur (karar 0012).
- corecore standart bir OIDC sağlayıcısıyla da çalışmalıdır. Dış geliştiriciler için bu gereklidir.
- Kabul: idp pass kapalıyken, başka bir OIDC sağlayıcısı ayarlanmış corecore kurulumu giriş yapar.
- corecore'un çekirdeği `idpass.dev` adreslerini koda gömmez. Adresler ayardan gelir. Varsayılan değer olarak idp pass adresleri verilir.
- Üyelik ve işlem kararı gibi ürün hizmetleri idp pass'e özgüdür. Başka sağlayıcıda bu hizmetler yoktur. corecore bu durumu "hizmet yok" diye açık bir sonuçla ele almalıdır. Sessizce izin vermemelidir (G-161: bilinmeyen zorunlu koşul işlemi açmaz).

### 4. Başlangıç sırası

Döngü olmaması için sıra şöyledir:

1. Keycloak ve `idpass` realm'i açılır. Giriş yalnız Keycloak ile çalışır. Frappe katmanı gerekmez.
2. idp pass'in kendi corecore kurulumu, girişi kendi Keycloak'ından alır. Başka bir sağlayıcıya ihtiyaç duymaz.
3. Diğer corecore kurulumları (panel, Press, kiracı siteleri) girişi idp pass'ten alır. Bunlar 1. adımdan sonra açılır.
4. idp pass'in Frappe katmanı corecore SDK'dan sonra geliştirilir. O zamana kadar işlem kararı bugünkü yerinde kalır.

Böylece iki ürün birbirini beklemez. Girişin çalışması Frappe katmanına bağlı değildir. Frappe katmanı yalnız işlem kararı içindir.

## Ayrı site ve ayrı veri

- idp pass kendi Frappe sitesinde çalışır. Kendi veritabanı ve Redis anahtar alanı olur. Ayrı yedeklenir ve ayrı silinir.
- Ayrı bench şimdi gerekmez. Karar 0020 kiracılar içindir.
- Bağımlılık kod düzeyindedir. Veri ortak değildir.

## Dış müşteri ayrımı

Önceki sürümdeki öneri geçerli kalır:

| Konu | Karar |
| --- | --- |
| Realm | Tek ürün realm'i: `idpass`. |
| Müşteri | Her müşteri şirketi bir Keycloak Organization olur. |
| Uygulama | Her müşteri uygulaması ayrı bir client olur ve müşteriye bağlanır. |
| Doğruluk kaynağı | Müşteri ve üyelik kaydı `idp_pass` sitesindedir. Token'daki `organization` claim'i yetki kaynağı değildir (G-77). |
| Veri | Her `idp_pass` kaydı müşteri alanı taşır. Her sorgu müşteri alanıyla süzülür. |

Müşteri başına realm seçilmedi. Bu seçim "tek hesapla birçok uygulama" sözünü bozar ve işletme yükünü büyütür. Sıkı ayrım isteyen kurumsal müşteri için ayrı realm sonra ayrı karar ister.

Kabul: A müşterisinin yöneticisi B müşterisinin client ve üye listesini okuyamaz.

## Adres sözleşmesi ve geçidin yol planı

Programların iki tür isteği vardır. Her tür ayrı adrese gider.

| İstek | Adres | Kimde |
| --- | --- | --- |
| Giriş doğrulama (OIDC): belirteç alma, imza anahtarını okuma, çıkış | `login.idpass.dev` | Keycloak |
| Ürünün kendi hizmetleri: üyelik, işlem kararı, kimlik kontrolü sonucu | `api.idpass.dev` | `idp_pass` sitesi |

### Geçit yol planı (öneri)

Yollar sürümlüdür. Her yol `idp_pass` uygulamasındaki bir uca gider. Bugün yol listesi boştur. Aşağıdaki liste hedeftir.

| Hizmet | Geçit yolu | Yöntem | Gereksinim |
| --- | --- | --- | --- |
| İşlem kararı | `/v1/decisions/evaluate` | POST | G-161, G-167 |
| Ücretli plan açma | `/v1/plans/open` | POST | G-166 |
| Kimlik kontrolü bildirimi (sağlayıcıdan) | `/v1/verifications/notice` | POST, misafir, imza denetimli | G-164 |
| Platformla giriş listesi | `/v1/login-providers` | GET | G-159 |
| Bağlı hesap listesi | `/v1/linked-accounts` | GET | G-160 |

Yol adları öneridir. Son adı SDK işi belirler. Ortak kurallar:

- Her yol sürüm öneki taşır (`/v1`).
- Yetki kişi bilgisini istekten değil, doğrulanmış belirteçten alır.
- Kimlik kontrolü bildirimi işlenmemiş gövdeden imza doğrular (G-164).

### Bugünkü `platform_core` kimlik uçları ve hedefleri

| Bugünkü uç | Hedef |
| --- | --- |
| `platform_core.api.atonota_login.evaluate` | `api.idpass.dev` `/v1/decisions/evaluate` |
| `platform_core.api.atonota_login.open_paid_plan` | `api.idpass.dev` `/v1/plans/open` |
| `platform_core.api.atonota_login.verification_notice` | `api.idpass.dev` `/v1/verifications/notice` |
| `platform_core.api.auth.list_login_providers` | `api.idpass.dev` `/v1/login-providers` |
| `platform_core.api.auth.list_linked_accounts` | `api.idpass.dev` `/v1/linked-accounts` |
| `platform_core.api.auth.get_login_url`, `start_login`, `keycloak_callback` | corecore'da kalır. corecore'un OIDC istemcisidir. Sağlayıcı ayarla seçilir. |
| `platform_core.api.auth.logout`, `get_csrf_token` | corecore'da kalır. Kendi oturumunu yönetir. |
| `platform_core.api.auth.setup_keycloak_login` | corecore'da kalır. Sağlayıcı ayarını kurar. |
| `platform_core.api.identity.provision`, `set_enabled`, `change_email`, `anonymize_user`, `list_identities` | corecore'da kalır. corecore'un kendi kullanıcı kaydıdır. identity-sync çağırır (G-81). |
| `platform_core.api.identity.set_user_role_profiles`, `invite_user` | corecore'da kalır. Panel rolleridir (G-168 ile G-170). |

Ayrı bir not: idp pass çıkış yaptığında corecore oturumlarının kapanması arka kanal çıkışla olur (G-163). Bu yol OIDC protokolündedir. Geçit yolu gerekmez.

Bu plan bir hedeftir. Taşıma SDK'dan sonra yapılır. Siteye bu plan eklenmedi. PR 122 birleşmeden siteyi değiştirmek yasaktır. Birleşince adres bölümüne eklenecek.

## Alternatif ürünler

Proje sahibi alternatiflerin incelendiğini söyledi. Bu not Keycloak seçimini yeniden değerlendirmez. Kaynaklar: KM-13, K-44 ve karar 0003.

## Etkilenen gereksinimler

| Gereksinim | Etki |
| --- | --- |
| G-77 | `idpass` realm'i ve müşteri başına Organization eklenir. Bugünkü `platform` realm'inin akıbeti açık sorudur. |
| G-157 | Ürün sınırına "bağımlılık tek yönlüdür, giriş OIDC iledir" yazılır. |
| G-158 | Adresler `login.idpass.dev` ve `api.idpass.dev` olur. İki adresin işi ayrı yazılır. |
| G-159, G-160 | Veri `api.idpass.dev` yollarıyla sunulur. |
| G-161, G-167 | İşlem kararı `idp_pass` uygulamasına taşınır. Kabul ölçütü korunur. |
| G-162, G-163 | Giriş ve çıkış `login.idpass.dev` üzerindedir. Çıkış corecore oturumlarını arka kanaldan kapatır. |
| G-164 | Dış doğrulama gelen kutusu `idp_pass` sitesine taşınır. |
| G-165 | Tanıtım sayfası `idpass.dev` adresine bağlanır. |
| G-166 | Tahsilat bağımlılığı açık sorudur (aşağıda). |
| G-79, G-120 | Tek hesap akışı ve `(issuer, sub)` eşlemesi `idpass` realm'inde yürür. Sağlayıcı değişirse `issuer` değişir. |
| G-81 | identity-sync corecore'da kalır. Sağlayıcı olaylarını tüketir. |
| G-124, G-152, G-144 | Özel alan adı, realm kodu ve sertleştirme `idpass` realm'ini de kapsar. |
| G-76, G-82 | Keycloak kurulumu ve servis kimlikleri iki ürünü de kapsar. |

Diğer kayıtlar: K-61, K-2, K-49 ve KM-17 yeni adlarla gözden geçirilir. Karar 0001, 0012 ve 0021 notları `platform_core` yolunu anar. Taşıma işinde güncellenir.

## Açık sorular (proje sahibine)

1. corecore'un varsayılan girişi idp pass olunca bugünkü `platform` realm'i ne olur? Kullanıcılar `idpass` realm'ine mi taşınır, yoksa `platform` realm'i `idpass` olarak mı yeniden adlandırılır? Karar gelene kadar `platform` realm'ine dokunulmaz.
2. SDK sınırı: Hangi paketler SDK sayılır? Bu SDK işinin ilk kararıdır. Bu not o kararı bekler.
3. G-166 tahsilatı "P2 ticari katman" ile bağlıyor. P2 corecore'un katmanıdır. Bağlılık kasıtlıysa yönü yazılmalıdır: idp pass corecore'un ticari katmanını SDK ile kullanır. Fiyat kararıyla (K-61) kapanır.

## Uygulama sırası (iş açılmadı)

Süre yazılmadı. Sıra yalnız bağımlılıktır.

1. Proje sahibi bu notu onaylar.
2. Gereksinim kayıtları güncellenir.
3. corecore SDK sınırı belirlenir ve SDK yazılır.
4. `idp_pass` uygulaması ve sitesi açılır. İşlem kararı SDK ile yeniden bağlanır.
5. Geçit yolları açılır. Eski uçlar kaldırılır.
6. İçe aktarma denetimi CI'a eklenir.

## Bilinen sınırlar

- Canlı sunucuya dokunulmadı. Lisans konusu açılmadı (KM-17 açık).
- Kod, klasör ve değişken adları için yeni ad kararı yoktur.
- Organization ayrımı gerçek Keycloak ile denenmedi (`not_run`).
- Sağlayıcı değişikliği 27 Aralık 2026 Pazar günü sahte bir OIDC sunucusuyla denendi (`pass`). Gerçek bir dış sağlayıcıyla denenmedi (`not_run`). Ayrıntı [0046 numaralı nottadır](0046-identity-provider-and-console.md).

## Proje sahibinin son iki kararı (30 Kasım 2026 Pazartesi)

### Keycloak kalır, Casdoor yeniden değerlendirilmez

Proje sahibinin sözü: "yeniden değerlendirmeyeceğim. keycloack arkada, idpass ürünü, geliştirilecek."

- K-44 kapandı. Katalogda KM-13 durumu "Kesin" oldu.
- Başka bir giriş sunucusu aday değildir. Bu not Keycloak seçimini yeniden açmaz.
- Bu karar corecore'un sağlayıcı değiştirilebilirliğini kaldırmaz. O, corecore'un standart OIDC desteğidir. idp pass ürününün arkasında yine Keycloak vardır.

### İş sırası

Proje sahibi "aynen devam" dedi. Sıra şöyledir:

1. corecore SDK hazırlanır.
2. idp pass'in Frappe katmanı corecore SDK ile yazılır.

- 24 Kasım 2026 Salı günkü "önce kimlik ürünü bitsin, sonra MVP" sırası geçersizdir.
- Keycloak tarafı bu sıraya bağlı değildir. corecore'un MVP girişi Keycloak ile sürer.
- Frappe katmanının bugünkü kodu SDK'dan sonra taşınır. O zamana kadar `platform_core` içinde kalır.

## Depo ayırma: üç kod bağı ve ön koşullar (30 Kasım 2026 Pazartesi)

Orkestratörün ajanı idp pass kodunu yerelde ayırmayı denedi. Hiçbir şey GitHub'a gönderilmedi. Bu bölüm provanın bulgularına karşılık yazıldı.

### Ayırma yolu (orkestratörün seçimi, onaylandı)

1. `atonota/corecore` deposunun `main` dalı olduğu gibi `atonota/idpass` deposuna gönderilir. Geçmiş yeniden yazılmaz. Hiçbir commit'in yazarı değişmez.
2. Sonra tek bir commit idp pass dışındaki dosyaları kaldırır. Bu commit'in yazarı karacaismail olur. Yazar koruması atlanmaz.

Mimari açıdan bu yol doğrudur. Geçmişi yeniden yazmak kimlikleri değiştirir ve yazar korumasıyla çakışır.

### Kapsam

Bu ayırma Keycloak ürün klasörlerini taşır. Frappe bağı bu ayırmayla taşınmaz. Frappe bağı (`platform_core.api.atonota_login`, `identity/atonota`) SDK'dan sonra gelir. Bu karar yukarıda yazıldı.

| Klasör | Karar |
| --- | --- |
| `backend/identity/atonota_login` | idp pass'e gider. |
| `backend/identity/keycloak` (realm, tema, event-listener, `magic-link-fork`) | idp pass'e gider. |
| `backend/dev/compose.keycloak.yaml`, `backend/brand.env` | idp pass'e kopyalanır. corecore da kullanır. |
| `backend/identity/identity_sync` | corecore'da kalır (G-81). Gerekçe aşağıda. |
| `backend/libs/oidc_verify` | corecore'da kalır. SDK paketi olur. |
| ADR 0015 ve 0016 (`oidc_verify`, Press) | corecore'da kalır. |
| `docs/handoff/press-identity-tests.md` | corecore'da kalır. Press corecore'un parçasıdır. |
| `e2e/` klasöründe `mcp_oauth` | Bu klasör depoda bulunamadı. Orkestratör yolu doğrulasın. Varsa corecore'da kalır (ADR 0017 yapay zekâ erişimidir). |

### Üç kod bağının çözümü

**Bağ 1: `keycloak_apply.py`, `platform_core/identity/enterprise_rules.py` dosyasını okur.**

- Dosya 335 satırdır. Yalnız standart kitaplık kullanır. Frappe'ye bağlı değildir.
- Dosya kurumsal giriş kurallarıdır (G-160). Hem `platform_core` hem idp pass kullanır.
- Yol: **paket olarak yayımlanır.** Dosya `backend/libs/enterprise_rules` paketine çıkar. `platform_core` ve `keycloak_apply` paketten içe aktarır. Yol bağı kalkar.
- Ayırmada paket idp pass deposuna ilk adımda kopyalanır. Kaynağı corecore olur. Kopya, SDK paketleri yayımlanınca bağımlılığa çevrilir. Paketin sürüm numarası kopyalarda aynı olmalıdır.

**Bağ 2: `bin/atonota-login`, `deploy/release.py` içinden `load_environments` işlevini içe aktarır.**

- `release.py` 408 satırdır. Press ve sürüm sırasını bilir. Bunlar corecore'a aittir.
- Yol: **idp pass'e daraltılmış bir okuyucu yazılır.** `atonota_login` kendi `environments` modülünü alır. Modül yalnız idp pass'in ihtiyacı olan anahtarları okur. Örnekler ortam adı, ana makine etiketi ve marka alan adıdır. `release.py` kopyalanmaz.
- Gerekçe: Kopya Press'e ait kuralları idp pass'e taşırdı. Bu kurallar değiştikçe iki kopya ayrışırdı.

**Bağ 3: identity_sync Dockerfile'ı `libs/oidc_verify` klasörünü kopyalar.**

- identity_sync corecore kiracılarını Press ve Frappe'ye açar (G-81). Bu corecore'un işidir.
- Yol: **identity_sync corecore'da kalır.** Bu bağ idp pass deposunda hiç oluşmaz.
- Orkestratör identity_sync'i idp pass deposuna da taşımak isterse yedek yol şudur: `oidc_verify` paketi derleme bağlamına paket olarak girer. Yol bağı olmaz.

### Ön koşullar ve işler

Ön koşulların hepsi `atonota/idpass` deposuna kod gönderilmeden önce karşılanır. Her iş için sahip PO'dur. Süre yazılmadı.

**A. Ayırmadan önce corecore deposunda**

1. `enterprise_rules` paketini `backend/libs` altına çıkar. `platform_core` ve `keycloak_apply` paketten içe aktarsın. Mevcut testler geçsin.
2. `atonota_login` içine `environments` modülünü yaz. `bin/atonota-login` artık `release.py` içe aktarmasın. Önce test yaz.
3. Her iki değişiklik için "corecore'a uzanan yol yok" testi ekle. Test, `atonota_login` içinde `platform_core`, `deploy` ve `libs` yollarını arar ve bulursa düşer.

**B. Ayırma commit'inde (`atonota/idpass` deposunda)**

4. Testlerin aradığı dosyaları depoya al: `brand.env`, `dev/compose.keycloak.yaml` ve kimlik ayar örnekleri.
5. Kökte MIT `LICENSE` dosyası ekle. `magic-link-fork` klasörüne Apache-2.0 `LICENSE` dosyası ekle. Bu işte lisans seçimi yapılmaz. Dosyaları yalnız orkestratörün bildirdiği lisanslarla yaz. Lisans kararı proje sahibinindir.
6. Kökte `README.md`, `.gitignore` ve bir CI iş akışı ekle. CI üç test takımını çalıştırsın.
7. `atonota_login/pyproject.toml` içindeki depo adresini yeni depoya çevir.
8. Üç test takımı idp pass deposunda tek başına geçsin. Bu ayırmadan önce hazırlık sınavıdır.

**C. Ayırmadan sonra `atonota/corecore` deposunda**

9. Taşınan klasörleri kaldır. Kalan testler geçsin.
10. corecore, `enterprise_rules` ve `oidc_verify` paketlerini SDK kitaplığı olarak sürümlendirsin.
11. ADR 0001, 0003, 0012 ve 0021 notlarındaki dosya yollarını yeni depoya çevir.
12. Site ve gereksinim kayıtlarındaki yolları güncelle: G-157, G-152, G-144.
13. Karar notundaki içe aktarma denetimi (iki yönlü yasak) CI'a eklenir.

### Bilgi

- Yerel parola kararı geçerlidir. Geliştirme kullanıcıları dosyası depoda kalabilir.
- Commit başlıklarındaki `#NN` numaraları yeni depoda yanlış PR'a bağlanır. Bu bir görünüm sorunudur.
- Bu bölümün yolları depo okumasına dayanır. Ayırmayı gerçek bir kopya üzerinde denemedim (`not_run`).
