# Backend proje kaydı

Bu dosya backend'in seviyesini, sürümlerini ve kararlarını tutar. Kod standartlarının Ek A bölümü bu kaydı ister. Kayıt 22 Kasım 2026 Pazar günü açıldı.

## Olgunluk seviyesi

- Seviye MVP'dir. MVP, ilk kullanılabilir sürümdür.
- Bütün modüller aynı seviyededir.
- Gerçek kişi verisi yine kullanılmaz. Bunun nedeni “Değişmeyen sınırlar” bölümündeki Karar 27'dir.

## Sürümler

| Bileşen | Hedef | Durum |
| --- | --- | --- |
| Kiracı sitesi | Frappe 16 ve ERPNext 16 | Yerelde `frappe/erpnext:v16.55.0` imajı var. Çalışan sürümü dev-ortam işi doğrular. |
| Press sitesi | Frappe 16, Press v0.154.1 ve Python 3.14 | Bu Mac'teki deneme kurulumunda bu sürümler çalışıyor. Press bu sürümde yalnız yamalarla açılır (O-9). Üretim imajı `deploy/images/press.Dockerfile` dosyasıdır (O-52). |
| Keycloak | 26.8 serisi | Son sürümü kimlik-realm işi resmî kaynaktan doğrular. |
| Container | Colima, `colima-factory` profili | Docker Desktop kullanılmaz. |

Sürüm aralığını `pyproject.toml` dosyasından okuyun. Yorum satırını aralık saymayın.

## Uygulamalar ve modüller

| Uygulama | Modül | Görevi |
| --- | --- | --- |
| `platform_core` | `identity` | Keycloak ile giriş, çıkış, kimlik bağı ve servis belirteci |
| `platform_core` | `shell` | Açılış verisi, kenar çubuğu verisi ve DocType tanımı uçları |
| `platform_core` | `ai` | Yapay zekâ erişim katmanı: araç kaydı, MCP ucu, önizleme ve onay, işlem günlüğü |
| `platform_core` | `mobile` | Telefon eşitlemesi: sürümlü mobil uçlar, işlem kimliği, imleç ve kaldırma işareti |
| `platform_core` | `access` | Erişim kuralı motoru: kayıt kuralı, hiyerarşi ve alan düzeyi (K8) |
| `platform_core` | `model_gateway` | Sağlayıcı, hesap, API ve model kaydı. Yönlendirme, model çağrısı ve kullanım kaydı. |
| `press_tr` | `press_identity` | Press'te Keycloak ile giriş, takım açma ve servis uçları |
| `press_tr` | `ansible_bridge` | Press ile Ansible arasında görev sonuçlarını iletir. |
| `identity_sync` | Yok | Keycloak ile Press ve kiracı siteleri arasında kullanıcı eşitleme |
| `oidc_verify` | Yok | Belirteç doğrulama. Frappe'ye bağlı değildir. |

## Bağımlılık yönü

- `platform_core.identity` ve `press_tr.press_identity` yalnız `oidc_verify` kitaplığını kullanır.
- `press_tr.ansible_bridge` depo içindeki öteki modülleri çağırmaz. Bu modül başka modülün DocType kayıtlarına yazmaz.
- `platform_core.shell` ile `platform_core.identity` birbirini çağırmaz.
- `platform_core.mobile` yalnız `identity` modülünün açık doğrulama işlevini çağırabilir. Öteki modüller `mobile` modülünü çağırmaz.
- `platform_core.access` öteki modülleri çağırmaz. Motor Frappe'nin izin kancalarıyla çalışır.
  - Öteki modüller yalnız `platform_core.access.api` yolunu çağırabilir. Örneğin `ai` modülü `platform_core.access.api.report_guard` işlevini çağırır.
  - `shell` modülü “Access Rule” kayıt olaylarını `doc_events` kancasıyla dinler. Bu yüzden kuralı değiştiren kod kaydı `save` ile yazar. `frappe.db.set_value` kayıt olaylarını çalıştırmaz.
- `platform_core.model_gateway` öteki modülleri çağırmaz. `ai` modülü `model_gateway` modülünün açık işlevlerini çağırabilir.
- `platform_core.ai` öteki modüllerin açık işlevlerini çağırabilir. Öteki modüller `ai` modülünü çağırmaz. Uygulamalar araçlarını `ai_tools` kancasıyla bildirir.
- `identity_sync` sitelerin açık uçlarını HTTP ile çağırır. Siteler `identity_sync` kodunu çağırmaz.
- Döngü yasaktır. MVP'de bu yönler otomatik denetlenir (B-10).

## HRMS TR ortak kayıtları

HRMS TR, erişim kurallarını `platform_core.access` ile uygular.
Uygulama, `ai_tools` kancasıyla izin onay aracını bildirir.
İnsan onay ucu, önizleme alanları ve yanıtlar [OpenAPI sözleşmesinde](contracts/hrms_tr.openapi.yaml) yer alır.

`Leave Application` türünün `validate` ve `before_cancel` olayları izin akışını denetler.
`DocShare.validate` izin taleplerinin paylaşımını engeller.
`User.before_save` portal rollerine sahip kullanıcıların hesap türünü korur.
`modified` alanı kaydın sürümünü belirler.
`leave_balance` alanı izin bakiyesini tutar ve alan iznine bağlıdır.
[0008 numaralı karar](docs/decisions/0008-hrms-tr-first-vertical-slice.md) ayrıntıları açıklar.

## Denetim komutları

Ortam komutları Pane'in verdiği `PANE_PORT` değerini kullanır.

| Denetim | Komut | Klasör |
| --- | --- | --- |
| Frappe kurulum testleri | `dev/bin/test platform_core` | Depo kökü |
| Python kod ve biçim denetimi | `dev/bin/ruff` | Depo kökü |
| Modül sınırları | `dev/bin/module-boundaries` | Depo kökü |
| Ortam betiklerinin Python testleri | `python3 -m unittest discover -s dev/tests` | Depo kökü |
| Atonota giriş teması | Komut ve dosya listesi `identity/keycloak/themes/identity/README.md` dosyasındadır. Her sayfaya yüklenen stil ve betik ile ileti dosyalarının yolu da oradadır. | Depo kökü |

## Proje sahibinin kararları

Kararlar 22 Kasım 2026 Pazar günü alındı.

- **D-1. Seviye MVP'dir.** Proje sahibi “MVP, ilk kullanılabilir sürüm” seçeneğini seçti.
- **D-2. Kod frappesetup deposundadır.** Kod `backend/` klasöründe durur. Kodun lisansı deponun kod lisansıdır, yani MIT'dir.
- **D-3. İlk turda Press de vardır.** İlk tur şu işleri kapsar:
  - geliştirme ortamı,
  - Keycloak realm'i ve Atonota markası,
  - `platform_core` içinde giriş, çıkış ve ekran verisi uçları,
  - kullanıcı eşitleme servisi,
  - `press_tr` içinde Keycloak ile giriş.
- **D-4. Kimlik markası Atonota'dır.** Proje sahibi alan adı olarak atonota.net yazdı. Ürünün adı O-51 ile “AtonotA Login” oldu.
  - Keycloak bu alan adında, platformdan ayrı durur.
  - Düğme metni “Atonota ile oturum aç” olur. Bu metin O-51 ile değişti. Yeni düğme metni “AtonotA Login ile oturum aç” olur.
  - Marka adı ve alan adı ayardan gelir. Kodda sabit yazılmaz.
- **D-5. Son kullanıcı yalnız ayrı arayüzü görür.** Son kullanıcının türü “Website User” olur (Karar 10, G-16).
- **D-6. Zamanlanmış iş kurulmaz.** Proje sahibi `cron` kurulumunu istemedi (V-9).
  - Proje sahibi 26 Kasım 2026 Perşembe günü iki istisna onayladı. Frappe zamanlayıcısı ve düzenli yedek sunucularda açıktır (D-16).
  - Proje sahibi 27 Aralık 2026 Pazar günü üçüncü istisnayı onayladı. Weblate kendi iç bakım işlerini zamanlayabilir (D-18).
  - Geliştirme Mac'inde zamanlanmış iş kurulmaz.
  - Öteki maddeler değişmez. Örneğin uygulama koduna `scheduler_events` kaydı eklenmez. Mutabakat ve taramalar elle başlar (O-11, O-29).
- **D-7. Bütün uygulamalar Frappe 16 ile yazılır.** `press_tr` de Frappe 16 üzerinde çalışır. Proje sahibi bunu şöyle yazdı: “app frappe v16.x ile koldlansın”.
- **D-8. Var olan Press kurulumu kullanılır.** Bu Mac'te Colima'da bir Press deneme kurulumu var. Kurulum değiştirilmez. İmajı ve kurulum betikleri yeniden kullanılır.
- **D-9. Her şey yapay zekâyla yönetilebilir olur.** Bütün DocType'lar, alanlar ve backend işlemleri yapay zekâya açık bir katmandan geçer. Katman model sağlayıcısından bağımsızdır. Proje sahibi şöyle yazdı: “ai heryerde olmalı, ai provider'dan bağımsız, herşey ai ile yönetilebilmeli.” Ayrıntı sözleşmenin 10. bölümündedir.
- **D-10. Kararlar ajana bırakıldı.** Proje sahibi şöyle yazdı: “Herşeyi onaylıyorum ve izin veriyorum, karar ver soru sorma”. Ayrıntı aşağıdaki “Orkestratörün kararları” bölümündedir.
- **D-11. Altyapı yapay zekâ tabanlıdır ve çok sağlayıcılıdır.** Sisteme n tane sağlayıcı eklenebilir. Her sağlayıcıdan n tane hesap eklenebilir. Her hesaptan n tane API eklenebilir. Proje sahibi şöyle yazdı: “birden fazla (n tane) ai provider eklenebilmeli, birden fazla (n tane) her hangi bir provider'dan, ai account eklenebilmeli, n tane api eklenebilmeli.” Ayrıntı sözleşmenin 11. bölümündedir.
- **D-12. Yeni kod İngilizce adlarla yazılır.** Proje sahibi şöyle yazdı: “yeni dosya oluşturursen, türkçe değil, codebase ingilizce olsun, dosya adları ingilizce olsun”. Sonra şunu ekledi: “bundan sonrası için öylemiştim, geçmiş için değil.” Bu kararın uygulanışı şudur:
  - Bundan sonra oluşturulan dosya, klasör, modül, DocType, işlev ve değişken adları İngilizce olur.
  - Yeni yazılan koddaki yorumlar, hata iletileri ve günlük metinleri İngilizce olur.
  - Bu madde Karar 40 ile değişti (proje sahibinin karar dosyası). Eski adlar da kurallara göre düzeltilir. Düzeltmeyi yalnız naming-history-fix işinin ortak betiği yapar (D-14). Öteki işçiler adları elle değiştirmez.
  - Bütün kod adları İngilizce ve yalnız ASCII olur. Değişken, sabit, `class`, `id`, DocType, modül, alan, Select seçeneği, iş akışı durumu, çeviri anahtarı, API alanı ve dosya adı bu kapsamdadır.
  - Görünen metnin kaynağı İngilizcedir. Python'da `frappe._`, JavaScript'te `__()` zorunludur. DocType JSON etiketleri de İngilizce yazılır. Türkçesi çeviri dosyasındadır.
  - Var olan bir klasörün içine yeni dosya eklenince yalnız yeni dosyanın adı İngilizce olur.
  - Kullanıcıya görünen yeni metnin kaynağı İngilizcedir. Türkçesi çeviri dosyasında durur (V-2).
- **D-13. Başka bir projenin ürün adı bu depoda yasaktır.** Proje sahibi bu kararı 22 Kasım 2026 Pazar günü verdi. Ad bu projeyle ilgili değildir. Ad bir ajan tarafından yanlışlıkla belgelere eklenmişti.
  - Ad ve bütün yazım biçimleri hiçbir dosyada geçmez. Klasör adı, commit mesajı, imaj adı ve container adı da buna dahildir.
  - Adın kendisi bu kayda da yazılmaz.
  - İK uygulamasının teknik adı `hrms_tr` olur. Görünen adı “HRMS TR” olur. Ad, `press_tr` adıyla aynı kalıbı izler.
  - Yapay zekâ uygunluk kapısı yasaklı adı SHA-256 özetiyle tanır. Böylece kapının kendisi de adı taşımaz.
  - Eski commit mesajlarında ad geçer. Geçmiş yeniden yazılmadı, çünkü bu on dört dalı bozar. `backend` dalı `main` dalına birleşirken geçmiş tek commit'e indirilebilir.

- **D-14. Geçmiş adlar ad verme kuralları raporuna göre düzeltilir.** Proje sahibi şöyle yazdı: “oluşturunca, onu da paralel ayrı bir pane görevi ile başlatıp, geçmişi düzelttirirsin.” Rapor `naming_rules_report.md` dosyasıdır (AV-1..AV-73). Rapor depoda değildir. Asıl kopya proje sahibinin `rules ai` klasöründedir. İşi `naming-history-fix` yapar. Bu iş bitene kadar öteki işçiler var olan adları kendileri değiştirmez. Değişikliği ortak betik yapar.
  - Uygulama ön ekleri (AV-69) şunlardır: `platform_core` için `PLT`, `press_tr` için `PTR`, `hrms_tr` için `HRT`. Ön ek DocType, rapor, rol, çalışma alanı ve yazdırma biçimi adlarına girer.
  - `press_tr` ve `hrms_tr` adlarındaki `tr`, Türkiye'nin ülke kodudur. Bu anlam terim sözlüğüne yazılır.
  - Keycloak rol adları küçük harfle ve tireyle yazılır. Örnek: `leave-approver`.
  - Commit mesajının türü ve kapsamı İngilizce olabilir. Açıklama yalın Türkçe kalır.

- **D-15. Yalnız Frappe 16.x kullanılır. Kural dosyaları son karardır.** Proje sahibi 22 Kasım 2026 Pazar günü şöyle yazdı: “namin dosyasından frappe 15 ile ilgili talimat gelse bile, tamamen frappe 16.x ile geliştirme yap. frappe 16.x nimetlerinden faydalan.” Ayrıca kural dosyaları için “bunlar son kararım” dedi.
  - Kural dosyalarındaki Frappe 15 uyum notları uygulanmaz. Frappe 16 davranışı esas alınır.
  - Frappe 16'nın hazır özellikleri tercih edilir. Örneğin API v2, `UnitTestCase` ve `IntegrationTestCase`, `extend_doctype_class`, `autoname: UUID` ve `frappe.qb`. Her kullanım Frappe 16.56.0 kaynağında doğrulanır.
  - 28 Aralık 2026 Pazartesi günkü istisna: `autoname: UUID` şimdilik kullanılmaz. Canlı veritabanı sunucusu 10.6 sürümündedir ve bu sütun türünü tanımaz. UUID adı isteyen kayıt `UUIDNamedDocument` sınıfından türer.
  - Kural dosyaları `docs/standards/` klasöründedir. Asıl kopya proje sahibinin `rules ai` klasöründedir. İki kopya aynı tutulur.
  - Sihirli bağlantı ve Apple ile giriş MVP'ye girer (karar dosyası, 786. satır). Eklenti lisansı Apache-2.0 ya da MIT olur.

- **D-16. 26 Kasım 2026 kararları.** Proje sahibi 26 Kasım 2026 Perşembe günü beş karar verdi:
  1. Google, Apple ve LinkedIn geliştirici hesaplarını hesap sorumlusu açar. Depoda kişi adı yazılmaz.
  2. Frappe zamanlayıcısı ve düzenli yedek sunucularda açılır. Bu onay yalnız sunucular içindir. Geliştirme Mac'inde zamanlanmış iş kurulmaz (D-6).
  3. Gerçek müşteri verisi için karar yoktur. prod ortamına yalnız deneme verisi girer.
  4. IPv6 ağ ayarı önce deneme sunucusunda yapılır. Sonuç doğrulanınca prod ortamına uygulanır (AJA-507).
  5. Ortak işlerde yazışma kanalı proje Telegram grubudur. Grubun adresi ve kişi adları depoya yazılmaz.
  - `backend/dev/tests/test_release_residue.py` depoyu tarar. Test Telegram grup bağlantısını, genel IP adresini ve `.env` dosyasındaki gerçek parolayı yakalar.

- **D-17. Committer karar betiğinin yazdığı komutla birleştirir. ProPR'ın commit kimliği `karacaismail` olur.** Proje sahibi bu kuralı 27 Kasım 2026 Cuma günü koydu. Kural değişmez. Karar dosyasındaki kodu K-62'dir.
  1. ProPR, `/review` yorumuyla incelemeyi başlatır. Birleştirmeyi yalnız Committer yapar. Committer karar betiğinin yazdığı komutla birleştirir.
  2. ProPR'ın her commit'inde yazar ve committer `karacaismail <35493655+karacaismail@users.noreply.github.com>` olur. Kural üç commit türünü kapsar:
     - ana dalı PR dalına birleştiren commit,
     - çakışma çözen commit,
     - ProPR'ın yazdığı düzeltme commit'i.
  3. Kimliği iki değişken verir. Değişkenler boş bırakılmaz ve silinmez:
     - `PROPR_AGENT_COMMIT_AUTHOR_NAME=karacaismail`
     - `PROPR_AGENT_COMMIT_AUTHOR_EMAIL=35493655+karacaismail@users.noreply.github.com`
  4. GitHub'ın birleştirme servisi son birleşme commit'inin committer alanına GitHub yazar. Proje sahibi bu tek istisnayı kabul etti.
  5. ProPR Git'i hook'lar kapalı çalıştırır. Yazar koruması bu commit'leri denetlemez. Kimliği yukarıdaki iki değişken korur.
  - Committer her PR'da commit kimliğini denetler. Adım `docs/standards/review-template.md` dosyasındadır.

- **D-18. Çeviri yönetimi için Weblate kullanılır.** Proje sahibi bu kararı 27 Aralık 2026 Pazar günü verdi. Proje sahibi şöyle yazdı: “Weblate'i ve iç bakım işlerini onaylıyorum”.
  1. Çeviri yönetim sistemi Weblate olur. Gerekçe ve kurulum koşulları [karar notu 0040](docs/decisions/0040-translation-management-system.md) dosyasındadır.
  2. Weblate kendi iç bakım işlerini sunucuda zamanlayabilir. Bu, D-6 kuralının istisnasıdır.
  3. İstisna depoya gönderimi kapsamaz. Gönderimi bir kişi elle başlatır.
  4. İstisna uygulama kodunu ve geliştirme Mac'ini kapsamaz.
  - Weblate henüz kurulmadı. Kurulumu DevOps sorumlusu yapar.

- **D-19. Açık diller yalnız İngilizce ve Türkçedir.** Proje sahibi bu kararı 27 Aralık 2026 Pazar günü verdi. Proje sahibi şöyle yazdı: “dil olarak sadece İngilizce ve Türkçe kalsın”.
  1. Bu karar, CC-P334 işindeki 26 Aralık 2026 günkü dil açılışının yerine geçer.
  2. Kapalı dillerin çeviri taslakları silinmez.
  3. Kapalı bir dil seçmiş kullanıcı şirketin dilini görür. Şirketin dili de kapalıysa kullanıcı İngilizce görür.
  - Kuralın yeri `apps/platform_core/platform_core/locale_chain.py` dosyasıdır.

- **D-20. Ülke kapsamı G20 ülkeleri, Güney Kıbrıs ve Kuzey Kıbrıs'tır.** Proje sahibi bu kararı 27 Aralık 2026 Pazar günü verdi.
  1. Kapsamdaki her ülkenin biçim, ölçü, adres ve veri koruma kaydı vardır. Kuzey Kıbrıs'ın fatura adresi kaydı yoktur.
  2. Tarih, saat, sayı ve kağıt biçimi kullanıcının ülkesinden gelir. Dil bu biçimi belirlemez.
  3. Kapsamda olmak satışa açık olmak değildir. Satışa açık ülke yalnız Türkiye'dir.
  4. Kuzey Kıbrıs için ISO kodu yoktur. Sistem `QN` kodunu kullanır. ISO bu kodu kullanıcılara bırakır. Kod ödeme, fatura ve vergi servisine gönderilmez.
  5. Yeni veri koruma kayıtları hukuk onayı bekler.
  - Kuralın testi `contracts/tests/test_country_scope.py` dosyasıdır.

- **D-21. `hrms_bridge` uygulamasının lisansı MIT kalır.** Proje sahibi bu kararı 29 Aralık 2026 Salı günü verdi (CC-P660).
  1. `hrms_bridge` uygulaması `hrms` ya da `erpnext` kodunu kopyalamaz ve içe aktarmaz. Uygulama yalnız Frappe meta ve izin arayüzlerini okur.
  2. O-16 kararı yalnız `hrms_tr` uygulaması için geçerlidir.
  3. Hukuk görüşü alınmadı.
  - Kuralın testi `dev/tests/test_license_files.py` dosyasıdır.

## Orkestratörün seçtiği varsayılanlar

Proje sahibi bu konularda karar vermedi. Orkestratör şu varsayılanları seçti. Proje sahibi bunları değiştirebilir.

- **V-1. Ad dili.** Koddaki adlar İngilizcedir. Frappe ekosistemi bu dili kullanır.
- **V-2. Mesaj dili.** Kaynak metin İngilizce yazılır. Türkçesi çeviri dosyasında durur (G-73).
- **V-3. Modül adları.** Modül adları İngilizcedir (Karar 40). Var olan Türkçe modül adlarını naming-history-fix işi değiştirir.
- **V-4. Ortak kitaplık.** Belirteç doğrulama tek kitaplıkta durur. `platform_core` ve `press_tr` aynı kodu kullanır (H-8).
- **V-5. Container profili.** Geliştirme `colima-factory` profilinde yürür. Bu profilde daha çok bellek var.

## Orkestratörün kararları

Proje sahibi 22 Kasım 2026 Pazar günü şöyle yazdı: “Herşeyi onaylıyorum ve izin veriyorum, karar ver soru sorma”. Bu söz D-10 kararıdır. Orkestratör açık kararları bu yetkiyle kapattı. Proje sahibi her kararı değiştirebilir.

- **O-1. Keycloak'ın sunucu adı `id.atonota.net` olur.** Bu adres O-51 ile değişti. O-51'in adresi de O-78 ile değişti. Yeni adres `login.idpass.dev` olur. Kök alan adı markanın tanıtım sayfasına kalır. DNS değerini DevOps sorumlusu hazırlar. Kaydı alan adı sorumlusu uygular. Ajan DNS'e dokunmaz. Alan adının kayıt yeri doğrulanmadı.
- **O-2. Platformun alan adı ayardan gelir.** Karar sitesi `<marka>.com.tr` yazar. Marka belli olunca yalnız ayar değişir.
- **O-3. Kiracıda son kullanıcı “Website User” olur.** Bu, Karar 10'dur. Frappe 16 bu yolu engellerse işçi engeli kaynakla raporlar.
- **O-4. Giriş teması Keycloak'ın kendi tema yapısıyla kurulur.** Tema `keycloak.v2` temasından türer. Renkler ve yazılar CSS değişkeniyle verilir. Bu yol yeni teknoloji eklemez (T-1). Keycloakify (G-80), panelin tasarım tokenları hazır olunca yeniden değerlendirilir.
- **O-5. Web realm'i G-78 süreleriyle kurulur.** Mobil iş başlayınca Karar 19 süreleri mobil istemcilere uygulanır.
- **O-6. Sihirli bağlantı ve Apple ile giriş MVP'ye girer.** Bu, Karar 17'dir. Eklentiyi kimlik-realm işi T-2 notuyla seçer. Eklentinin lisansı Apache-2.0 ya da MIT olmalıdır.
- **O-7. Press dağıtımında her uygulama ayrı depoya bölünür.** Bölme `git subtree split` ile dağıtım zamanında yapılır. Geliştirmede `backend/apps/` yapısı kalır.
- **O-8. `press_tr` lisansı AGPL-3.0 olur.** Press AGPL-3.0'dır. `press_tr` Press'i aynı süreçte kullanır. En güvenli seçim budur. Öteki backend kodu MIT kalır. Hukuk görüşü alınmadı.
- **O-9. Press de Frappe 16 üzerinde geliştirilir.** Press bu sürümde yalnız yamalarla açılır. Press'in sunucu kurma akışı Frappe 16'da çalışmadan üretime çıkılmaz. Bu madde teknik borç tablosundadır.
- **O-10. Ajan servisi sağlayıcıdan bağımsızdır.** Model ve sağlayıcı ayardan gelir. Claude desteklenen sağlayıcılardan biridir. K9'daki Claude Agent SDK seçimi bu yüzden zorunlu değildir.
- **O-11. Eşitleme olaylarının kaynağını identity-sync işi seçer.** İşçi T-2 notunda en yalın açık kaynak yolu seçer. Zamanlanmış yoklama yine yasaktır (D-6).
- **O-12. `platform_core` MIT lisanslı kalır.** AGPL lisanslı bir bileşen `platform_core` içine alınmaz. Böyle bir bileşen gerekirse ayrı uygulama ya da ayrı servis olur.

- **O-13. Model geçidi `platform_core` içinde durur.** Modül `model_gecidi` olur. Kod klasörünün bugünkü adı `model_gateway` olur. Geçit sağlayıcılara düz HTTP ile bağlanır. Sağlayıcı kitaplığı kullanılmaz. Model adları yalnız kayıtta durur.
- **O-14. Kayıt önce kiracı sitesindedir.** Her kiracı kendi sağlayıcılarını, hesaplarını ve API'lerini ekleyebilir. Platformun ortak hesapları sonraki turda Press'ten site ayarına gelir.
- **O-15. Sağlık denetimi zamanlanmaz.** API'nin sağlığı gerçek çağrıların sonucundan çıkar. Elle başlatılan bağlantı denetimi de vardır (D-6).

- **O-16. `hrms_tr` lisansı GPL-3.0 olur.** `hrms_tr`, GPL-3.0 lisanslı `hrms` uygulamasını aynı süreçte kullanır. En güvenli seçim budur. Hukuk görüşü alınmadı.
- **O-17. Yapay zekâ katmanı her sitede çalışacak.** Press ve operasyon sitesi de aynı katmanı kullanmalı. Katmanın ayrı bir uygulamaya bölünmesi sonraki turda karara bağlanır.
- **O-18. Press'in geliştirme yaması geçici bir istisnadır.** `dev/press/patch-py314.sh` betiği Press'in kurulu kodunu değiştirir. Bu, M-4 kuralına aykırıdır. Yama yalnız geliştirme imajında çalışır. Üretim imajına girmez. 22 Kasım 2026 Pazar günü temiz Press v0.154.1 kaynağı denendi. Python 3.14.10 ve Frappe 16.56.0 kullanıldı. Ansible, Telegram ve Stripe paket adayları içe aktarıldı. Press kaynak farkı boştu. Eski `TypedDict` tanımı ve kaldırılan `init_telemetry` işlevi modül açılışını engelledi. İnceleme, `press/api/cookies.py:7` satırında üçüncü kaynak engelini doğruladı. Frappe 16, `get_cookie_dict_from_headers` işlevini sunmuyor. `pyproject.toml` bağımlılık şartları da aday paketlerle karşılanmadı. `--no-deps` tanı kurulumu tam çözüm veya bağımlılık kilidi değildir. İnceleme sonrası başlangıç kaynağında 13 test çalıştı. Yedi test geçti ve altı test başarısız oldu. Kaynak bütünlüğü ve yama izi denetimleri geçti. `uv pip check`, 177 pakette 32 uyumsuzluk buldu. Site ve masa denemeleri çalıştırılmadı. Yama kaldırılmadı ve borç açık kaldı. [Press değişiklik önerisi](docs/press-python314-upstream.md) hazırlandı. Öneri henüz gönderilmedi. Ardından 162 yeni etikette iki kaynak dosyası tarandı. İki dalın aynı dosyalara ait geçmişi de tarandı. `TypedDict` ve telemetri engelleri hepsinde korundu. Bu tarama çerez dosyasını veya bağımlılık çözümünü kapsamadı. Son develop commit koduyla ilk dar kapsamlı kabul testleri de başarısız oldu. [Sürüm taramasının kanıtı](docs/press-python314-version-audit.md) kaydedildi. Bu araştırma kolu kapatıldı. Kapanma koşulu borç tablosundadır. 23 Kasım 2026 Pazartesi günü O-52 kararı üretim imajı için açık bir yama dizisi kabul etti.
- **O-19. Dallar sırayla birleşir.** Sıra şudur: kimlik-realm, platform-core-kimlik, identity-sync, press-tr, platform-core-kabuk, platform-core-yz, platform-core-gecit, erisim-kurali, platform-core-mobil, ilk-dikey-dilim, kimlik-tema, integration-e2e.
  - Her birleştirmeden önce bağımsız inceleme `pass` olur.
  - `hooks.py` dosyasında çakışma çıkarsa dalın geliştiricisi çözer. Geliştirici dalı yerelde `git merge origin/main` ile günceller. Liste değerleri birleşir, hiçbiri silinmez. Örneğin iki dalın `override_whitelisted_methods` satırları yan yana kalır.
  - Birleştirmede kurulum testinin modül listesi güncellenir. `oidc_verify` kiracı imajına eklenir.
- **O-20. Ad düzeltmesi geliştirme sitelerini yeniden kurar.** Sitelerde gerçek veri yok. Bu yüzden veri taşıma yaması yazılmaz. `frappe.rename_doc` da kullanılmaz.
  - Kiracı sitesi, Press sitesi ve Keycloak realm'i silinir ve yeniden kurulur.
  - Betikten önce eski compose projesi eski adıyla kapatılır.
  - Salt okunur bir denetim `.env` ve site ayarında eski anahtar arar. Eski anahtar kalırsa uyarı verir.
  - İlk yayından sonra bu yol kapanır. O zaman her ad değişikliği veri taşıma yamasıyla yapılır (AV-26).
- **O-21. Ad ile serbest metin ayrı işlerdir.** Ad eşleşmesini yalnız naming-history-fix betiği uygular. Betik cümleye, yoruma ve Türkçe belge içeriğine dokunmaz.
  - Türkçe etiket, ileti, açıklama ve sözleşme açıklamasını her işin sahibi İngilizceye çevirir. Örneğin `mobile_change.json` etiketlerini platform-core-mobil işi çevirir.
  - Eski Türkçe metin çeviri dosyasına girer. Böylece ekran Türkçe kalır.
  - Çeviri betik çalıştıktan sonra yapılır. Bir ad kapısı kalan Türkçe adı ve etiketi bulur.
- **O-22. İki belge eski adıyla bir yönlendirme dosyası bırakır.** `PROJE-KAYDI.md` ve `docs/sozlesmeler.md` dosyalarının adı değişir. Proje sahibinin karar dosyası bu iki yolu anar. Bu yüzden eski yolda tek satırlık bir dosya kalır. Dosya yeni adı gösterir.
- **O-23. Çeviri dosyası bağlam sütunu taşır.** Biçim Frappe 16'nın CSV biçimidir: kaynak, çeviri, bağlam. Aynı İngilizce sözcük iki anlam taşıyorsa bağlam sütunu doldurulur. `tr.csv` ortak dosyadır. Bu dosyada çakışma çıkarsa dalın geliştiricisi çözer. Geliştirici dalı yerelde `git merge origin/main` ile günceller.
- **O-24. DocType JSON dosyaları Frappe'nin dışa aktarma biçimindedir.** Dosyayı Frappe'nin kendi yazdığı biçimde tutun. Anahtarlar sıralı, girinti bir boşluktur. Elle yazılan dosya bu biçime çevrilir.
- **O-25. Karar 19 süreleri bu turda uygulanır.** Bu karar O-5'in ikinci cümlesinin yerine geçer. Mobil iş başladı. Süreler şunlardır:

  | Ayar | Çalışan | Müşteri |
  | --- | --- | --- |
  | Erişim belirtecinin ömrü | 5 dakika | 5 dakika |
  | Yenileme belirteci | Her kullanımda değişir | Her kullanımda değişir |
  | Keycloak'ta boşta kalma | 1 saat | 7 gün |
  | Keycloak'ta toplam süre | 24 saat | 30 gün |
  | PWA'da Frappe çerezinin boşta kalma süresi | 1 saat | 1 saat |
  | Paket arka plandayken yerel kilit | 2 dakika | 5 dakika |
  | Pakette bağlantısız erişim | 24 saat | 72 saat |
  | PWA'da bağlantısız erişim | 8 saat | 24 saat |
  | Çıkıştan sonra taslak saklama | 7 gün | 7 gün |

  - Keycloak ayarlarını kimlik-realm işi kurar. Frappe çerez süresini platform-core-kimlik işi kurar. Paket ve PWA sürelerini sunucu tarafında platform-core-mobil işi denetler.
  - Çalışan 1 saat boşta kalırsa yeniden kimlik doğrular. Keycloak'ın açık çerezi bu adımı atlatmaz. Bunu canlı test gösterir.
  - Arka plan eşitlemesi süreleri uzatmaz. Sunucu gerçek kullanıcı işlemini ayrıca sayar.
  - MVP'de kiracı sitesinin ve telefon paketinin bütün kullanıcıları çalışan süresini alır. Müşteri süreleri Press'e uygulanır. Ayrıntı sözleşmenin 3. bölümündedir.
- **O-26. Telefon paketi bu turda yazılmaz.** Sunucu tarafı MVP düzeyinde kurulur. Paket işi açılınca `mobile.md` MVP koşulları o işe yazılır. Mağaza hesapları proje sahibindedir.
- **O-27. Müşteri kendi hesabını açabilir. Bu yüzden hesap silme yolu MVP'dedir.** Deneme akışı Keycloak kayıt sayfasıyla başlar (G-79). Kuralın dayanağı karar dosyasındaki hesap silme kuralı ve CK-6'dır.
  - Çalışan kendi hesabını açamaz. Çalışan yalnız davetle gelir.
  - Müşteri silme isteğini Press'te verir. Press kullanıcıyı önce Keycloak'ta yeniden doğrular. Keycloak'ın kendi hesap silme eylemi kapalıdır, çünkü bu eylem kullanıcıyı ilk adımda siler. Hesap ekranındaki bağlantı Press'teki silme sayfasına gider.
  - identity-sync isteği kaydeder. Sonra Keycloak kullanıcısını kapatır ve siler. Press kullanıcısını kapatır ve API anahtarlarını geçersiz kılar. Kiracı sitelerindeki kullanıcıyı kapatır. Telefon kurulumlarını ve bildirim bağlarını siler (CK-7).
  - İş kayıtları silinmez. Çalışan kartındaki kişisel alanlar O-41 kapsamına göre anonim yapılır. Çalışana bağlı iş kayıtlarındaki çalışan adı kopyaları temizlenir (O-80). Kayıtların tarihleri, tutarları ve durumları değişmez. Proje sahibi bu varsayılanı değiştirebilir.
  - Fatura kayıtları değişmez. Fatura yasal kayıttır ve kesildiği hâliyle saklanır.
  - Silinen kimliğin ham değeri saklanmaz. Yeniden açmayı engellemek için yalnız kimliğin HMAC özeti tutulur.
  - Kullanıcı bir takımın tek üyesiyse takım kapatılır ve siteleri askıya alınır. Siteler silinmez.
  - Ayrıntılı kurallar sözleşmenin 7. bölümündedir.
  - Kiracı sitesi, `clear_fields` listesindeki zorunlu olmayan alanları boşaltır. Listede zorunlu bir alan varsa sistem hata verir.
  - Sistem, boşalttığı dosya ve fotoğraf alanlarına bağlı dosya kayıtlarını siler. Başka bir kayıt dosyayı kullanmıyorsa sistem dosyayı diskten de siler.
  - Sistem, anonim yaptığı alanların eski ve yeni değerlerini kart geçmişinden temizler. Sistem bu işlemi geçmişi kimin yazdığına bakmadan yapar. Diğer alanların geçmişi kalır.
  - Anonim yapma çağrısının kendi bekleme süresi vardır (H-5). Ayarın adı `IDENTITY_SYNC_ANONYMIZE_TIMEOUT` olur. Varsayılan değer 30 saniyedir.
  - Bu değer 22 Kasım 2026 Pazar günü ölçüldü. Boş kiracıda iş en çok 2,5 saniye sürdü. Son MVP testinde yük altında yaklaşık 12 saniye sürdü.
  - Silme isteği tek bir son an taşır. Son an `IDENTITY_SYNC_ANONYMIZE_TIMEOUT` sonra gelir. Adres çözümü, bağlantı, kilit beklemesi, veritabanı beklemesi, ağ okumaları ve yeniden deneme araları bu son anı aşmaz.
  - Sonuç kayıtları ortak bir son an kullanır. Bu son an ilk son andan 5 saniye sonra gelir.
  - Servis en geç anonim yapma süresi artı 5 saniyede cevap verir. Varsayılan ayarla bu süre 35 saniyedir. Ayarın en büyük değeri 80 saniyedir.
  - Press varsayılan olarak 45 saniye, en çok 90 saniye bekler. Press zaman aşımında müşteriye "silme sürüyor" der. `dev/tests/test_deletion_timeouts.py` iki servisin sürelerini karşılaştırır.
  - Silme işinin her adımı tekrar edilebilir. Yarım kalan adımı identity-sync yeniden çağırır. Kimlik listesinden sonuç çıkarılmaz.
  - Anonim yapma adımı yalnız HTTP 200 cevabı ve iki zorunlu alanla biter (O-43). Alanı eksik ya da türü yanlış cevap işi `unknown` bırakır.
  - İş bir sonraki silme isteğinde ya da bir sonraki olayda sürer.
  - Her yeniden denemede iki yolda da sınır vardır. Bir iş en çok 5 kez denenir. İki deneme arasında en az 30 saniye geçer. Sınır kesin hatadan sonra da geçerlidir.
  - İnsanın yeniden işletmesi ve onaylı mutabakat sınırları uygulamaz.
  - Bir olay en çok 3 iş seçer. Kuyruk okuması, ağ okumaları ve yeniden deneme araları 5 saniyelik tek son anı aşmaz.
  - Her deneme işi önce kendine ayırır. Ayırma ve tamamlanma denetimi aynı veritabanı adımındadır. Aynı iş için iki deneme aynı anda çalışmaz.
  - Servis her dış yazmadan önce ayırmayı uzatır. Ayırma o andan anonim yapma süresi artı 30 saniye sürer. Böylece geç başlayan son çağrı da kapsanır.
  - Sonuç belirsizse ayırma hemen kalkmaz. Hedef son çağrı üzerinde hâlâ çalışıyor olabilir.
  - Hedef bundan da uzun çalışırsa nadiren ikinci bir çağrı gidebilir. Bu çağrı veriyi bozmaz. Kiracı aynı kimlik için aynı sonucu verir ve satır kilidi alır.
  - Hedef çağrılırken iş kilidi tutulmaz. Zamanlanmış iş kurulmaz. Denemeler biterse işi insan yeniden işletir.
- **O-28. Yapay zekâ katmanı genel Frappe erişimi değildir.** D-9 her şeyin yapay zekâyla yönetilmesini ister. AX-2 modele genel Frappe erişimi vermeyi yasaklar. İki kural şöyle birleşir:
  - Model yalnız kayıtlı araçları çağırır. Her araç kullanıcının yetkisiyle çalışır.
  - Yazma önce öneri olur. İnsan ayrı uçtan onay verir.
  - Hassas DocType'lar genel yazma araçlarına kapalıdır. Bunlar kimlik bağı, erişim kuralı, AI API, AI Account ve telefon kurulumudur. Her sahip kendi DocType'ını `ai_write_closed_doctypes` kancasına ekler. Bu kayıtlar yalnız kendi özel araçlarıyla değişir.
- **O-29. Güvenlik taramaları elle başlatılan komutlardır.** Zamanlanmış tarama kurulmaz (D-6). Komutları security-tooling işi yazar. Bandit, gizli bilgi taraması, sözleşme tabanlı API testi ve yerel DAST taraması bu kapsamdadır. CI kurulumunun teknik sahibi DevOps sorumlusudur. Ajanlar CI dosyasını değiştirmez, devir notu yazar.
- **O-30. Ad denetimi geçiş süresinde uyarı verir.** Ad denetim betiği birleşince kapı bütün dallarda 389 ad bulgusu verdi. Eski adlar ancak ad değiştirme betiği bütün dallarda çalışınca kalkar. Bu yüzden kapı ad bulgularını şimdilik yalnız yazar ve başarısız olmaz. Kip `dev/naming/enforcement.json` dosyasındaki `mode` alanında durur. Değer `advisory` ya da `enforce` olur. Başlangıç değeri `advisory` olur. Ad değiştirme bütün dallarda bitince PO bir görev açar. Geliştirici bu görevde değeri `enforce` yapar ve PR açar. `enforce` kipinde `legacy-name`, `turkish-name`, `module-name` ve `translation-binding` bulguları kapıyı durdurur. Öteki ad bulguları yine yalnız uyarıdır. Kip dosyası yoksa kapı `advisory` kabul eder ve bunu çıktısına yazar.
- **O-31. MVP performans sınırı.** Sunucu süresi okuma uçlarında p95 500 milisaniyeyi, yazma uçlarında p95 1 saniyeyi geçmez. Ölçüm geliştirme sitesinde örnek veriyle yapılır. Örnek veri 200 çalışan ve 2.000 izin kaydıdır. Her uç en az 50 kez çağrılır. Ölçümü elle başlatılan bir komut yapar ve sonucu durum dosyasına yazar. Frappe dışındaki servisler, örneğin identity-sync, kendi geliştirme kurulumunda sahte hedeflerle ölçülür. Bu ölçüm O-31 için geçerlidir, çünkü servis süresi hedef servisten ayrı ölçülür. identity-sync'te bir olay kuyruktaki silme işlerini de sürdürebilir (O-27). Bu ek iş olay başına en çok 3 iştir. Kuyruk okuması, ağ okumaları ve yeniden deneme araları birlikte en çok 5 saniye sürer. Sonucu kayda yazmak bu sürenin dışındadır. Kuyruk boşken olay yanıtı bu işten etkilenmez. 5 saniye p95 sınırı değildir. Bu süre en kötü durumun sınırıdır. Grafana ve gerçek kullanıcı ölçümü P1 işidir (G-149). Bu yüzden teknik borç tablosuna yazıldı.
- **O-32. Saklama temizliği kopya bırakmaz.** Saklama süresi dolan kayıt kalıcı silinir. Kod `frappe.delete_doc` çağrısına `delete_permanently=True` verir. Böylece “Deleted Document” tablosunda kopya kalmaz. Geri dönüş yolu veritabanı yedeğidir. V-10 kuralının geri yükleme kopyası yalnız yöneticinin iş kaydını elle silmesi için geçerlidir. Bu kural bütün modüllerin saklama temizliğine uygulanır. Örneğin model geçidi ve yapay zekâ katmanının günlük temizliği böyledir.
- **O-33. Bağımsız dal sırayı beklemez.** O-19 sırası bağımlılık içindir. Bağımsız inceleme `pass` veren ve başka dala bağlı olmayan dal hemen birleşir. Bağımlı dal bağlı olduğu daldan sonra birleşir. Örneğin press-tr ve identity-sync dalları kimlik-realm dalından sonra birleşir, çünkü ikisi de `oidc_verify` kitaplığını kullanır. ilk-dikey-dilim dalı platform-core-yz ve erisim-kurali dallarından sonra birleşir. Kapıları, modül sınırını ve ortak dosya denetimlerini GitHub CI çalıştırır. CI bu denetimleri her PR'da birleşmeden önce koşar.
- **O-34. Yasaklı adı taşıyan commit mesajı yayımlanmaz.** Yasaklı ürün adı (D-13) eski `karacaismail/frappesetup` deposunda sekiz commit mesajında kaldı. Biri `58e8dbc` kaydıdır. Müşteri 27 Kasım 2026 Cuma günü bu kaydın GitHub'a gitmesine karar verdi. Eski depoda geçmiş yeniden yazılmadı. Kod sonra `metafrappe/backend` deposuna taşındı (AJA-1518). Bu depo yeni bir geçmişle başladı. `58e8dbc` kaydı bu depoda yoktur. Bu depoda şu kurallar uygulanır:
  - Her iş `main` dalına PR ile girer. Yasaklı adı taşıyan commit hiçbir dala gönderilmez.
  - Geliştirici commit mesajını göndermeden önce denetler. Örneğin `git log origin/main..HEAD` çıktısını okur.
  - Uygunluk kapısı commit mesajlarındaki yasaklı adı yakalamaya devam eder.
  - Geçmiş yeniden yazılmaz. Zorla gönderim yapılmaz.
  - integration-e2e işinin geçici önizleme dalları uzak depoya gönderilmez. İş bitince silinir.
- **O-35. Ölçüm komutları yalnız ayrı deneme sitesinde çalışır.** Performans ölçüm komutu var olan veriye ve kuyruğa dokunmaz. Kurallar şunlardır:
  - Komut yalnız adı `perf-` ile başlayan ve `.localhost` ile biten sitede çalışır. Site ayarında `allow_performance_fixture` değeri 1 olmalıdır. Öteki sitede komut veri oluşturmadan durur.
  - Komut başlamadan önce kuyruk boş olmalıdır. Kuyruk boş değilse komut veri oluşturmadan durur. Komut başka işin kuyruğunu çalıştırmaz.
  - Komut yalnız kendi oluşturduğu kayıtları siler. Kayıtları tür ve ad çiftiyle seçer.
  - Ölçüm bitince site silinebilir. Geri yükleme gerekmez.
  - Bu kural bütün işlerin ölçüm komutlarına uygulanır.
  - Veritabanını değiştiren ölçüm testleri yalnız `perf-` sitesinde koşar, öteki sitede açık nedenle atlanır. Ölçüm mantığının testleri sahte veriyle çalışır.
  - Adı `test-` ile başlayan siteler atılabilir deneme siteleridir. Ortak test sınıflarının bu sitelerdeki toplu temizliği kabul edilir.
- **O-36. Servis belirteci kodu kimlik klasöründe durur.** Kiracı sitesi identity-sync için servis belirteci alır. Bu kod `kimlik/service_client.py` dosyasındadır. Bugünkü yol `identity/service_client.py` olur. Kurallar şunlardır:
  - Dosyayı platform-core-mobil dalı yazdı. Orkestratör bu yazımı bir kez onayladı. Mobil dal birleşene kadar dosyayı mobil çalışanı düzeltir. Birleşmeden sonra dosyanın sahibi platform-core-kimlik işidir.
  - Modülün açık yolu `platform_core.kimlik.service_client` olur. Bugünkü yol `platform_core.identity.service_client` olur. Yol `dev/modul-sinirlari.json` dosyasına eklendi.
  - Belirteç adresi Keycloak ayarlarından türetilir. Önce `keycloak_internal_url`, yoksa `keycloak_public_url` kullanılır. `mobile_identity_sync_token_url` ayarı kullanılmaz.
  - Keycloak belirteç adresi her zaman HTTPS olmalıdır. integration-e2e işi geliştirme yığınında HTTPS iç adresi sağlar.
  - T-5. Kimlik servisi adresi üretimde HTTPS olmalıdır. Yerel HTTP için `developer_mode` ve `mobile_allow_development_http` birlikte açılır. Yeni ayar varsayılan olarak kapalıdır. Mobil modül adresi ve ayarları denetler.
  - platform-core-kimlik dalı mobil dosyalarındaki değişikliklerini geri alır. Bu dosyalar `mobil/identity_sync_client.py` (bugünkü yol `mobile/identity_sync_client.py`), onun testi ve `0007-mobil-esitleme.md` notudur.
- **O-37. Birleştirmede ortak dosya ve bağımlılık kuralları.** 22 Kasım 2026 Pazar günü bütün backend dalları birleşti. Kurallar şunlardır:
  - `oidc_verify` kitaplığı iki uygulamada da `oidc_verify==0.1.0` kuralıyla istenir. Kitaplık depodadır ve sürüm paketiyle birlikte kurulur. Kural değişince güvenlik kilidi `backend/dev/security/compile-lock` ile yeniden üretilir.
  - `hooks.py` içinde her kanca bir kez atanır. Örneğin `override_whitelisted_methods` sözlüğü hem kimlik giriş kapılarını hem erişim kuralının bağlantı aramasını taşır. İkinci atama birinciyi sileceği için yazılmaz.
  - `auth_hooks` sırası şudur: kimlik servis belirteci, yapay zekâ ajan belirteci, MCP OAuth, kabuk meta veri kapısı. Belirteç kancaları kapıdan önce çalışır.
  - Press çıkış bildirim ucunda imzası doğrulanan bildirim sayaca girmez. Reddedilen bildirim dakikada 120 ile sınırlıdır. Sözleşme bu kuralı yazar. Uç denetimi bu ucu kodla eşleşen istisnayla kabul eder.
  - Semgrep istisna özeti yalnız Git'in izlediği ve yok saymadığı dosyalardan hesaplanır. Böylece geliştiricinin ön bellek klasörü özeti değiştirmez.
  - Bandit istisna listeleri birleşirken iki taraf korunur. Kod imzası artık eşleşmeyen kayıtları güvenlik işi sonraki taramada temizler.
- **O-38. identity-sync'te kiracı ve platform yetkisi ayrıdır.** Bir kiracının servis istemcisi bütün platformun kuyruğunu yeniden oynatabiliyordu. Bu açık şöyle kapanır:
  - Kiracı servis istemcisi yürütme yetkisini korur. Yetki yalnız kendi kuruluşu içindir. Örneğin kendi kuruluşuna kullanıcı davet eder.
  - Mutabakat, kuyruk yeniden oynatma ve platform listeleri yeni `IDENTITY_SYNC_OPERATOR_AZP` listesindeki istemcinindir.
  - Operatör, önizleme ve silme listelerinde `site-` ile başlayan istemci olmaz. Ayrıntı sözleşmenin 7. bölümündedir.
- **O-39. Saklama komutu yalnız süresi dolan izin kayıtlarını siler.** Komut, çalışan kaydını ve diğer HR kayıtlarını korur.
  - Hesap silme, çalışan kartındaki kişisel alanları O-41 kapsamına göre anonim yapar. Ayrıntı sözleşmenin 5. ve 7. bölümlerindedir.
  - Gönderilmiş izin kayıtları komutun kapsamı dışındadır. HRMS iptali izin hareketlerine ve devam kayıtlarına yazar. Bu izinlerin silme yolu hukuk kararından sonra ayrıca belirlenir.
  - Bağlı HR kayıtlarının saklama süresini hukuk sorumlusu belirler. Bu süre teknik borç tablosunda açık kalır.
- **O-40. Kiracı yanıtları içerik güvenliği politikası taşır.** Desk satır içi betik kullanır. Taban politika bu betiklere izin verir.
  - Taban yanıt `frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'` politikasını taşır.
  - Giriş ve Panel `default-src 'self'; script-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'` politikasını taşır.
  - Giriş ve Panel yanıtları `X-Frame-Options: DENY` taşır. Yönlendirme yanıtları da aynı başlıkları taşır.
  - Başlığı `platform_core` kancası ekler. Kanca, varsa yanıtın kendi başlığını korur. Frappe kodu değişmez.
  - Üretimde ters vekil başlığı ekleyebilir. Uygulamanın taban politikası da yürürlükte kalır.

- **O-41. Hesap silme, çalışan kartındaki kişisel alanları anonim yapar.** Sistem, çalışan kartını kullanıcı bağıyla bulur.
  - Sistem adları, iletişim ve acil durum bilgilerini ve adresleri anonim yapar.
  - Sistem pasaport numarasını, pasaportun düzenlendiği yeri, banka, sağlık, sigorta ve aile bilgilerini anonim yapar.
  - Doğum tarihi, pasaport tarihleri, devam cihazı kimliği, kan grubu ve medeni durum alanları boşalır.
  - Sistem fotoğraf alanını boşaltır ve bu alana bağlı dosya kaydını siler. Başka bir kayıt dosyayı kullanmıyorsa sistem dosyayı diskten de siler. Ortak küçük resim, ilgili son dosya kaydı silinene kadar kalır. Aynı kartta fotoğraf adresini kullanan başka dosya kaydı yoksa yükleme bağlantısı da silinir.
  - Sistem, seçili kart alanlarının eski ve yeni değerlerini değişiklik geçmişinden temizler. İK'nın yazdığı geçmiş de bu kapsamdadır. Diğer alanların geçmişi kalır. Geçmiş verisi bozuksa sistem hata verir ve mevcut geçmişi korur.
  - `clear_fields`, `redact_fields` içindeki zorunlu olmayan tek değerli alanları boşaltır. Listede zorunlu bir alan varsa sistem hata verir.
  - Eğitim ve önceki iş alt tablolarının temizliği O-80 ile kapandı.
  - Çalışana bağlı iş kayıtlarındaki çalışan adı kopyalarının temizliği de O-80 ile kapandı.

- **O-42. Erişim Semgrep onayları dosya listesine bağlıdır.**
  - Özet, beş onayın geçtiği iki dosyayı ve yetki yardımcılarını kapsar.
  - Dosya listesi `backend/dev/security/semgrep-exceptions.json` içindedir.
  - Kapsamdaki bir dosya değişirse kapı bu onayları yeniden ister.
  - Onay kapsamları çakışırsa kapı hata verir.
- **O-43. Anonim yapma adımında 404 sonuç sayılmaz.** Karar 22 Kasım 2026 Pazar günü inceleme 18 ile alındı.
  - Eski bir kiracı kimlik bağını sildikten sonra 404 dönebilir. Anonim yapma o sırada yarım kalmış olabilir.
  - Bu yüzden adım yalnız HTTP 200 cevabıyla biter. Cevap `anonymized` ve `found` alanlarını mantıksal değer olarak taşır.
  - Kimliği bilmeyen kiracı ve Press 200 ile `found: false` döner.
  - identity-sync 404 cevabında işi `unknown` bırakır. Keycloak kullanıcısını silmez.
  - Kapatma ve e-posta değiştirme adımlarında `404 IdentityNotFound` yine başarı sayılır. Bağ yoksa kapatılacak kayıt yoktur.
  - Kiracı yanıtını platform-core-kimlik işi düzeltir.

- **O-44. Kiracı, hesap silme sonucunu eşitleme hizmetine bildirir.**
  - Başarılı yanıtta `anonymized` ve `found` alanları `true` olur. Yanıt `user`, `enabled` ve `status` alanlarını da taşır.
  - Kiracı kimlik bağı veya silme kaydı bulamazsa HTTP 200 döner. Yanıt yalnız `anonymized: true` ve `found: false` alanlarını taşır.
  - Anonim yapma isteği HTTP 404 dönerse eşitleme hizmeti silme akışını durdurur. İş `unknown` kalır ve Keycloak hesabı silinmez (O-43).

- **O-45. P2 ödeme katmanı MVP'ye girmez.** Karar 23 Kasım 2026 Pazartesi günü MVP durum denetimiyle alındı. Prod, müşteriye açılacak canlı ortamdır.
  - Bugün prod ortamına yalnız deneme verisi girer (D-16).
  - MVP ilk kullanılabilir sürümdür (D-1).
  - İlk kullanıcılar ürünü alpha ve beta ortamında dener. Bu ortamlarda ödeme alınmaz.
  - iyzico ve e-fatura işi prod satışından önce biter.
- **O-46. P4 kendi kendine deneme ve “Etkinleştir” akışı MVP'ye girmez.** Karar 23 Kasım 2026 Pazartesi günü alındı.
  - MVP'de kiracıyı operatör Press ile açar.
  - Kendi kendine deneme akışı P2 ile birlikte gelir.
- **O-47. 5. ve 7. teknik borç kodda kapandı.** Karar 23 Kasım 2026 Pazartesi günü alındı.
  - Biri tema derleme adımının iki kopyasıdır. Öteki geçiş anahtarı testlerinin zaman aşımıdır.
  - İki borç “Teknik borç” tablosundan çıktı.
  - Kanıtlar “Kapanan teknik borç” bölümündedir.
- **O-48. Kayıt dışındaki 7 `BORC(mvp)` işareti kayda alınır.** Karar 23 Kasım 2026 Pazartesi günü alındı.
  - MVP durum denetimi bu işaretleri 3. bölümünde saydı.
  - Kayda girmeyen işaret de MVP geçişini engeller.
  - İki işaret kodda kapanmıştı. Bu ikisi “Kapanan teknik borç” bölümüne yazıldı.
  - Beş işaret “Teknik borç” tablosuna girdi.
- **O-49. Telefon paketi MVP'ye girmez.** Karar 23 Kasım 2026 Pazartesi günü alındı.
  - O-26 kararı geçerlidir.
  - Telefonun sunucu tarafı MVP düzeyindedir.
  - Telefon paketi borcu tabloda kalır. Bu borç MVP'yi engellemez.
- **O-50. Üç yaşam döngüsü testi prod'dan önce zorunludur.** Karar 23 Kasım 2026 Pazartesi günü alındı.
  - Testler MVP son test 3 raporundaki üç yaşam döngüsü testidir.
  - alpha ortamı için bu testler zorunlu değildir.
  - Testler TLS aracısı olan hazırlık ortamında koşar. TLS aracısı, şifreli bağlantıyı karşılayan ara sunucudur.
- **O-51. Giriş ürününün adı “AtonotA Login” olur. Giriş adresi `api.login.atonota.net` olur.** Proje sahibi bu kararı 23 Kasım 2026 Pazartesi günü verdi. Orkestratör ortam adlarına aynı gün karar verdi. Karar O-1'deki adresin yerine geçer.
  - Ad tam olarak “AtonotA Login” yazılır. İlk ve son A büyük harftir.
  - Giriş adresi prod'da `api.login.atonota.net` olur. alpha, beta ve rc ortamlarında adres `api.login.<ortam>.atonota.net` olur. Örneğin `api.login.alpha.atonota.net`.
  - Eski `id.atonota.net` ve `id.<ortam>.atonota.net` adları kalkar. Ürün canlıda değildir. Bu yüzden yönlendirme ve takma ad gerekmez.
  - Ortam değişkenlerinin adları değişmez. Örneğin `ATONOTA_ID_HOST` adı kalır. Yalnız değeri değişir.
  - Keycloak'ta yalnız görünen ad değişir. Realm adı `platform` kalır. İstemci kimlikleri ve tema klasörünün adı da kalır. Realm adı değişirse bütün dönüş adresleri ve testler bozulur. Bu değişikliğin bir kazancı yoktur.
  - Kullanıcı birçok platformla giriş yapabilir. Örneğin Google, Facebook, LinkedIn ve X kullanılabilir. Platform sayısı sınırlı değildir. Platform listesi realm verisinden gelir. Kodda sabit bir platform listesi olmaz. Testler de her platform kaydına aynı kuralı uygular.
  - Platform kendi giriş sayfasını kendi adresinde açar. Örneğin Google `accounts.google.com` adresini kullanır. Sonra tarayıcı `https://api.login.atonota.net/realms/<realm>/broker/<platform>/endpoint` adresine döner.
  - Ürün kodu MIT lisanslıdır (D-2). Keycloak'ın kendisi Apache-2.0 lisanslıdır. `identity/keycloak/event-listener/` klasörü Apache-2.0 lisanslı bir çataldır. Bu klasör kendi lisansını korur. Temadaki şablonlar da Keycloak şablonlarından türer. Bu yüzden şablonların başında kaynak notu kalır.
  - Yeni platform eklemek ve ürünü paketlemek MVP sonrasıdır. MVP'de yalnız bu kararla çelişen yerler düzeltildi.
  - DNS kayıtlarının yeni listesini DevOps sorumlusu hazırlar. Alan adı sorumlusu kayıtları girer. Ajan DNS'e dokunmaz.
  - Bu karardaki adres hükmü O-78 ile değişti. Yukarıdaki eski adres tarihçe olarak kalır.
- **O-52. Press üretim imajı açık bir yama dizisiyle derlenir.** Karar 23 Kasım 2026 Pazartesi günü alındı.
  - Bu karar O-18'in "üretim imajına girmez" hükmünü değiştirir. O-18 geçerli kalır. `dev/press/patch-py314.sh` betiği yine yalnız geliştirme imajındadır.
  - Üretim imajı `deploy/images/press.Dockerfile` dosyasıdır. Press v0.154.1 commit koduyla doğrulanır.
  - Yamalar `deploy/images/press-patches/` klasöründedir. Her yamanın başında amacı ve Press'e önerisi yazılıdır.
  - Derleme her yamadan önce `git apply --check` çalıştırır. Yama tutmazsa derleme durur. Çalışan kapta kod değiştirilmez.
  - M-4 kuralı Press kodunun değiştirilmesini yasaklar. Yama dizisi bu kurala bilinçli bir istisnadır. İstisna yalnız Python 3.14 ve Frappe 16 uyumu içindir. Ürün davranışı yamayla eklenmez. Ürün davranışı `press_tr` uygulamasına yazılır.
  - Bağımlılıklar `deploy/images/press-requirements.lock.txt` kilidinden özetle kurulur. `uv pip check` yalnız `press-pip-check.allowed` dosyasındaki iki satırı bildirebilir. Başka her uyumsuzluk derlemeyi durdurur.
  - Press bir yamanın düzeltmesini kabul edip yayımlarsa o yama silinir. Bütün yamalar kalkınca bu istisna ve O-18 borcu kapanır.
  - Ayrıntı ve deneme kanıtı [Press imajı belgesindedir](docs/dagitim/press-imaji.md).

- **O-53. Press Semgrep onayları dosya listesine bağlıdır.**
  - Liste, 19 onayın geçtiği dosyaları ve yetki yardımcılarını kapsar.
  - Liste, ortak OIDC doğrulama kitaplığını da kapsar.
  - Kapsam dışı belge ve test değişiklikleri Press onaylarını düşürmez.
  - Listelenen dosya değişirse kapı Press onaylarını yeniden ister.
  - Tam liste `backend/dev/security/semgrep-exceptions.json` dosyasındadır.
  - Bu karar önce O-43 numarasını taşıyordu. O-43 numarası anonim yapma kararına aittir. Karar 23 Kasım 2026 Pazartesi günü O-53 oldu.

- **O-54. Her geçici Press yaması kayıt altına alınır.**
  - [Yama kaydı](dev/press/patch-registry.json) geliştirme ve üretim yamalarını kapsar.
  - Press Türkiye uygulamasının ekibi her yamanın sahibidir. Kayıtta ekibin adı `press-tr` olur.
  - Ekip her Press yükseltmesinde ilgili testi yamasız imajda çalıştırır. Test geçerse ekip yamayı kaldırır.
  - `upstream` alanı Press'in asıl geliştirici deposundaki hata kaydını veya değişiklik önerisini gösterir.
  - Ekip öneriyi Press'e göndermediyse alan [yerel öneri belgesinin](docs/press-python314-upstream.md) ilgili bölümünü gösterir.
  - Depo testi eksik kayıtları ve boş alanları yakalar. Test dosyasını, sınıfını ve yöntemini de doğrular.
  - Geçici geliştirme betiği değişirse dosya özeti de değişir. Test kayıt incelemesini ister.
  - Ekip yerel önerileri Press'e gönderip bağlantıları ekleyince G-7 takibi tamamlanır. O-18 borcu açık kalır.

- **O-55. Press'in `press.` adı yalnız özel ağa açıktır. Müşteriye yalnız hesap silme akışı açılır.** Karar 23 Kasım 2026 Pazartesi günü alındı.
  - G-6, G-13 ve G-119 aynı kuralı yazar. Desk ve operatör adı yalnız Tailscale ya da özel ağdan açılır. Bu karar o kuralı kenar vekile işler.
  - MVP'de müşterinin Press'te yaptığı tek iş hesap silme isteğidir (O-27). Mağaza, fatura ve takım ekranları G-13'e göre ayrı `panel.` adında açılır. O ad MVP'de yoktur.
  - Kenar vekil müşteriye yalnız şu yolları açar:
    1. `/account-deletion` hesap silme sayfasıdır.
    2. `/assets/*` ve `/website_script.js` sayfanın dosyalarıdır.
    3. `account.sign_in` Keycloak girişini başlatır. Bu ad `press_tr.api.auth.get_login_url` ucunun açık adıdır (AJA-5417).
    4. `account.sign_in_complete` Keycloak'tan dönüşü karşılar. Bu ad `press_tr.api.auth.keycloak_callback` ucunun açık adıdır.
    5. `account.signed_out` Keycloak'ın oturum kapatma bildirimini alır. Bu ad `press_tr.api.keycloak_backchannel_logout` ucunun açık adıdır (AJA-5545). Bildirim imzalıdır. Keycloak bu bildirimi genel adresten gönderir.
    6. `account.delete` silme isteğini alır. Bu ad `press_tr.api.account.request_deletion` ucunun açık adıdır.
    7. `account.recover` hesap kurtarma isteğini alır (G-163). Bu ad `press_tr.api.account.request_recovery` ucunun açık adıdır. Bu yol 24 Kasım 2026 Salı günü eklendi. Gerekçe şudur. Anahtarını kaybeden kişi giriş yapamaz ve Tailscale ağında değildir. Yol kapalı kalırsa kurtarma akışı başlayamaz. Yöntem yalnız POST kabul eder. Bir adresten saatte en çok 5 istek gelebilir. Yöntem yalnız e-posta adresi alır ve her adrese aynı yanıtı verir. Yöntem yalnız bir inceleme kaydı açar. Anahtar değiştirmez, oturum açmaz, bağlantı göndermez. Bu sınırın IPv6 için bir açığı var. Caddy, IPv6 ile gelen kişiyi Docker ağ geçidi adresinden görür. Bu yüzden bütün IPv6 kullanıcıları aynı 5 isteklik sınırı paylaşır. Bir saldırgan bu 5 isteği harcarsa IPv6 kullanıcıları bir saat kurtarma isteği gönderemez. Bu açığı `docs/decisions/0003-keycloak-extensions.md` dosyası da yazar. Düzeltme bu kararın parçası değildir. Düzeltme ayrı bir altyapı işidir. DevOps sorumlusu bu işi AJA-507 görevinde yapar.
    8. Deneme yolu açıktır (G-79). Bu yol 30 Kasım 2026 Pazartesi günü eklendi. İş AJA-3555 işidir.
       - Gerekçe şudur. Keycloak kayıt sayfası kapalıdır. Yeni kişinin oturumu yoktur. Kişi Tailscale ağında da değildir.
       - Açılan sayfalar `/trial/`, `/trial/devam/` ve `/trial/baslat/` sayfalarıdır. Her sayfa sonundaki eğik çizgiyle ve eğik çizgisiz açılır.
       - `trial.request` deneme isteğini alır. Bu ad `press_tr.api.trial.request_signup` ucunun açık adıdır (AJA-5545). Yöntem yalnız POST kabul eder.
       - Bir adresten saatte en çok 5 istek gelebilir. Bir e-posta adresine saatte en çok 3 bağlantı gider. Bütün istekler günde 200 istekte durur.
       - Yöntem her adrese aynı yanıtı verir. Hesabı identity-sync arka planda açar. Hesabın parolası yoktur.
       - O-55'in 7. maddesindeki IPv6 açığı bu yol için de geçerlidir. Bütün IPv6 kullanıcıları aynı 5 isteklik sınırı paylaşır.
       - Joker yol eklenmedi. `/trial/*` yolu açık değildir.
    9. Giriş yapmış müşteri denemeyi başlatır ve takımına kişi çağırır (G-79). `trial.start` ve `team.invite` bu iki ucun açık adıdır (AJA-5545). İç adları `press_tr.api.trial.start` ve `press_tr.api.team.invite` olur.
  - API yolları `/api/method/` önekiyle açılır. `/api/v1/` ve `/api/v2/` önekleri açılmaz.
  - Beyaz etiket kuralı 22 Aralık 2026 Salı günü eklendi (AJA-5417). Tarayıcı 3, 4, 6 ve 7. maddedeki uçları açık adlarıyla çağırır. `press_tr` kancası her açık adı iç uca bağlar. Kenar vekil iç adı müşteriye açmaz.
  - Dağıtım sorumlusu geçişte eski üç dönüş adresini açık tutar. Sunucu isteği aynı doğrulama adımlarından geçirir.
    1. Dağıtım sorumlusu yeni adreslerle giriş ve çıkışı doğrular.
    2. Keycloak çıkış adresini `account.signed_out` olarak değiştirir.
    3. iyzico bildirim adresini `billing.payment_notice` olarak değiştirir.
    4. Test ödemesinin yalnız bir kez işlendiğini denetler.
    5. Sorun çıkarsa sağlayıcılarda eski adresleri geri yükler.
    6. Bekleyen girişler ve bildirimler bitince eski eşlemeleri kaldırır.
  - Deneme sayfalarının üç ucu 23 Aralık 2026 Çarşamba günü açık ad aldı (AJA-5545). Sayfaların formları bu adları kullanır. İç adlar kenar vekilde 404 döner.
  - Çıkış bildirimi ve ödeme bildirimi eski adreslerini korur. Bu iki çağrıyı tarayıcı yapmaz. Adresleri kimlik sunucusu ve ödeme sağlayıcısı tutar.
  - Öteki bütün yollar yalnız Tailscale adreslerinden açılır. Örneğin `/app`, `/desk`, `/dashboard` ve `/api/resource/` böyledir. Tailscale adresleri `100.64.0.0/10` ve `fd7a:115c:a1e0::/48` aralıklarıdır. Başka istek 404 alır.
  - Yerel ağ aralıkları özel sayılmaz. Gerekçe şudur. Docker, IPv6 ile gelen genel isteği `172.16.0.0/12` içinden bir adresle gösterebilir.
  - Tailscale dışından gelen istekte iki ek ret vardır. Birincisi `cmd` sorgu alanıdır. Frappe 16 `cmd` alanını yoldan önce işler. Bu alan açık bir yoldan her yönteme ulaşırdı. İkincisi ham yoldaki `..`, `//`, `%2e`, `%2f` ve `%5c` dizileridir.
  - Gövdedeki `cmd` alanını kenar vekil göremez. Bu yüzden `press_tr` de `cmd` alanını denetler. Alan yolun kendi yöntemini adlandırmazsa istek reddedilir.
  - Bu denetim Tailscale içinde de çalışır. Eski biçimde `/` adresine `cmd` gönderen bir masa ekranı bozulabilir. Bu yüzden DevOps sorumlusu alpha'da masayı Tailscale'den dener. Sonuç E-2 satırına yazılır.
  - identity-sync, Press API'lerine kenar vekilden geçmez. `identity-press` ağından `http://<Press adı>:8080` adresine gider. Bu ağda yalnız identity-sync ve `press-frontend` vardır. Ağın internete çıkışı yoktur.
  - Müşteriye yeni bir yol gerekirse yol bu listeye tek tek eklenir. Gerekçe bu karara yazılır. Joker yol eklenmez. `/assets/*` yalnız durağan dosyaları sunar.
  - DevOps sorumlusu sunucunun genel ağ arayüzünde `100.64.0.0/10` kaynaklı paketleri düşürür. Bu kural G-6 güvenlik duvarının parçasıdır.
  - Kural `deploy/compose/site.caddy.template` dosyasındadır. `deploy/tests/test_press_image.py` kuralı denetler. Test bütün şablonu da tarar. Press kabına giden satır yalnız Press bloğunda olabilir.

- **O-56. AtonotA Login ürününün geliştirmesi başladı.** Proje sahibi bu kararı 23 Kasım 2026 Pazartesi günü verdi. Proje sahibinin sözü şudur: "AtonotA Login geliştirmeleri bitsin."
  - Bu karar O-51'in son iki hükmünü değiştirir. O-51 geçerli kalır. Değişen hükümler "yeni platform eklemek MVP sonrasıdır" ve "MVP'de yalnız çelişen yerler düzeltildi" hükümleridir.
  - Realm adı, istemci kimlikleri ve tema klasörünün adı değişmez. Bu kural O-51'den gelir.
  - Ürünün kodu `identity/atonota_login/` klasöründedir. Klasör MIT lisans dosyası taşır. Keycloak ve eklentileri Apache-2.0 lisanslıdır. Liste `identity/atonota_login/THIRD-PARTY-NOTICES.md` dosyasındadır.
  - Giriş platformları veridir. Her platform `identity/atonota_login/platforms/` klasöründe bir dosyadır. Google, Facebook, LinkedIn, X ve Apple kayıtları hazırdır.
  - Realm dosyasının platform bölümü bu kayıtlardan üretilir. Komut `bin/atonota-login render --write` komutudur. Bir test iki kaynağın aynı kaldığını denetler.
  - Platformun sırları depoya girmez. Kayıt yalnız ortam değişkeninin adını yazar. Bütün değişkenleri dolu olan platform açılır. Bir değişken boşsa platform kapalı kalır ve giriş sayfasında görünmez. Açma işini `bin/atonota-login apply` komutu yapar.
  - Platformdan dönüş adresi `https://login.<kimlik tabanı>/realms/platform/broker/<platform>/endpoint` olur. Kimlik tabanı `docs/dagitim/ortamlar.md` kuralından gelir. Bu adres O-78 kararıdır.
  - Hesap bağlama kuralı `atonota-first-broker-login` akışındadır (G-160). E-posta eşleşmesi tek başına bağ kurmaz. E-posta bağlantısı da bağ kurmaz. Kullanıcı bağlamayı onaylar ve var olan hesabın parolasıyla yeniden oturum açar.
  - Parolası olmayan kullanıcı bu yolla bağ kuramaz. Bu kısıtlama bilinçlidir. Güvenli olmayan yol açılmaz.
  - Açık platform e-postanın doğrulandığını bildirmelidir. Kayıt `email_verified` iddiasını zorunlu kılar. Kullanıcı ilk girişte e-postasını kendisi yazamaz. Bu iki kural önceden ele geçirmeyi önler. Önceden ele geçirme, başkasının e-postasıyla kişiden önce hesap açmaktır. Bağımsız inceleme bu açığı buldu.
  - Facebook ve X bu iddiayı göndermez. İki kayıt hazırdır ama `"active": false` ile kapalıdır.
  - Kayıt güvenliği zayıflatan ayarları reddeder. Örnekler imza doğrulamasını kapatmak ve PKCE'yi kapatmaktır. Platform adresleri https kullanır.
  - Kuruluşların kurumsal sağlayıcıları kayıtta yoktur. `apply` komutu onları değiştirmez. `email_verified` kuralı olmayan sağlayıcıyı uyarıyla adlandırır.
  - İşlem kararı varsayılan olarak reddeder. Her işlemde en az bir zorunlu kontrol çalışır. Bitiş zamanı olmayan kanıt geçerli sayılmaz.
  - `enterprise-sso-required` rolü olan kullanıcı sosyal platformla giremez. Rolü üyelik katmanı verir.
  - Üyelik katmanı Frappe'dedir (AJA-363). Kuruluş kurumsal girişi zorunlu kılarsa etkin üye bu rolü alır. Rolü `atonota-login apply --realm-roles` komutu yazar. Komut kullanıcıyı e-postayla değil, Keycloak kullanıcı numarasıyla bulur.
  - Kuruluş kimliği kuralı (AJA-368, AJA-391). `organization` alanına Keycloak kuruluş kimliği yazılır. Bu kimlik `platform` realm'indeki kuruluşun numarasıdır. Kuruluşun adı ya da kısa adı yazılmaz. Değer Press'teki `Team.keycloak_org_id` alanıyla aynıdır. Kurulu alanın adı `custom_ptr_keycloak_org_id` şeklindedir. Kural üç kayıtta geçerlidir: `PLT Organization Membership`, `PLT Organization Sign-in Policy` ve `PLT Enterprise IdP Exception`. Alan açıklamaları da bu kuralı söyler. Kuruluş kaydı gelince alan bağlantılı alana çevrilir. Değerler değişmez.
  - Rol dosyası kiracıyla sınırlıdır (AJA-391). Bütün kiracı siteleri tek `platform` realm'ini paylaşır. Bu yüzden rol dosyası sitenin kuruluşlarını listeler. `apply` rolü yalnız bu kuruluşların üyelerinden geri alır. Üyeliği Keycloak'taki kuruluş üyeleri listesinden okur. Üye listede olmayan bir kuruluşta da varsa rolü korunur. Kuruluş listesi yoksa ya da boşsa `apply` durur ve hiçbir rolü geri almaz. Kiracı kendi kayıtlarını yazar. Bu yüzden DevOps sorumlusu beklenen kuruluşu `--organization` seçeneğiyle verir. Değeri Press'teki `Team.keycloak_org_id` alanından alır. Dosya başka bir kuruluşu adlandırırsa `apply` durur. Dosyadaki kullanıcı bu kuruluşların Keycloak üyesi değilse de `apply` durur. Böylece bir kiracı başka kiracının kullanıcısına rol veremez.
  - Canlı deneme bir hata buldu. Keycloak 26.8.2, bağlantı sonrası akışta hiçbir adım çalışmazsa girişi reddediyordu. İkinci adımı olmayan kullanıcı hiçbir platformla giriş yapamıyordu. Akışın sonuna "allow access" adımı eklendi.
  - Üç parça ürün klasöründe Frappe kullanmadan yazıldı. Bunlar işlem kararı (G-161), değer bekleyen kurallar (G-167) ve dış doğrulama gelen kutusudur (G-164). Frappe bağlantısı ilgili klasörlerin sahiplerine devredildi. Borç tablosunda yazılıdır.
  - Tanıtım sayfası (G-165) site işidir. Bu iş site dosyalarına dokunmadı.
  - Bu karar önce O-54 numarasını taşıyordu. O-54 ve O-55 numaraları başka kararlara verildi. Karar 23 Kasım 2026 Pazartesi günü O-56 oldu.

- **O-57. Press'e gidecek öneri depoda hazırdır ve gönderilmez.** Karar 23 Kasım 2026 Pazartesi günü alındı.
  - Öneri `docs/upstream/press-python314/` klasöründedir. Klasörde bir yama dizisi ve İngilizce PR metni vardır.
  - Yama dizisi üç kaynak engelini kaldırır. Bunlar `TypedDict`, telemetri ve çerez import'udur.
  - Bağımlılık sürümleri ve Telegram öneriye girmez. Her sürüm değişikliği ayrı tartışma ister. Press'in `develop` dalı Telegram'ı kendisi çözdü.
  - `CommandOutput` önerisi sınıf biçimini kullanır. Press, ruff `UP` kurallarını açık tutar. Bu kurallar sözlük biçimini de sınıf biçimine çevirir. Üretim imajındaki `0001` yaması sözlük biçiminde kalır. İki biçim aynı alanları ve türleri tanımlar.
  - Öneri üç ayrı commit taşır. Press'in commit kuralı her commit'e kapsam adı ister.
  - Gönderim dış bir depoya yazar. Gönderim proje sahibinin hesabını ve onayını ister. Ajanlar öneriyi göndermez.
  - Gönderim adımları [devir notundadır](docs/handoff/press-upstream-proposal.md).
  - Bu karar önce O-55 numarasını taşıyordu. O-55 ve O-56 numaraları başka kararlara verildi. Karar 23 Kasım 2026 Pazartesi günü O-57 oldu.

- **O-62. Press TR test paketi Press çekirdek dosyalarını karşılaştırır.**
  - Test, yerel koşudan önce ve sonra dosyaları karşılaştırır.
  - Test, dosya eklenirse, silinirse veya değişirse başarısız olur.
  - Test, kurulumda uygulanmış uyum yamalarını ilk ölçüme dahil eder.
  - Eklerin listesi ve test adımları [devir notundadır](docs/handoff/press-tr-extension-test.md).
  - Bu karar önce O-54 numarasını taşıyordu. O-54 ile O-61 arasındaki numaralar başka kararlara verildi. Karar 25 Kasım 2026 Çarşamba günü O-62 oldu.

- **O-63. Özel çağrı testleri mevcut sözleşme kaydını kullanır.**
  - G-126 için ikinci bir çağrı kataloğu oluşturulmaz.
  - Çağrı yolları, yetkileri ve hata yanıtları OpenAPI dosyalarında kalır.
  - Sahip ve durum tablosu `docs/contracts.md` dosyasında tutulur.
  - AJA-73 testleri mevcut `ai-readiness` kapısının çıkış kodunu denetler.
  - Kayıtsız Frappe çağrısı bu kapıdan geçmemelidir.
  - Servislerin özel HTTP uçları için aynı kapsama henüz kanıt yoktur.
  - Bu eksik kapanmadan G-126 tamamen kapanmış sayılmaz.
  - Yerel oturum testi gerçek Frappe istek yolunu kullanır.
  - Test oturum saklamayı ve dış bağımlılıkları taklit eder.
  - Bu test tam oturum açma akışının kanıtı değildir.
  - Gerçek alan adı ve tarayıcı kanıtı sunucu devrinde tamamlanır.
  - Devir kaydı `docs/handoff/session-call-boundaries.md` dosyasındadır.
  - Mimar AJA-117 görevinde yedi koşul koydu.
  - Beş koşulu `dev/ai_readiness/test_call_registry.py` denetler.
  - Bu koşullar misafir çağrısı, hata yanıtı, sahip tablosu, ad alanı ve sürümdür.
  - MCP çağrısı misafir kuralının tek istisnasıdır. Çağrı OAuth jetonunu kendi denetler.
  - Çağrı düzeyinde durum işareti henüz yoktur.
  - Yama ile bağlanan iki Press çağrısının eşlemesi kayıtta henüz yoktur.
  - Kapı henüz zorunlu CI denetiminde koşmaz.
  - Bu üç eksik kapanana kadar G-126 durumu "in-progress" kalır.
  - Bu karar önce O-57 numarasını taşıyordu. O-57 başka bir karara verildi. Karar 28 Kasım 2026 Cumartesi günü O-63 oldu.

- **O-77. Destek erişimi müşteri onayına bağlı dar bir yoldan açılır.**
  Karar 23 Kasım 2026 Pazartesi günü AJA-101 kapsamında alındı.
  Sistem mimarı mevcut Press yollarını AJA-162 görevinde inceledi.
  Mimar, destek onayının açık kiracı oturumunu bitirmediğini bildirdi.
  Bu nedenle yeni yol kiracı oturumu üretmez.
  - Sahip modül `press_tr.support` olur. Ana kayıt mevcut `Support Access` türüdür.
  - `press_tr.api.support`, destek modülünü çağırır. Kimlik kancası da aynı modülü çağırır.
  - Müşteri takımının sahibi onay verir. Sistem sahibi `Team.user` alanından okur.
  - Sistem destek çalışanını, takımı, siteyi ve gerekçeyi talebe bağlar.
  - Talep yalnız `Pending` durumunda açılır. Müşteri talebi ayrıca onaylar.
  - Sistem onaylayan kullanıcıyı, onay saatini ve kural sürümünü kaydeder.
  - Eski onaylarda bu kanıt yoktur. Müşteri yeni talebi onaylamalıdır.
  - Gerekçe ve kapsam değişmez. Yeni kapsam için yeni talep gerekir.
  - Normal destek süresi 3, 6, 12 veya 24 saattir.
  - Yönetici onayı ayrı talep ister. Talep yalnız bir siteyi kapsar.
  - Yönetici onayı 3 saat sürer. Talep başka izin içermez.
  - SSH ve ortak çalışma ortamına erişim kapalıdır. SSH, sunucuya komutla bağlanma yoludur.
  - İlk destek işlemi yalnız sitenin adını ve durumunu okur.
  - Her okumada sistem onayı, süreyi ve mevcut site sahibini yeniden denetler.
  - Onay geri alma ve okuma aynı kayıt kilidini kullanır.
  - Kayıt kilidi, bu işlemleri sıraya koyar. Bitmiş yanıt geri alınamaz.
  - Süre bitince sonraki okuma reddedilir. Zamanlanmış iş kurulmaz.
  - Sistem gerekçeyi ve erişim kapsamını aynı işlemde yorum kaydına yazar.
  - Yorum kaydı yazılamazsa sistem veriyi döndürmez.
  - Destek rolü taşıyan hesaplar eski Press erişim yollarını kullanamaz.
  - `System User` türü bu kısıtı kaldırmaz.
  - Normal platform yönetimi bu dar destek hizmetinden ayrı kalır.
  - Destek çalışanının yönetici oturumu ve takım kimliğine geçiş yolları kapalı kalır.
  - Müşteri sahibinin kendi sitesine giriş yolu korunur.
  - Kiracı oturumunun süre ve iptal bağı henüz yazılmadı. Bu bağ O-65 ile yazıldı.
  - Yönetici onayı kaydedilir. Bu onay henüz yönetici oturumu açmaz.
  - Gerçek ağ isteğiyle doğrulama tamamlanmadan G-18 bütünü kapanmaz.
  - [Devir notu](docs/handoff/support-access-consent.md) eksik işleri ve yerel kanıtı açıklar.
  - Bu karar önce O-57 numarasını taşıyordu. Bu depoda O-57 ile O-62 arasındaki numaralar doluydu. Karar 27 Kasım 2026 Cuma günü AJA-1620 kapsamında O-63 oldu. `main` dalı O-63 numarasını çağrı testi kararına verdi. Karar 30 Kasım 2026 Pazartesi günü AJA-3599 kapsamında O-75 oldu. `main` dalı O-75 numarasını tema testi kararına verdi. Karar 1 Aralık 2026 Salı günü AJA-4963 kapsamında O-77 oldu.

- **O-76. Destek kısıtı müşterinin kendi takım girişini kapatmaz.**
  Karar 24 Kasım 2026 Salı günü AJA-176 kapsamında kaydedildi.
  Ürün sorumlusu bu kararı görevde açıkça verdi.
  - Müşteri takımının sahibi ve üyeleri kendi sitelerine girebilir.
  - Sistem üyeliği sitenin takımındaki `Team Member` kayıtlarından doğrular.
  - Dört Press giriş yolu korunur. Bunlar yönetici, takım, site kullanıcısı ve deneme girişidir.
  - Destek rolü bu üyeliği kullanarak eski giriş yolunu açamaz.
  - Destek hesabı mevcut hesap silme sayfasından CSRF değeri alabilir.
  - CSRF, tarayıcıdan gelen sahte isteklere karşı koruma değeridir.
  - Sistem yalnız `GET` ve `HEAD` sayfa isteklerine izin verir.
  - Destek hesabı `/app` gibi diğer sayfalarda 403 alır.
  - `Administrator` için sistem işi ve insan isteği ayrı denetlenir.
  - Sistem işi, Frappe'nin bellekte oluşturduğu `frappe.local.job` kaydını gerektirir.
  - HTTP isteği varsa bu kayıt yönetici girişini açmaz.
  - İş kaydı yoksa yönetici girişi yine reddedilir.
  - Bu değişiklik yeni zamanlanmış iş kurmaz.
  - O-77 kapsamındaki kiracı destek oturumu eksikliği devam eder.
  - Bu karar önce O-58 numarasını taşıyordu. Bu depoda O-57 ile O-62 arasındaki numaralar doluydu. Karar 27 Kasım 2026 Cuma günü AJA-1620 kapsamında O-64 oldu. `main` dalı O-64 numarasını MCP kararına verdi. Karar 29 Kasım 2026 Pazar günü AJA-3114 kapsamında O-71 oldu. `main` dalı O-71 numarasını başka bir karara verdi. Karar 30 Kasım 2026 Pazartesi günü AJA-3599 kapsamında O-76 oldu.

- **O-65. Kiracı destek oturumu her istekte Press'teki onaya bağlıdır.**
  Karar 24 Kasım 2026 Salı günü AJA-177 kapsamında alındı.
  Karar O-77'deki kiracı oturumu eksikliğini kapatır.
  - Destek çalışanı Press'ten tek kullanımlık bir bilet alır. Bilet 60 saniye geçerlidir.
  - Press bileti vermeden önce onayı denetler. Açılışı gerekçesiyle yorum kaydına yazar.
  - Kiracı bileti bir kez Press'e sorar. Press bileti siler ve siteye bağlı bir anahtar verir.
  - Press bilette ve anahtarda yalnız SHA-256 özetini saklar.
  - Kiracı, destek kullanıcısının her isteğini Press'e sorar.
  - Press her soruda onayı, süreyi, site sahibini ve çalışanın rolünü denetler.
  - Bir koşul tutmazsa kiracı oturumu siler ve 403 döner.
  - Press'e ulaşılamazsa da oturum kapanır.
  - Kiracı bu denetimi diğer kimlik kancalarından sonra yapar.
  - Destek kullanıcısı yalnız tarayıcı çereziyle çalışır. Başlıkla gelen istek 403 alır.
  - Destek kullanıcısı anlık bildirim bağlantısı açamaz.
  - Press her istekteki denetimde satır kilidi almaz. Bilet işlemleri kilitle yapılır.
  - Destek kullanıcısı `support_session_user` ayarındaki sınırlı kullanıcıdır.
  - Bu kullanıcı `Administrator` olamaz. `System Manager` rolünü de taşıyamaz.
  - Yönetici onayı bu yoldan oturum açmaz. Yönetici oturumu ayrı bir iştir.
  - Press'in iki yeni misafir ucunu yalnız kiracı sunucusu çağırır. Uçlar O-55 gereği özel ağda kalır.
  - Gerçek ağ denemesi yapılmadı. [Devir notu](docs/handoff/support-tenant-session.md) kalan işi anlatır.
  - Bu karar önce O-59 numarasını taşıyordu. Bu depoda O-57 ile O-62 arasındaki numaralar doluydu. Karar 27 Kasım 2026 Cuma günü AJA-1620 kapsamında O-65 oldu.

- **O-66. Destek kullanıcısının kiracıdaki rollerini müşteri seçer. Her istekteki Press sorusu G-18 için engel değildir.**
  Karar 24 Kasım 2026 Salı günü AJA-245 kapsamında yazıldı. Kararı A Takımı PO verdi.
  Karar O-65'daki iki açık ürün sorusunu kapatır.
  - Destek kullanıcısına kiracıda varsayılan rol verilmez.
  - Destek kullanıcısının rollerini müşteri seçer.
  - `System Manager` ve `Administrator` rolleri her zaman yasaktır.
  - Bu kural dalın bugünkü davranışıdır. Kod değişmedi.
  - Kiracı, destek kullanıcısının her isteğini Press'e sorar. Bunun hız etkisi G-18 için engel değildir.
  - Hız etkisinin ölçümü MVP sonrasına kalır.
  - Bozuk gövdeli isteğe misafir uçların 500 dönmesi Frappe'nin varsayılanıdır. Bu davranış bu işte değişmedi.
  - Bu karar önce O-60 numarasını taşıyordu. Bu depoda O-57 ile O-62 arasındaki numaralar doluydu. Karar 27 Kasım 2026 Cuma günü AJA-1620 kapsamında O-66 oldu.

- **O-64. Yerel dış MCP kanıtında resmî Python SDK kullanılır.**
  - Karar 23 Kasım 2026 Pazartesi günü alındı. Görev AJA-57 kapsamındadır.
  - İstemci `mcp==1.29.0` sürümüdür. Lisansı MIT olarak yayımlanmıştır.
  - Bu sürüm mevcut sunucunun `2025-11-25` MCP protokolünü destekler.
  - SDK keşfi, giriş kodunu ve PKCE denetimini yürütür. Araç çağrısını da SDK yapar.
  - SDK, istemci geliştirmek için hazır bir kitaplıktır. PKCE, giriş kodunun başka istemcide kullanılmasını önler.
  - MCP Inspector da düşünüldü. Tekrar koşan Python betiği bu görevde daha az araç gerektirir.
  - Yeni paket yalnız test ortamına kurulur. Frappe uygulamasının bağımlılıkları değişmez.
  - Doğrudan sürüm `requirements.txt` dosyasındadır. Çözülen sürümler `requirements.lock.txt` dosyasındadır.
  - Kitaplığın bakımı resmî MCP Python SDK ekibindedir. Sürüm değişince yerel akış tekrar denenir.
  - Geri dönüş, bu test istemcisini kaldırmaktır. Üretimde OAuth ayarı açılmaz.
  - Test tam realm kopyasını kullanır. Üç MCP istemcisi yalnız ayrı test ortamında açılır.
  - Test hesabı uydurma veridir. Giriş formunu HTTP ile doldurmak tarayıcı kanıtı sayılmaz.
  - Parola, giriş kodu ve belirteç sonuç kaydına yazılmaz. Belirteçler bellekte tutulur.
  - Çalıştırma yolu [yerel istemci belgesindedir](e2e/mcp_oauth/README.md).
  - Bandit dört sabit değeri sır sandı. Değerler protokol ayarı ve test etiketidir.
  - İstisnalar yalnız ilgili satır ve işlem özetiyle eşleşir. Tarama ve kurallar açık kalır.
  - İstisnaların sahibi `mcp-oauth-client` işidir. Bitiş 22 Şubat 2027 Pazartesi günüdür.
  - Bu karar önce O-57 numarasını taşıyordu. O-57 ile O-63 arasındaki numaralar başka kararlara verildi. Karar 27 Kasım 2026 Cuma günü O-64 oldu.

- **O-80. Hesap silme, çalışanın ad kopyalarını da temizler.** Karar 24 Kasım 2026 Salı günü AJA-51 ile alındı. Kapsamı SAFe System Architect AJA-127 görevinde belirledi. Bu karar O-41 borcunu kapatır.
  - Alan listeleri HRMS TR kancasındadır. Platform Core içine HRMS belge adı yazılmaz. Platform Core yalnız iki genel anahtar okur: `child_tables` ve `linked_name_copies`.
  - Eğitim ve önceki iş satırları silinmez. Satırdaki seçili alanlar temizlenir. Örneğin okul, bölüm, şirket adı ve önceki maaş temizlenir.
  - Metin alanı “[REDACTED]” olur. Sayı alanı 0 olur. Seçim alanı boşalır.
  - Zorunlu bir alan boşalacaksa sistem hata verir. Hata yalnız bir satır yazılacağı zaman çıkar. Çalışan kaydı olmayan kullanıcının silmesi bu yüzden durmaz.
  - Benzersiz bir metin alanına sistem satırın adını da yazar. Örneğin değer “[REDACTED] HR-ATT-0001” olur. Böylece iki satır aynı değeri almaz.
  - Şirket içi görev geçmişi korunur. Bu tablo şirketin kendi kaydıdır.
  - Başka bir üst kayda bağlı satır değişmez. Sistem satırı üst belge türü, tablo adı ve üst kayıt adıyla bulur.
  - Çalışan adının kopyasını tutan bütün kurulu kayıt türleri kapsamdadır. Kapsam 28 Kasım 2026 Cumartesi günü AJA-2682 ile genişledi. Önceki kapsam yalnız üç kayıt türüydü.
  - Kanca 53 kayıt türünü sayar. Bunların 5'i alt tablodur. Örnekler `Leave Ledger Entry`, `Expense Claim` ve `Payroll Employee Detail` türleridir.
  - Bu kayıtlarda yalnız çalışan adı değişir. Tarihler, tutarlar ve durumlar korunur. Taslak, gönderilmiş ve iptal edilmiş kayıtlar aynı kurala uyar.
  - Bağlantı alanının adı her türde `employee` değildir. Örneğin `Employee Grievance` türünde bağlantı `raised_by` alanıdır. Ad alanı da değişebilir. Örneğin `Job Requisition` türünde ad `requested_by_name` alanındadır.
  - `Activity Cost` kaydının başlığı da çalışan adını taşır. Sistem bu başlığı da temizler.
  - Sistem alt tablo satırını çalışan bağlantısıyla bulur. Sistem üst kaydın geçmişinde yalnız bu çalışanın satırlarını temizler. Başka çalışanın satırı değişmez.
  - `test_hook_covers_every_installed_employee_name_copy` testi kancayı kurulu siteyle karşılaştırır. Kancada olmayan bir ad kopyası türü bu testi düşürür.
  - Kapsam dışı bırakılan tür yoktur. PO bir türü kapsam dışı bırakırsa tür testteki `NAME_COPY_EXCEPTIONS` listesine ve bu karara yazılır.
  - Değişiklik geçmişi aynı kapsamla temizlenir. Bu kural eklenen, silinen ve değişen satırları kapsar. Geçmişi başka bir kullanıcı yazmış olabilir.
  - Sistem geçmişi bugünkü bağlantıyla sınırlamaz. Örneğin çalışanı X'ten Y'ye geçen kaydın geçmişinde X'in adı temizlenir. Tablodan silinmiş satırın üst kaydı da temizlenir. Bu kural 29 Kasım 2026 Pazar günü AJA-3150 ile eklendi.
  - Sistem satırları sayfa sayfa yazar. Bir sayfada 500 satır vardır. Değer satıra göre değişmiyorsa sayfa tek komutla yazılır.
  - Çalışan bağlantısı başlığı gösteriyorsa iş kaydının geçmişindeki çalışan alanı da temizlenir. Başlık gösterilmiyorsa bu alan kalır.
  - Kayıt bir çalışandan ötekine geçerken ad kopyası da değişir. Sistem bu satırda da yalnız silinen kişinin adına `[REDACTED]` yazar. Öteki çalışanın adı kalır.
  - Başlık ayarı sonradan kapanmış olabilir. Sistem eski başlıkları ayar kapalıyken de arar ve temizler.
  - Sistem çalışan alanının değişiklik satırını silmez. Sistem yalnız silinen kişinin tarafına `[REDACTED]` yazar. Öteki çalışanın tarafı kalır. Böylece sonraki bir hesap silme, kaydın eskiden kime bağlı olduğunu yine bulur. Bu kural 1 Aralık 2026 Salı günü AJA-4982 ile eklendi.
  - Başlık gösterilirken geçmiş, çalışanın kayıt kimliğini değil görünen adını taşır. Sistem bu durumda geçmişi çalışanın bugünkü ve eski adlarıyla arar. Eski adlar çalışan kaydının kendi geçmişinden okunur. Bu kural 1 Aralık 2026 Salı günü AJA-4982 ile eklendi.
  - İş kaydı başka çalışana geçtiyse sistem yalnız silinen kişinin dönemindeki ad değişikliklerini temizler. Örneğin kayıt X'ten Y'ye geçer ve Y'nin adı sonra düzeltilir. X silinince Y'nin ad düzeltmesi geçmişte kalır. Bu kural 1 Aralık 2026 Salı günü AJA-4982 ile eklendi.
  - Aynı dönem kuralı alt tablo satırlarında da geçerlidir. Örneğin bordro satırı X'ten Y'ye geçer. X silinince Y'nin o satırdaki ad düzeltmesi geçmişte kalır.
  - Bir eksik bilinir. İki çalışan aynı görünen adı taşıyabilir. Adaş çalışan bu adı eskiden taşımış da olabilir. Ad, başka çalışanın kayıt kimliğiyle de aynı olabilir. Silinen kişinin kayıt kimliği başka çalışanın adıyla da aynı olabilir. Geçmiş yalnız görünen adı taşıyorsa sistem bu adın kime ait olduğunu bilemez. Sistem bu durumda o adla arama yapmaz. Başka çalışana geçmiş kayıtta silinen kişinin adı kalabilir. Adaş çalışanın geçmişi ise korunur.
  - Adaş çalışanın hesabı daha önce silinmiş olabilir. O silme, çalışan kartındaki adı da temizler. Bu yüzden silme kaydı ortak adın HMAC özetini tutar. Adın kendisi kaydedilmez. Sonraki silme bu özeti okur ve adı yine ortak sayar. Bu kural 2 Aralık 2026 Çarşamba günü AJA-6071 ile eklendi.
  - Bağlantı ve ad kopyası ayrı geçmiş satırlarında değişebilir. Örneğin kayıt önce X'ten Y'ye geçer. Ad kopyası sonraki satırda düzeltilir. X silinince sistem bu satırdaki X adını da temizler. Sistem yalnız başka çalışanda olmayan adları böyle temizler. Bu kural 2 Aralık 2026 Çarşamba günü AJA-6071 ile eklendi.
  - Silinen kişiye bağlı bir kaydın geçmiş verisi bozuksa hesap silme durur. Sistem bütün yazıları geri alır.
  - Başka bir kaydın bozuk geçmişi hesap silmeyi durdurmaz. Örneğin kişinin adı başka kaydın bozuk notunda geçebilir. Sistem görünen adla bulduğu bozuk geçmişi atlar. Kayıt kimliğiyle bulunan bozuk geçmiş silmeyi yine durdurur. Bu kural 2 Aralık 2026 Çarşamba günü AJA-6071 ile eklendi.
  - Kurulu olmayan belge türü ve alan atlanır. Örneğin bordro modülü yoksa bordro adımı çalışmaz.
  - Testler `apps/hrms_tr/hrms_tr/test_api.py` dosyasındaki `EmployeeAnonymizationTest` sınıfındadır.
  - İki eksik bilinir. HRMS'te “Employee Naming By” ayarı “Full Name” olabilir. Bu durumda çalışan kaydının adı kişinin adıdır. Sistem bu adı değiştirmez. İş kayıtlarındaki çalışan bağlantısı da bu adı taşır.
  - Çalışan bağlantısı başlığı gösterebilir. Bu durumda Frappe başlığı başka belgelerin geçmişine de yazar. Sistem yalnız kancadaki kayıt türlerinin geçmişini temizler. Çalışan bağlantısı olan ama ad kopyası tutmayan türlerin geçmişi temizlenmez. Örnek `Vehicle Log` türüdür.
  - Dinamik bağlantılı kayıtlar kapsam dışındadır. Örnek `Payment Entry` kaydıdır. Karşı taraf türü `Employee` olunca çalışanın adı `party_name` alanında kalır. Bu üçüncü eksiktir. Eksik `docs/gap-backlog.md` dosyasında da yazılıdır.
  - Bu eksikler borç tablosundadır. Depo ad ayarını değiştirmez. Yerel test sitesinde değer “Naming Series” idi. Müşteri ayarı “Full Name” yaparsa ilk eksik ortaya çıkar.
  - Bu karar önce O-57 numarasını taşıyordu. Sonra O-63 numarasını taşıdı. O-63 numarası `main` dalında başka bir karara verildi. Karar 29 Kasım 2026 Pazar günü O-65 oldu. O-65 numarası da `main` dalında başka bir karara verildi. Karar 1 Aralık 2026 Salı günü O-78 oldu. O-78 numarası da `main` dalında kimlik alan adı kararına verildi. Karar 2 Aralık 2026 Çarşamba günü O-79 oldu. O-79 numarası da `main` dalında yapay zekâ aracı kimliği kararına verildi. Karar 3 Aralık 2026 Perşembe günü O-80 oldu.
- **O-81. HRMS TR menüsü “Sidebar” kaydıyla gelir.** Karar 6 Aralık 2026 Pazar günü AJA-7178 ile alındı.
  - G-107, “Workspace Sidebar” kaydını ister. Kurulu Frappe 16.56.0 sürümünde bu kayıt türü arşivdir. Frappe bu türe yeni kayıt yazdırmaz.
  - Frappe, uygulamanın `workspace_sidebar` klasörünü artık siteye işlemez. Kanıt `frappe/desk/doctype/sidebar/convert_fixtures.py` dosyasının açıklamasıdır.
  - Bu yüzden uygulama “Sidebar” kaydı taşır. Kayıt modül dosyasıdır ve `standard` değeri 1 olur.
  - Bildirim de modül dosyasıdır. Bildirimin kanalı “System Notification” olur. Bildirim, kaydı açan kullanıcıya gider.
  - Bildirim gövdesi HTML dosyasıdır. Markdown, şablondaki alt çizgileri bozdu ve bildirim hiç gitmedi.
  - Rol, erişim kuralı, alan ayarı ve özel izin kayıtları süzgeçli aktarımla gelir. Süzgeçler `hrms_tr/hooks.py` dosyasındaki `fixtures` listesidir.
  - Erişim kuralı dosyasının adı `03_plt_access_rule.json` oldu. Frappe aktarımı bu adla yazar.
- **O-67. AJA-72 mevcut yetki ve oturum davranışlarını sınar.** Kararı sistem mimarı AJA-163 görevinde doğruladı.
  - A Takımı bu test işinde yeni rol yönetimi kurmaz.
  - Aşağıdaki iki tespit eski kaynağa aittir. Eski kaynak `karacaismail/frappesetup` deposudur.
  - Tespitin dalı `pc/p1-identity-tests-roles` dalıdır. Commit `2c3ddc46` kodludur. Tarih 23 Kasım 2026 Pazartesi günüdür.
  - O kaynakta `Tenant Admin` rolü ve sınırlı rol yönetimi uçları yoktu.
  - O kaynakta Frappe parola ve başarısız giriş ayarlarını kuran kod da yoktu.
  - Bu depoda iki tespit geçerli değildir. Durum 1 Aralık 2026 Salı günü kaynaktan okundu.
  - `Tenant Admin` rolü bu depoda vardır. Rolü `aa03d82d` kodlu commit 25 Kasım 2026 Çarşamba günü ekledi.
  - Rolün kuralları `apps/platform_core/platform_core/access/tenant_admin.py` dosyasındadır.
  - Rol yönetimi uçları `apps/platform_core/platform_core/api/access.py` dosyasındadır.
  - Uçlar `list_role_permissions`, `set_role_permission`, `remove_role_permission` ve `list_permission_logs` adlarını taşır.
  - Parola ve başarısız giriş ayarlarını `identity/session_policy.py` dosyasındaki `apply` işlevi kurar.
  - O-25 oturum süresi geçerlidir. Bu karar G-43, G-53 ve G-62 için kapanış kararı vermez.
  - Kalan test açığı ayrı bir konudur. A Takımı açığı `docs/handoff/identity-role-test-gaps.md` dosyasında izler.
  - A Takımı PO sonraki işleri AJA-165 görevinde ayırır.
  - Bu karar önce O-57 numarasını taşıyordu. O-57 ile O-66 arasındaki numaralar başka kararlara verildi. Karar 27 Kasım 2026 Cuma günü O-67 oldu.

- **O-68. G-52 için yasal saklama süresi açık kalır.**
  - Hukuk sorumlusu kişisel veri ve denetim kayıtları için süreleri belirler.
  - Ekip süreler belli olunca silme kurallarını ve testleri günceller.
  - G-64 kapsamındaki işlem ve maliyet kayıtları da bu karara bağlıdır.
  - Testler ve açık işler [devir notundadır](docs/handoff/privacy-audit.md).
  - Bu karar önce O-57 numarasını taşıyordu. O-57 numarası başka bir karara verildi.
  - O-62 numarası da `main` dalında başka bir karardadır. Açık PR'lar O-63 ile O-67 arasındaki numaraları kullanıyor.
  - Karar 27 Kasım 2026 Cuma günü O-68 oldu.

- **O-69. Press e-postaları Türkçe şablonla ve denetimli gönderimle çıkar (G-17, G-47).** Karar 27 Kasım 2026 Cuma günü alındı.
  - Altı Türkçe şablon Press şablonuyla aynı adı taşır. Frappe'nin Jinja yükleyicisi uygulamaları ters sırayla arar. Bu yüzden önce `press_tr` dosyası okunur. Press kodu değişmez (M-4).
  - Press konu satırlarını `_()` olmadan yazar. `make_email_body_message` kancası Press v0.154.1 konularını tam eşleşmeyle Türkçe konuya çevirir. Bilinmeyen konu değişmez. Press sürümü değişince liste yeniden denetlenir.
  - Gönderim `override_email_send` kancasından geçer. Frappe 16 bu kancayı alıcı döngüsünün içinde çağırır. Alıcı durumu, yeniden deneme ve hata kaydı Frappe'de kalır.
  - Frappe'nin kendi STARTTLS çağrısı sertifikayı doğrulamaz (`frappe/email/smtp.py`). Bu yüzden kanca bağlantıyı sertifika doğrulamasıyla kendisi açar.
  - Gönderim kuralı Frappe kullanmayan bir modüldedir: `press_tr/outbound_email/delivery.py`. Mimar ortak kitaplık önerdi. Kitaplığı Press imajına koymak, dev-ortam işinin kurulum zincirini değiştirmeyi gerektirir. Bu yüzden ilk adımda modül `press_tr` içinde kalır.
  - Frappe 16'da hazır e-posta kotası yoktur. Kota Redis sayacıyla günlük tutulur. Sayaç site önekli anahtarda atomik artar. Kota sınırı şimdilik site ayarından okunur.
  - Gönderim ayarı yoksa hiçbir e-posta çıkmaz. Ayrıntı ve sunucu adımları [devir notundadır](docs/handoff/outbound-email.md).

- **O-70. G-132 adres testleri kimlik sınırını ayrı doğrular.**
  - Sistem Mimarı, AJA-81 görevinde bu sınırı değerlendirdi.
  - `is_safe_redirect` yalnız güvenli dönüş yolunu denetler. Bu işleve kişisel veri sezgisi eklenmez.
  - Testler, Keycloak'a giden giriş ve çıkış adreslerini denetler.
  - Giriş adresinin alanları sözleşmedeki listeyle aynı kalır. Kişisel değerler adrese taşınmaz.
  - Giriş sonrası dönüş yolunu çağıran ekran verir. Backend bu yolu aynen döndürür.
  - Kişisel adlı kayıtlar için kalıcı vekil kimlik gerekir. Bu ayrı bir backend işidir.
  - Ekranı ve filtreleri yeniden açma işi `atonota-web` kapsamındadır.
  - G-132 gereksinimi bu testlerle bütünüyle kapanmaz.
  - Bu karar önce eski depoda O-57 numarasını taşıyordu. Karar 27 Kasım 2026 Cuma günü bu depoda O-70 oldu. O-63 ile O-69 arasındaki numaraları açık PR'lar kullanıyor.

- **O-71. G-83 yerel geçit tanımı canlı kurulum kanıtı değildir.**
  - Karar 23 Kasım 2026 Pazartesi günü AJA-85 için yazıldı.
  - Mimari görüş AJA-111 görevinde alındı.
  - MVP'de ayrı sunucu ajan döngüsü kurulmaz. Model çağrısını mevcut geçit yapar.
  - Ayrı ajan servisi MVP sonrasında kurulur. PostgreSQL ve Redis kurulumu açık kalır.
  - Ortak konuşma verisi kiracı veritabanına taşınmaz.
  - Hetzner veri konumunu DevOps mühendisi sunucuda doğrular.
  - G-88 bağlamı mevcut MCP çağrısında taşınır. Bağlam ek yetki vermez.
  - Sunucu bütün bağlam kayıtlarının okuma iznini denetler.
  - Her yazma ayrı önizleme ve insan onayı ister.
  - Panel, dar ekran ve klavye parçası kapsam dışı: atonota-web.
  - Devir notu `docs/handoff/ai-service-setup.md` dosyasındadır.
  - Sunucu kodu AJA-2660 işinde yazıldı. Kod `ai/page_context.py` dosyasındadır.
  - Ara teslim kanıtı `docs/handoff/ai-service-setup-status.md` dosyasındadır.
  - Bu karar önce O-56 numarasını taşıyordu. O-56 ile O-70 arasındaki numaralar başka kararlara verildi. Karar 28 Kasım 2026 Cumartesi günü AJA-2436 taşımasında O-71 oldu.

- **O-72. Panel oturumu ve başlangıç verisi yerel testlerle sınanır.**
  - İki kullanıcı yalnız kendi yetkisine açık çalışma alanlarını görür.
  - Çalışma alanı yetkisi değişince sunucu eski yanıtı kullanmaz.
  - Operatör adresi ve anlık olay akışı üretim benzeri ortamda ayrıca sınanır.
  - Kalan adımlar [devir notunda](docs/handoff/session-bootstrap.md) yer alır.
  - Bu karar önce O-57 numarasını taşıyordu. Karar 27 Kasım 2026 Cuma günü yeni depoda O-63 oldu.
  - O-63 numarası başka bir karara verildi. Bu karar O-72 oldu.

- **O-73. Çıkışta oturumun sunucu kayıtları hemen silinir.** B Takımı Architect bu kararı 23 Kasım 2026 Pazartesi günü verdi.
  - Bu karar önce O-58 numarasını taşıyordu. Karar 27 Kasım 2026 Cuma günü yeni depoda O-64 oldu. O-64 numarası `main` dalında başka bir karara verildi. O-63 ile O-69 arasındaki numaraları açık PR'lar kullanıyor. Karar 29 Kasım 2026 Pazar günü O-71 oldu. Ana dal da bu numarayı kullandığı için çıkış kararı O-73 oldu.
  - Her kiracı ayrı bir Frappe sitesidir. Redis anahtarlarının başında site adı vardır. Bu yüzden bir sitenin kaydı öteki siteye açılmaz.
  - Çıkışta iki kayıt daha silinir. Birincisi oturumun etkinlik anahtarıdır: `kimlik_activity:sid:<sid>`.
  - İkincisi kullanıcının başlangıç verisi önbelleğidir. Sunucu `v2` ön ekli kayıt yazar. Çıkışta sunucu kullanıcının `v1` ve `v2` kayıtlarını siler.
  - Sunucu her kullanıcı için ayrı bir panel sürümü tutar. Sürüm anahtarı 600 saniye sonra silinir.
  - Çıkış işlevi önce panel sürümünü değiştirir. Sonra kullanıcının panel kayıtlarını siler.
  - Panel isteği, hazırlıktan önce sürümü okur. Sunucu yanıtı bu sürümü içeren anahtara yazar.
  - Sunucu yazımdan sonra sürümü Redis'ten tekrar okur. Yerel kopyayı kullanmaz.
  - Sürüm değişmişse veya silinmişse sunucu yazdığı kaydı siler. Bu davranış AJA-3697 kararını uygular.
  - Kullanıcının etkinlik anahtarı silinmez: `kimlik_activity:user:<kullanıcı>`. Kullanıcının başka cihazdaki oturumu bu anahtarı okur.
  - Silme işini tek bir işlev yapar: `session_policy.forget_session`. İşlevi beş yol çağırır.
  - Birinci yol kullanıcının kendi çıkışıdır: `sign_out.logout_current_session`.
  - İkinci yol Keycloak'ın arka kanal çıkışıdır: `sign_out.handle_logout_token`. Bu yol Frappe'nin `on_logout` tetiğini çalıştırmaz. Bu yüzden işlev burada açıkça çağrılır.
  - Üçüncü yol yeni oturumun kimlik denetimi düşünce çalışır: `sign_in._close_new_session`.
  - Dördüncü yol Frappe'nin yerleşik çıkış adresidir. Bu yol `on_logout` kancasını çağırır.
  - Beşinci yol oturumun boşta kalma süresinin dolmasıdır. Sunucu oturumu kapatınca kayıtları siler.
  - Önbellek araması site önekini ve kullanıcı adını taşır. Kullanıcı adındaki `*`, `?`, `[`, `]` ve `\` işaretleri kaçışlıdır. Böylece arama başka kullanıcının anahtarını bulmaz.
  - Yeni sunucu ucu açılmadı. Siteler arası çağrı kanalı da açılmadı. Böyle bir kanal G-13 sözleşmesini bozar.
  - Kiracı değişiminde arayüz eski sitenin `logout` ucunu çağırır. Sunucu aynı temizliği yapar. Arayüz adımları kapsam dışıdır: atonota-web.
  - Çağrı gitmezse kayıtlar kendi sürelerinde düşer. Oturum 1 saat boşta kalınca kapanır (O-25). Başlangıç verisi 60 saniye sonra düşer.
  - Önce oturum silinir, sonra önbellek temizlenir. Önbellek temizliği hata verirse sunucu hatayı günlüğe yazar. Oturum yine kapanır. Kayıtlar kendi sürelerinde düşer.
  - Çıkış, panel sürümünü değiştirir ve panel kayıtlarını siler. Sürüm yoksa panel isteği yalnız boş anahtara yeni sürüm yazar.
  - Başka bir işlem önce sürüm yazarsa panel isteği yanıtı önbelleğe yazmaz. Panel, önbelleğe yazdıktan sonra sürümü yeniden okur. Sürüm değişmişse veya silinmişse panel yazdığı kaydı siler.
  - Testler `identity/tests/test_session_cleanup.py` dosyasındadır. Gerçek iki siteli deneme [devir notunda](docs/handoff/session-bootstrap.md) yer alır.

- **O-74. AJA-84 kullanım ve kredi kapsamı.** Karar 23 Kasım 2026 Pazartesi günü yazıldı.
  - AJA-133 mimari incelemesi mevcut süre aşımı sözleşmesini korur.
  - Gönderilmediği kanıtlı çağrı ayrılan krediyi serbest bırakır.
  - Gönderilmiş olabilecek çağrının tutarı korunur. Yönetici gerçek ücreti doğrular.
  - Kullanım ve araç günlükleri aynı konuşma izini kullanır. Ham başlık saklanmaz.
  - Ortak iz üreticisi iki modül arasında döngü kurmaz.
  - Yönetici özeti aynı sitenin tüketimini gösterir. Kullanıcı ve hesap toplamları ayrı döner.
  - Para birimleri toplanmaz. Bilinmeyen ücret doğrulanmış ücret sayılmaz.
  - Konuşma içeriği saklanmaz. Konuşma içeriği için kayıt deposu yoktur.
  - Konuşma üst verisi 90 gün saklanır. Üst veri, kayıtlardaki `session_id` izidir. Bu karar 2 Aralık 2026 Çarşamba günü AJA-5650 işinde verildi.
  - Elle çalışan saklama komutu 90 günden eski izi boşaltır. Kayıtların kendisi 365 gün kalır.
  - Çoklu site takım toplamı Press gerektirir. G-87 bütünüyle kapanmaz.
  - G-90 hukuki aktarım onayı kod işi değildir. Hukuk sorumlusu bu parçayı tamamlar.
  - SA-15 ödeme bağı P2'ye bağlıdır. P2, MVP kapsamının dışındadır.
  - Ayrıntılı devir `docs/handoff/ai-usage-credit.md` dosyasındadır.
  - Bu karar önce O-57 numarasını taşıyordu. Sonra O-63 oldu. O-57 ile O-73 arasındaki numaralar başka kararlara verildi. Karar 30 Kasım 2026 Pazartesi günü O-74 oldu.

- **O-75. Tema testlerindeki ek konsol ekranları ayrı bir deneme realm'inde sınanır.** Karar 23 Kasım 2026 Pazartesi günü alındı.
  - Bağlı hesaplar, gruplar ve kuruluşlar konsolun menüsüne yeni satırlar ekler.
  - Bu özellikler asıl deneme realm'inde açılsaydı var olan görsel referansların hepsi değişirdi.
  - Bu yüzden testler `theme-test-features` adlı ikinci bir realm kurar. Kaynak asıl realm dosyasıdır. Ek ayarlar `theme-features.json` dosyasındadır.
  - Yazarak aranan seçim alanı da bu realm'dedir. Alan 12 seçenekli bir kullanıcı profili alanıdır.
  - Tema betiği bir durumda odağı taşır. Konsol, seçim alanında seçilen seçenekten sonra odağı sayfa gövdesine düşürür. Betik odağı alana geri verir.
  - Ayrıntı [tema belgesindedir](identity/keycloak/themes/identity/README.md).
  - Bu karar eski depoda O-57 numarasını taşıyordu. O-57 numarası burada başka bir karara verildi. Karar 28 Kasım 2026 Cumartesi günü O-63 oldu.
  - O-63 ile O-74 arasındaki numaralar `main` dalında başka kararlara verildi. Karar 30 Kasım 2026 Pazartesi günü O-75 oldu.

- **O-78. Kimlik ürününün alan adı ayrı ayardır: `IDENTITY_DOMAIN`.** Proje sahibi `idpass` adını ve `idpass.dev` alan adını onayladı (AJA-4305). System Architect kuralı 30 Kasım 2026 Pazartesi günü yazdı (AJA-4396). Kod AJA-4427 işiyle geldi. Bu karar O-51'deki adres hükmünün yerine geçer.
  - Ayarın adı `IDENTITY_DOMAIN` olur. Değer kök alan adıdır, örneğin `idpass.dev`. Değerde `https://`, yol ve port olmaz.
  - Ayar `brand.env` dosyasında durur. Dosyada `PRODUCT_NAME`, `BRAND_DOMAIN` ve `IDENTITY_DOMAIN` bulunur. Varsayılan değer yoktur. Ayar yazılmazsa derleme durur.
  - Alan adı ortamın değil markanın bilgisidir. Bu yüzden ayar ortam dosyalarına yazılmaz. Ortam farkını `ATONOTA_HOST_LABEL` taşır.
  - `IDENTITY_DOMAIN`, `BRAND_DOMAIN` ile aynı denetimden geçer. İki değer aynı olabilir. `BRAND_DOMAIN` altındaki bir ad reddedilir. Örneğin `alpha.atonota.net` reddedilir, çünkü ortam adlarıyla çakışır.
  - Adresleri `deploy/release.py` üretir. `ATONOTA_ID_BASE_HOST` prod'da `<IDENTITY_DOMAIN>` olur. Öteki ortamlarda `<etiket>.<IDENTITY_DOMAIN>` olur.
  - Giriş adresi `ATONOTA_ID_HOST` değeridir: `login.<ATONOTA_ID_BASE_HOST>`. prod'da `login.idpass.dev` olur. beta'da `login.beta.idpass.dev` olur. Ayarın adı O-51'deki gibi kalır.
  - Geçit adresi `ATONOTA_ID_API_HOST` değeridir: `api.<ATONOTA_ID_BASE_HOST>`. prod'da `api.idpass.dev` olur.
  - Keycloak `KC_HOSTNAME` değeri `https://${ATONOTA_ID_HOST}` olarak kalır. Bu yüzden `issuer` değeri `https://login.<ortam>.idpass.dev/realms/platform` olur. prod'da ortam parçası yoktur.
  - O-51'deki eski giriş adı biçimi hiçbir yerde üretilmez. Yönlendirme ve takma ad da olmaz. Ürün canlıda değildir.
  - Hiçbir servis `Domain=<IDENTITY_DOMAIN>` çerezi yazmaz. Yazarsa prod çerezi alpha'ya da gider.
  - Platform adresleri değişmez. Press, kiracı ve Jenkins adresleri `BRAND_DOMAIN` ayarından gelir.
  - Geçit varsayılan olarak her yola 404 verir. Bir yol hizmeti hazır olunca tek tek açılır. Nedeni proje kaydına yazılır. Bugün liste boştur.
  - Geçidin arkasına şu hizmetler gelecek: KYC sağlayıcı bildirimi ve KYC sonucu (G-164), giriş platformu listesi (G-159), hesap bağlama ve oturum kapatma (G-160, G-163), hesap silme isteği (O-27).
  - Şunlar geçitte hiç durmaz: Keycloak OIDC uçları, Keycloak yönetim konsolu ve yönetim API'si, `identity_sync` işletim yolları, `/v1/events` ve `/healthz`. OIDC uçları `login.` adresinde kalır. Yönetim konsolu hiçbir açık adreste yoktur (G-144).
  - DNS kayıtlarını ve platform panellerindeki dönüş adreslerini insanlar günceller. Ajan DNS'e ve canlı sunucuya dokunmaz.
  - O-58 ile O-74 arasındaki numaralar başka kararlara ya da açık PR'lara verildi. Bu yüzden karar önce O-75 oldu.
  - `main` dalı O-75 numarasını tema testi kararına verdi. Karar 1 Aralık 2026 Salı günü önce O-76 oldu.
  - `main` dalı aynı gün O-76 ve O-77 numaralarını destek erişimi kararlarına verdi. Karar aynı gün O-78 oldu.

- **O-79. Yapay zekâ aracı kimlik kullanımını açıkça ayırır.**
  AJA-82 görevi, yerel araçla servis kullanımını ayrı tutar.
  Mimarın AJA-170 incelemesi bu sınırı önerdi.
  `own_user`, kullanıcının mevcut yerel aracıdır.
  `service_account`, ayrı Press hesabıyla yalnız operasyon araçlarını kullanır.
  `delegated`, kısa süreli Press kullanıcı iznini yalnız bellekte tutar.
  Keycloak girişi, Press erişim izninin yerine geçmez.
  Aracı izni tek hedef taşır. Her kullanımda hedef yeniden denetlenir.
  Mevcut `fsat_` izni, rastgele üretilen ve sunucuda kaydı tutulan bir değerdir.
  Bu düzeltme, `fsat_` iznini imzalı JWT olarak sunmaz.
  İmzalı izin kanıtı, ortak doğrulama kitaplığının ayrı testlerinden gelir.
  Destek onayı AJA-101 görevindedir. Bu dal destek kodunu değiştirmez.
  Gerçek hesap, bağlantı sınırı ve OAuth kurulumu sunucu devrinde doğrulanır.
  Yerel testler gerçek Press denemesi yerine geçmez.
  - Bu karar önce O-57 numarasını taşıyordu. Sonra O-63 oldu. O-57 ile O-74 arasındaki numaralar başka kararlara verildi. Karar 30 Kasım 2026 Pazartesi günü O-75 oldu.
  - `main` dalı O-75 ile O-78 arasındaki numaraları başka kararlara verdi. Karar 2 Aralık 2026 Çarşamba günü O-79 oldu.
- **O-82. Kişisel adlı kayıtlar bağlantıda vekil kimlikle anılır (G-132).**
  - Bazı kayıtların adı kişisel veridir. Örneğin User kaydının adı e-postadır. Contact ve Employee kaydının adı kişi adı taşıyabilir.
  - Kayıt adı adres çubuğuna girerse kişisel veri tarayıcı geçmişine ve sunucu günlüğüne yazılır. Bu yüzden bağlantılar kayıt adını taşımaz.
  - Bu üç türün her kaydı bir vekil kimlik alır. Vekil kimlik, kayda verilen rastgele ve kalıcı bir koddur. Alanın adı `custom_plt_surrogate_id` olur.
  - Sistem kimliği Python `secrets` modülüyle üretir. Kimlik 128 rastgele bit taşır. Kimlik kaydın içeriğinden türetilmez.
  - Kimlik `rid_` ile başlar. Sonra `a` ile `p` arasında 32 harf gelir. Kimlikte rakam ve `@` işareti yoktur. Bu yüzden kimlik e-postaya, telefona, TCKN'ye ve VKN'ye benzemez.
  - Kayıt kaydedilince ya da yeniden adlandırılınca kimlik aynı kalır. Kopya yeni kimlik alır. Kullanıcı kimliği değiştiremez. Veritabanında tekil indeks vardır.
  - Kimliği bilmek yetki vermez. Okuma ucu `platform_core.api.record_identity.resolve_record` adını taşır. Uç, oturumdaki kullanıcının o kayıttaki okuma iznini Frappe'nin izin sistemiyle denetler.
  - İzinli kullanıcı kaydın adını alır. Kayıt adı kişisel veri olabilir. Ekran bu adı adrese yazmaz, yalnız veri isteğinde kullanır.
  - Öteki her durumda yanıt tek bir "bulunamadı" yanıtıdır (G-130). Durum kodu 404 olur. Oturumsuz istek, izinsiz kullanıcı ve kapsam dışı belge türü bu yanıtı alır. Bozuk kimlik ve olmayan kimlik de bu yanıtı alır.
  - Aynı kullanıcı için var olan ve olmayan kimliğin yanıtı aynıdır. Durum kodu, gövde ve başlıklar aynıdır. Böylece yanıt kaydın var olup olmadığını belli etmez.
  - "Bulunamadı" yanıtı kayıt adını, istenen kimliği ve hata ayrıntısını taşımaz.
  - Uç oturumsuz isteğe açıktır. Neden şudur: Frappe oturumsuz isteğe kendi 403 yanıtını verir. Bu yanıt ucun var olduğunu ve yanıtın farklı olduğunu gösterirdi. Uç oturumsuz istekte veritabanına bakmaz.
  - Uç yalnız okur ve yalnız GET isteğini kabul eder. Sınır, kullanıcı başına 60 saniyede 240 istektir. Oturumsuz istekte sınır adres başına sayılır.
  - Genel `is_safe_redirect` doğrulayıcısı değişmedi. Giriş sonrası dönüş yolunu tarayıcı getirir. Yolda e-posta varsa sorun yolu üreten ekrandadır (AJA-81).
  - Sözleşme `contracts/platform_core-record-identity.openapi.yaml` dosyasıdır. Ekran tarafına kalan işler [devir notundadır](docs/handoff/g132-surrogate-id.md).
  - G-132 bu kararla kapanmaz. Ekran, adreslerde vekil kimliği kullanınca kapanır.
  - O-74 ile O-80 arasındaki numaralar `main` dalında ya da açık PR'larda başka kararlara verildi. Bu yüzden karar 3 Aralık 2026 Perşembe günü O-81 oldu.
  - `main` dalı O-81 numarasını başka bir karara verdi. Karar O-82 oldu.

- **O-84. Dil ve sayfalama kanıtı mevcut Frappe yollarını kullanır (G-73, G-150).**
  - Tarih biçimi için dil ayarı önceliklidir. Dil ayarı boşsa site ayarı geçerlidir.
  - Sayı biçimini site ayarı belirler.
  - Liste testi her sayfayı sunucudan ayrı ister.
  - Alt tablo testi yalnız seçilen üst kaydın satırlarını ister.
  - Bu karar eski depoda O-58, sonra O-63 numarasını taşıyordu. Bu depoda O-63 ile O-81 arasındaki numaralar başka kararlara verildi. Açık PR'lar O-82 ve O-83 numaralarını kullanıyor. Karar 22 Aralık 2026 Salı günü AJA-2447 kapsamında O-84 oldu.

- **O-85. Liste ucu bir sayfada en çok 20 satır döndürür (G-150).**
  - Uç `platform_core.api.collection.list_records` adını taşır.
  - İstek daha büyük sayfa isterse sunucu sayfayı 20 satırda keser. İstek hata almaz.
  - Frappe liste sorgusu kendi başına üst sınır koymaz.
  - 20 sayısı Frappe liste görünümünün varsayılan sayfa boyutudur. Bu yüzden normal istek değişmez.
  - Uç izinler için `frappe.get_list` kullanır. Uç istenen, süzülen ve sıralanan her alanın okuma iznini ayrıca denetler.
  - Alt tablo yalnız tek üst kaydın içinde okunur. İstek `parent`, `parenttype` ve `parentfield` süzgecini vermelidir. Eksik süzgeç 417 alır.
  - Kullanıcı üst türü, üst kaydı ve tablo alanını okuyamıyorsa istek 403 alır.
  - Üst kayıt yoksa istek yine 403 alır. Böylece kayıt adları yoklanamaz.
  - Bazı kayıt türleri yalnız kayıt başına izin kancası taşır. Bu türlerin liste koşulu yoktur. Uç bu türleri 403 ile reddeder. Liste dışa aktarımı da aynı kuralı uygular.
  - Sıralamanın sonuna `name` eklenir. Böylece iki sayfa aynı satırı göstermez.
  - Uç en çok 1.000.000 satır atlar. Daha derin istek 417 alır.
  - Bu karar eski depoda O-64 numarasını taşıyordu. Bu depoda O-64 başka bir karara verildi. Karar 22 Aralık 2026 Salı günü AJA-2447 kapsamında O-85 oldu.

- **O-86. Operatör kimliği ve personel girişi (AJA-98, AJA-2370).**
  - Bu karar eski depoda O-57 numarasını taşıyordu. O-57 başka karara verildi. O-63 ve O-64 numaraları da başka kararlara verildi. O-71 numarası da AJA-2436 taşımasında başka karara verildi. Karar 29 Kasım 2026 Pazar günü O-72 oldu. Ana dal O-72 ile O-74 numaralarını başka kararlara verdi. Karar 30 Kasım 2026 Pazartesi günü O-75 oldu. `main` dalı O-75 ile O-78 numaralarını başka kararlara verdi. Karar 2 Aralık 2026 Çarşamba günü O-79 oldu.
  - `main` dalı 3 Aralık 2026 Perşembe günü O-79 numarasını yapay zekâ aracının kimlik kararına verdi. Karar aynı gün O-80 oldu.
  - `main` dalı O-80 numarasını hesap silmede çalışan adı kopyalarının temizliği kararına verdi. Karar 7 Aralık 2026 Pazartesi günü O-81 oldu.
  - `main` dalı 6 Aralık 2026 Pazar günü O-81 numarasını HRMS TR menüsü kararına verdi. Karar 13 Aralık 2026 Pazar günü O-82 oldu.
  - `main` dalı O-82 numarasını G-132 vekil kimlik kararına verdi. O-84 ve O-85 de başka kararlara gitti. Proje kaydına göre O-83 numarasını açık bir PR kullanıyor. Karar 23 Aralık 2026 Çarşamba günü O-86 oldu.


SAFe System Architect, AJA-197 görevinde rol eşlemesini belirledi.
Press insan hesapları, site ayarındaki kimlik bağıyla sınırlandırılır.
Kod yalnız önceden hazırlanmış hesapları kullanır.
İnsan hesabı ve servis hesabı aynı listede bulunamaz.
Personel girişinin sahibi ilgili uygulamanın kimlik modülüdür.
İki kimlik modülü birbirini çağırmaz.
Yeni bağımlılık veya uygulama eklenmez.
Press kancaları kişisel hesabı denetim kaydına yazar.
Giriş kaydı, Keycloak görev rolünü de tutar.
Kayıt, istek gövdesini ve gizli anahtarı içermez.

Fatura rolü için özel izinler kurulumda ve güncellemede uygulanır.
Normal kullanıcının doğrudan mali yazıları istek girişinde reddedilir.
Press'in iç faturalama kodunun gerekli izinleri korunur.
Kayıt olayında tüm yazıları reddeden kanca kullanılmaz.
Böylece normal takım kaydı ve abonelik faturası bozulmaz.
Gerçek çalışma kanıtı için hazırlık ortamındaki testler yine gerekir.

Operasyon sitesi personel eşlemesi ayrı ayarla açılır.
Varsayılan kiracı giriş akışı bu ayarı kullanmaz.
Destek rolünün adı `Agent` olur. `HD Agent` bir kayıt türüdür.
DevOps sorumlusu, Helpdesk sürümünü imaj kilidinde tam Git kaydıyla sabitler.
Sürüm sabitlenene kadar personel girişi kapalı kalır.
Destek rolü kaldırılınca görevli kaydı pasif olur.
Son personel rolü kaldırılınca sistem giriş isteğini reddeder.
Sistem önce yalnız bu yetki iptalini veritabanına kaydeder.
Böylece giriş reddinin geri alma işlemi eski yetkiyi geri getirmez.
Bu anda iş işlemi ve yeni oturum henüz başlamamıştır.
Bu dar istisna iki kimlik dönüş yoluyla sınırlıdır.
Diğer isteklerde erken veritabanı kaydına izin vermez.
Hiçbir operatöre `System Manager` rolü verilmez.
İki sınırlı yönetici rolü bu turda ek izin taşımaz.
[Devir notu](docs/handoff/operator-identity.md) eşlemeyi, kanıtı ve kalan işleri açıklar.

- **AJA-6687, bölüm 4. Giriş adresi `pass.` ile başlar.** Bu karar O-78'deki giriş adresi kuralının yerini alır.
  - Giriş adresi prod ortamında `pass.idpass.dev` olur.
  - Giriş adresi alpha ortamında `pass.alpha.idpass.dev` olur.
  - Giriş adresi beta ortamında `pass.beta.idpass.dev` olur.
  - Giriş adresi rc ortamında `pass.rc.idpass.dev` olur.
  - Kimlik geçidinin prod adresi `api.idpass.dev` olarak kalır.
  - Giriş adresini `ATONOTA_ID_HOST` ayarı taşır.

## Karar sitesine işlenecek farklar

Backend kararları karar sitesinin bazı maddelerini değiştirdi. Site ayrı bir işte, kendi denetimleriyle güncellenir. Farklar şunlardır:

| Sitedeki madde | Yeni durum | Kaynak |
| --- | --- | --- |
| K1: Press Frappe 15 üzerinde çalışır. | Press de Frappe 16 üzerinde çalışır. | D-7, O-9 |
| K9: Claude Agent SDK ve adı yazılı Claude modelleri | Sağlayıcıdan bağımsız ajan servisi ve model geçidi | D-9, D-11, O-10 |
| G-84: Kiracı MCP'si `frappe_mcp` ile kurulur. | `frappe/mcp` deposu arşivlendi. Katmanı `platform_core.ai` kurar. | Karar notu 0002 |
| Rail 5: Onay `confirm=true` alanıyla verilir. | Modelde onay alanı yoktur. Onay insan oturumundaki ayrı uçtan gelir. | Sözleşme 10. bölüm |
| G-64: Günlük model, token ve maliyet tutar. | Bu alanlar “AI Usage Log” kaydındadır. | Karar notu 0002 |
| G-57: Kiracıda kullanıcı “System User” olur. | Son kullanıcı “Website User” olur. | D-5, O-3 |
| G-80: Tema Keycloakify ile yapılır. | Tema Keycloak'ın kendi tema yapısıyla yapılır. | O-4 |
| Rail 4: Saatlik yoklama ve gece mutabakatı | Zamanlanmış iş yok. Mutabakat elle başlar. | D-6, O-11 |
| Keycloak'ın sunucu adı `id.atonota.net` | Giriş ürününün adı “idpass” olur. Giriş adresi `pass.idpass.dev` olur. Geçit adresi `api.idpass.dev` olarak kalır. | O-78, AJA-6687 bölüm 4 |

## Değişmeyen sınırlar

- Türkiye'deki kişilerin verisi güvence kurulmadan Hetzner'e konmaz (Karar 27). Bu tur yalnız yerel ortamda ve örnek veriyle yürür.
- Sunucu, DNS, yasal kutu ve ödeme hesabı işleri insanda kalır.
- Kod `metafrappe/backend` deposundadır (AJA-1518).
- İş `main` dalına PR ile girer. PR'ı ProPR birleştirir.
- Hiçbir ajan `main` dalına yerelde birleştirme yapmaz. Hiçbir ajan `main` dalına doğrudan push etmez.
- Canlıya yükleme bu turda yapılmaz.

## Kişisel veri

Bu turda gerçek kişisel veri yoktur. Saklama süresi ve silme yolu MVP yayınından önce yazılır (G-15). Kişisel veri taşıyan kayıtlar şunlardır:

| Kayıt | Kişisel veri | Saklama | Silme yolu |
| --- | --- | --- | --- |
| “User” ve kimlik bağı | E-posta, ad, Keycloak kimliği | Hesap açık kaldıkça | Hesap silme isteği |
| Keycloak giriş olayları (`LOGIN`, `LOGOUT`, `LOGIN_ERROR`) | Kullanıcı kimliği (`userId`), IP adresi ve olay zamanı. Parola, kod ve oturum anahtarı tutulmaz | 25 ay (`eventsExpiration: 65836800` saniye, 762 gün; 26 Aralık 2026 proje sahibi kararı, 5651 sayılı kanun, G-117, [0033 karar notu](docs/decisions/0041-login-event-retention-and-integrity.md)) | Süre dolunca Keycloak olay deposu süresi geçmiş kayıtları siler |
| “AI Action Log” | Kullanıcı adı, IP adresi, hedef kaydın adı (`target_name`). Hedef adı e-posta olabilir. Konuşma izi (`session_id`) | 365 gün (Rail 5). Konuşma izi 90 gün kalır | `platform_core.api.ai.purge_logs` komutu elle çalışır. Aynı komut 90 günden eski konuşma izini boşaltır |
| “AI Usage Log” | Kullanıcı adı. Konuşma izi (`session_id`) | 365 gün. Bütçe ve fatura denetimi bu süreyi ister. Konuşma izi 90 gün kalır | Aynı silme komutu elle çalışır. Model geçidi 90 günden eski konuşma izini boşaltır |
| “AI Action Proposal” | Kullanıcı adı ve önizlemedeki kişi bilgisi. Örneğin çalışan adı ve izin tarihleri | Karar ya da süre dolumundan sonra 30 gün | Aynı silme komutu elle çalışır. Önizleme yalnız gerekli bilgiyi tutar |
| Hesap silme isteği (O-27) | E-posta ve Keycloak kimliği | İş bitene kadar | İş bitince kayıt anonim yapılır |
| identity-sync kayıt dosyası | Keycloak kullanıcı kimliği. E-posta ve ad tutulmaz | İş bitene kadar | İş bitince kimlik HMAC izine çevrilir (O-27) |
| `PLT Organization Membership` kaydı | Kullanıcının e-postası (`user`), kuruluşun kimliği ve kaydeden hizmet hesabı (`added_by`) | Üyelik sürdükçe. Biten üyelik kaydı bitişten sonra 2 yıl (24 ay) kalır. Süre `ended_membership_retention_months` site ayarından okunur. Süre bitiş zamanından (`ended_on`) başlar (26 Aralık 2026 proje sahibi kararı, CC-P348) | Saklama temizliği elle çalışır: `bench anonymize-ended-memberships` komutu ya da `platform_core.api.membership_retention.anonymize_ended_memberships` ucu. Temizlik e-postaları siler, kaydın değişiklik geçmişini de siler. Kuruluş ve durum kalır. Etkin `PLT Legal Hold` kaydı olan kullanıcının kayıtları değişmez. Kaydı yalnız `identity-sync` yazar; elle oluşturma, değiştirme ve silme reddedilir (CC-P346) |
| Kurumsal giriş rol dosyası (`export_realm_roles`) | Keycloak kullanıcı numarası (`subject`) ve kuruluşun Keycloak kimliği. E-posta ve ad tutulmaz | `apply` komutu bitene kadar. Dosya Git'e girmez ve 0600 izniyle yazılır | DevOps sorumlusu `apply` bitince dosyayı elle siler |
| Takım daveti (`PTR Team Invitation`) | Davet edilen kişinin e-postası, daveti kullanan ve iptal eden kişi | Şirketin saklama kaydı süresi dolana kadar. Süreyi proje sahibi seçer | Saklama temizliği (`press_tr.api.retention.purge_expired_records`) şirketin davetlerini kalıcı siler. “Deleted Document” içinde kopya kalmaz. Şirketin bir saklama kaydında hukuki bekletme varsa hiçbir kayıt silinmez. Kişisel kayıt türlerinin tek listesi `TEAM_PERSONAL_DOCTYPES` adını taşır (CC-P223) |
| HRMS TR çalışan ve izin kayıtları | Ad, izin tarihleri, onaylayan kişi | İş ilişkisi sürdükçe. Yasal saklama süresini hukuk sorumlusu belirler. Bu madde teknik borçtur | Hesap silme, çalışan kartındaki alanları O-41 kapsamına göre anonim yapar. İş kayıtları kalır (O-27). Alt tablolardaki kişisel alanlar ve iş kayıtlarındaki ad kopyaları temizlenir (O-80). |

Mesaj içeriği ve araç girdisi günlüğe yazılmaz. Günlük yalnız girdinin özetini tutar.

## Teknik borç

Kod dışı borç bu bölüme yazılır. Her satırda eksik, etki, sorumlu ve kapanma koşulu bulunur.

| Borç | Etki | Sorumlu | Kapanma koşulu |
| --- | --- | --- | --- |
| `BORC(mvp)`: Dış MCP istemcileri OAuth 2.1 ile giremez | Özellik varsayılan olarak kapalı. Yerel testler dönüş adresini, kaynak alanını ve 3 saniyelik süre sınırını doğruladı. | platform-core-yz | Tam realm, `resource-indicators` özelliğiyle hazırlanır. Hazır bir MCP istemcisiyle uçtan uca OAuth akışı doğrulanır. |
| `BORC(mvp)`: Üretim işçi sayısı ölçülmedi | 50 eşzamanlı telefonda 4 Gunicorn işçisiyle istemci p95 1 saniyeyi aştı. Sunucu süresi sınırın altında kaldı | DevOps sorumlusu | Üretim kapasite ölçümü yapılır ve işçi sayısı ölçümle seçilir |
| `BORC(mvp)`: identity-sync canlı Keycloak, Press ve kiracı ile denenmedi | Sahte hedeflerin kaçırdığı uyumsuzluk üretimde çıkabilir | integration-e2e | Uçtan uca test gerçek servislerle geçer |
| `BORC(mvp)`: Bazı tema ekranları sınanmadı | Görünüm hatası fark edilmeyebilir | kimlik-tema | Sınanmamış ekranların listesi boşalır |
| `BORC(mvp)`: Çalışan adı bazı yerlerde kalabilir (O-80) | “Employee Naming By” ayarı “Full Name” olursa çalışan kaydının adı ve bağlantılar kişinin adını taşır. Bağlantı başlığı açıksa ad kopyası tutmayan kayıt türlerinin geçmişinde başlık kalır. Örnek `Vehicle Log` türüdür. Dinamik bağlantılı kayıtlarda da ad kalır. Örnek `Payment Entry` kaydıdır | platform-core-kimlik ve ilk-dikey-dilim | Hesap silme bu ayarda çalışan kaydını anonim adla yeniden adlandırır ya da silmeyi durdurur. Başlık kopyası bütün çalışan bağlantılarının geçmişinden temizlenir. Dinamik bağlantılı kayıtlardaki ad da temizlenir |
| `BORC(mvp)`: Performans ölçümü yalnız elle yapılır (O-31) | Canlı darboğaz görülmez | DevOps sorumlusu | P1'de Grafana ve gerçek kullanıcı ölçümü kurulur (G-149) |
| `BORC(mvp)`: İzinlerin ve bağlı HR kayıtlarının yasal saklama süresi yok (O-39) | Silme zamanı belli değil | Hukuk sorumlusu | Hukuk sorumlusu süreleri proje kaydına yazar. İzin komutu yalnız taslak ve iptal edilmiş izinlerde site ayarındaki süreyi uygular. Bağlı HR kayıtları için silme yolu ayrıca belirlenir. |
| `BORC(mvp)`: Press'in sunucu kurma akışı Frappe 16'da çalışmıyor | Press üretime çıkamaz | press-tr işi ve DevOps sorumlusu | Sunucu kurma akışı Frappe 16 ile hazırlık ortamında çalışır |
| `BORC(mvp)`: Press geliştirme yaması açık kaldı (O-18). Üretim imajı da beş yamayla derlenir (O-52) | M-4 ihlali sürüyor. Temiz v0.154.1 kaynağında `TypedDict`, telemetri ve çerez import'u başarısız. Üretim imajında bu üç engel ve Telegram engeli `deploy/images/press-patches/` yamalarıyla aşıldı. Bağımlılıklar kilitle kuruldu. `uv pip check` yalnız frappe-mcp'nin iki bilinen satırını bildiriyor. [Öneri ve test kanıtı](docs/press-python314-upstream.md) hazırlandı. Öneri henüz gönderilmedi. Gönderilmeyen öneri kabul edilmez. Üç kaynak engelinin yama dizisi ve PR metni `docs/upstream/press-python314/` klasöründe hazırdır (O-57). Sonraki adım önerileri Press deposuna göndermektir. Bu adımın sahibi proje sahibidir. Gönderim dış bir depoya yazar ve proje sahibinin hesabını ister. Öneri metnini press-tr işi yamalarla güncel tutar. [162 yeni etiketin iki dosyalık taraması](docs/press-python314-version-audit.md) ilk iki engeli kaldıramadı. | press-tr işi | Press, Python 3.14 ve Frappe 16 üzerinde yamasız açılır ya da düzeltmeler Press'e kabul edilir. Kabul edilen her düzeltmenin yaması silinir. Tam bağımlılık denetimi, kaynak bütünlüğü, site ve masa testleri geçer. |
| Bandit istisnaları 22 Şubat 2027 Pazartesi günü sona erer | Süresi dolan istisna taramayı durdurur | dev-ortam ve security-tooling | Sahipler her istisnayı yeniden inceler |
| Telefon paketi yok (O-26). Bu borç MVP'yi engellemez (O-49) | Mağaza koşulları sınanmadı | Proje sahibi ve sonraki tur | Paket işi açılır ve `mobile.md` MVP koşulları geçer |
| `BORC(mvp)`: Sihirli bağlantı eklentisi Keycloak 26.1.4 için yazıldı | Eklenti Keycloak'ın iç arayüzlerini kullanır. Keycloak yükseltmesi eklentiyi bozabilir. İşaret `identity/keycloak/Dockerfile` dosyasındadır | kimlik-realm | Eklentinin çalışan Keycloak sürümü için yayımı çıkar. Yayım yoksa her Keycloak yükseltmesinde `identity/keycloak/tests/test_magic_link.py` yeniden koşar |
| `BORC(mvp)`: identity-sync'in bazı veritabanı okumaları son ana bağlı değildir | Son an, isteğin en geç bitmesi gereken zamandır. Başka bir süreç yazarken okuma en çok 5 saniye bekleyebilir. Örnekler `is_processed`, `dead_letter_state` ve `progress` okumalarıdır. İşaret `docs/gap-backlog.md` dosyasının identity-sync bölümündedir | identity-sync işi | İki bağlantılı bir test, okuma beklerken de olay yanıtının 5 saniyelik sınırı aşmadığını gösterir |
| `BORC(mvp)`: AtonotA Login Frappe bağlantısı yarım (O-56) | İşlem kararı ucu (AJA-230) ve doğrulama bildirimi ucu (AJA-231) var. Bildirim ucu `platform_core.api.atonota_login.verification_notice` adını taşır. Doğrulama sağlayıcısı seçilmedi. Bu yüzden `atonota_verification_secret` ayarı yoktur ve uç 503 döner. Doğrulamayı başlatan kod da yoktur. Bu kod `verification_api.open_attempt` işlevini çağıracak. Canlı deneme `not_run` | platform-core-kimlik ve erisim-kurali | Sağlayıcı seçilir ve kendi imza bağdaştırıcısı yazılır. Doğrulamayı başlatan akış `open_attempt` çağırır. Deneme ortamında bir bildirim baştan sona işlenir |
| `BORC(mvp)`: Kuruluş üyeliği ve kurumsal giriş rolü elle taşınır (G-160, AJA-363) | Üyelik `PLT Organization Membership` kaydındadır ve idpass'ten `identity-sync` ile türetilir (CC-P346). Kuruluşun giriş kuralı `PLT Organization Sign-in Policy` kaydındadır. Üyelik kanıtı etkin üyelik kaydından gelir. Masaüstü rolü üyelik kanıtı vermez. `required_realm_roles` işlevi zorunlu kurumsal girişin rolünü bulur. Rolü `atonota-login apply --realm-roles` komutu Keycloak'a yazar ve geri alır. DevOps sorumlusu rol dosyasını elle taşır. Bu yüzden rol bir sonraki `apply` çalışmasına kadar eski kalır. Keycloak hesabı olmayan üye dosyaya girmez. Bu üye ilk girişini sosyal platformla yapabilir. Rol bir sonraki `apply` çalışmasında gelir. Kuruluş kaydı yine yoktur. Canlı Keycloak denemesi `not_run` | platform-core-kimlik ve kimlik-realm | Rol, üyelik değişince beklemeden uygulanır. İlk giriş adımı üyeliği Keycloak'ta da denetler. Deneme ortamında zorunlu kurumsal girişli üye Google ile giremez |
| `BORC(mvp)`: Tek etkin üyelik kuralı yalnız `validate` içinde denetlenir (AJA-368) | Aynı kullanıcı ve kuruluş için iki kayıt aynı anda açılırsa ikisi de geçebilir. Veritabanında tekil kısıt yoktur. Kayıtları yalnız `identity-sync` açar. Bu yüzden risk düşüktür | platform-core-kimlik | Veritabanı aynı kullanıcı ve kuruluş için ikinci etkin kaydı reddeder. Ya da kayıt açılırken satır kilidi alınır. İki eşzamanlı kayıt açan bir test bunu gösterir |
| `BORC(mvp)`: Facebook ve X girişi kapalı (O-56) | İki platform e-postanın doğrulandığını Keycloak'a bildirmez. Açılırsa önceden ele geçirme mümkün olur | kimlik-realm | Bağlanmadan önce e-postayı doğrulayan bir Keycloak adımı yazılır. Canlı test bu saldırıyı iki platform için de reddeder |
| `BORC(mvp)`: Kurumsal sağlayıcının istisna yolu canlı denenmedi (O-56, G-160) | `apply` komutu kuralsız ve kayıtsız sağlayıcıda hata verir. Kuralsız sağlayıcı yalnız onaylı bir istisna kaydıyla geçer. Kayıt `PLT Enterprise IdP Exception` DocType'ındadır. Kurallar `platform_core/identity/enterprise_rules.py` dosyasındadır. Alan adının DNS kaydını sorgulayan kod yoktur. Kayıt yalnız kanıt alanını zorunlu kılar. Giriş anında e-postanın alan adını denetleyen Keycloak adımı da yoktur. Bu kural şimdilik yalnız `check_login` işlevindedir. İstisna dosyası imzasızdır. Bitiş tarihi geçince sağlayıcı bir sonraki `apply` çalışmasına kadar açık kalır. Onaylayan rol `System Manager` rolüdür. Ayrı bir güvenlik sorumlusu rolü yoktur. Kuruluş kaydı henüz yoktur. Bu yüzden `organization` alanı yalnız kuruluşun kimliğini tutar. Aynı kimlik `PLT Organization Membership` kaydında da kullanılır. `approve` işlevi insan oturumunu kendisi denetler. İstek dışı çağrı da reddedilir. Örnekler `bench execute` ve arka plan işidir | platform-core-kimlik ve kimlik-realm | DNS sorgusu yazılır. Giriş anındaki alan adı adımı Keycloak akışına eklenir. Güvenlik görüşündeki dört canlı test deneme ortamında geçer. Bu testler bugün `not_run` durumundadır |
| `BORC(mvp)`: Apple, Google ve LinkedIn sağlayıcılarında e-posta süzgeci canlı denenmedi (O-56) | Süzgeci sağlayıcının kendi kodu uygular. Canlı test yalnız Keycloak'ın genel OIDC sağlayıcısını denedi | DevOps sorumlusu | Her platform açılmadan önce deneme ortamında doğrulanmamış e-postalı giriş reddedilir |
| `BORC(mvp)`: X girişi OAuth 1.0a ister (O-56) | Keycloak 26.8.2'nin X sağlayıcısı OAuth 1.0a kullanır. X bu yolu kapatırsa giriş durur | kimlik-realm | Kayıt genel OIDC ya da OAuth 2.0 sağlayıcısına geçer ve canlı deneme geçer |
| `BORC(mvp)`: identity-sync gerçek TLS sunucusuyla süre denemesinden geçmedi | TLS kurulumu bağlantının kalan süresiyle bekler. Bu davranış gerçek sunucuyla sınanmadı. İşaret `docs/gap-backlog.md` dosyasının identity-sync bölümündedir | identity-sync işi | Yavaş el sıkışan bir test sunucusuyla istek son anda biter |

### Kapanan teknik borç

- **CI'da güvenlik kapısı yoktu (O-29, CC-P237).** GitHub CI artık `security` adlı denetimi koşar. Denetim `.github/workflows/ci.yml` dosyasındadır. Denetim `dev/bin/security-audit` komutunu çalıştırır. Güvenlik araçlarının testleri de aynı denetimde koşar. Taramalar her PR'da ve `main` dalına her gönderimde başlar. Zamanlanmış tarama yoktur. Tarama düşerse `build-and-test` denetimi de kırmızı olur. ProPR bu denetimi bekler. Bu yüzden ProPR kırmızı PR'ı birleştirmez. Kanıt `dev/tests/test_cc_p237.py` testidir. Kayıt 27 Aralık 2026 Pazar günü kapandı.
- **identity-sync testleri CI'da koşmuyordu (CC-P235).** GitHub CI artık `identity-sync` adlı denetimi koşar. Denetim `identity/identity_sync/tests` klasörünün bütün testlerini çalıştırır. Testler sahte Keycloak, Press ve kiracı sunucularını kullanır. Denetim dış ağı olmayan ayrı bir ağ alanında koşar. Dış bağlantı açan test başarısız olur. Bir test bozulursa `build-and-test` denetimi de kırmızı olur. `dev/tests/test_cc_p235.py` testi her Python test klasörünü denetler. Klasör CI'da koşmalıdır ya da testteki listede gerekçesi yazılmalıdır. Yeni bir klasör CI'a eklenmezse bu test başarısız olur. Kayıt 26 Aralık 2026 Cumartesi günü kapandı.
- **Kuruluş üyeliğinin iki kaynağı vardı (AJA-368, AJA-391, AJA-392, CC-P346).** [0038 numaralı karar](docs/decisions/0038-idpass-organization-membership-source.md) ile kuruluş üyeliğinin tek esas kaynağı idpass (altında çalışan Keycloak kuruluşu) oldu. Frappe'deki `PLT Organization Membership` kaydını yalnız `identity-sync` türetir ve yazar; yöneticilerin elle değişiklikleri reddedilir. idpass'te üyelik bitince Frappe üyelik kaydı ve kullanıcının kurumsal rolleri aynı işlemde kapanır. `atonota-login compare-memberships` komutu fark bulunca `proposal_digest` özetine bağlı, insan onayı gerektiren düzeltme önerisi üretir. Kanıt `apps/platform_core/platform_core/tests/test_cc_p346.py` ve `identity/atonota_login/tests/test_cc_p346.py` testleridir. Kayıt 26 Aralık 2026 Cumartesi günü kapandı.

- **Giriş sayfası ve panelin ayrı tasarım tokenları.** Bu işaret `apps/platform_core/platform_core/public/identity/login.css` dosyasındaydı. Giriş sayfası ve panel tek token dosyasını kullanır. Dosya `design/shared/tokens.json` dosyasıdır. Dosya panel deposundaki (`atonota/corecore-web`) dosyanın birebir kopyasıdır. `design/shared/build-css.mjs` betiği iki dosyanın token bölümünü bu kopyadan yazar. Giriş sayfası yazı tipini artık `public/panel/fonts/` klasöründen alır. `public/identity/fonts/` klasörü silindi. Kanıt `dev/tests/test_shared_design_tokens.py` testidir. Örnek test `test_every_token_section_is_generated_from_the_copy` testidir. İş AJA-4518 kaydıdır. Kayıt 30 Kasım 2026 Pazartesi günü yazıldı.

- **Çalışan fotoğrafı ve kart geçmişi (O-41).** Hesap silme, fotoğraf alanına bağlı dosya kaydını siler. Paylaşılan dosya içeriği son kayıt silinene kadar diskte kalır. Sistem, seçili alanları ve kullanıcı bağını kartın geçmişinden temizler. Sistem, aynı karttaki alan bağı olmayan eki de eski dosya adresinden bulur. Başka bir dosya alanı adresi kullanıyorsa sistem eki korur.
- **Çalışan kartının alt tabloları ve iş kayıtlarındaki ad kopyaları (O-41, O-80).** Hesap silme, eğitim ve önceki iş satırlarındaki kişisel alanları temizler. Çalışana bağlı bütün kurulu iş kayıtlarındaki çalışan adı kopyaları da temizlenir. İş kayıtlarının tarihleri, tutarları ve durumları korunur.

- `list_identities` uçları tamamlandı. Kiracı ve Press uçları aynı sayfalama sözleşmesini kullanır.
- **`list_identities` satırında e-posta ve takım yoktu (CC-P184).** Press satırı artık `email` ve `organization_ids` alanlarını taşır. Mutabakat `email_mismatch` ve `unexpected_team_membership` farklarını bulur. Sözleşme `docs/contracts.md` dosyasının 7. bölümündedir. Kanıt `apps/press_tr/tests/test_cc_p184.py` testidir.
- Kiracı HTTP testleri ikinci sayfayı ve yetkisiz istek reddini doğruladı.
- Press ucu ve sayfalama testleri `f4cb09f` birleşme kaydında yer alır.

- **Yeni kiracı için Keycloak istemcisi.** `a51ef9a` kaydı `create-tenant-client.py` komutunu ekledi.
  `test_confirmed_creation_posts_restricted_client_to_admin_api` testi, onay sonrası isteği doğrular.
- **Kimlik eşitleme servisinin container dosyası.** `6aaa981` kaydı `Dockerfile` dosyasını ekledi.
  İmaj `oidc_verify` kitaplığıyla açıldı. `/healthz` isteği HTTP 200 döndü.

- **Tema derleme adımının iki kopyası.** `6ce91697` commit'i derleme adımını `account-provider/build.sh` dosyasına taşıdı. `dev-script.spec.ts` dosyasındaki “the account provider is built in one place only” testi ikinci kopyayı arar. Test bir kopya bulursa başarısız olur. Kayıt 23 Kasım 2026 Pazartesi günü kapandı (O-47).
- **Geçiş anahtarı testlerinin yük altında zaman aşımı.** `08cb7ea3` commit'i bu testleri yük altında kararlı yaptı. Giriş yardımcısı artık sayfanın yüklenmesini bekler. Hiçbir süre sınırı gevşetilmedi. Değişen dosyalar `flow.spec.ts`, `focus-diff.ts` ve `helpers.ts` dosyalarıdır. Kayıt 23 Kasım 2026 Pazartesi günü kapandı (O-47).
- **Anahtar listesi hatasının sınıfı.** Bu işaret `apps/platform_core/platform_core/identity/jwks.py` dosyasındaydı. `oidc_verify` kitaplığı artık `JwksUnavailable` sınıfını dışa açar. `mcp_tokens.py` dosyası bu sınıfı kitaplıktan alır. `test_jwks_transport.py` testleri de sınıfı kitaplıktan alır. Koddaki işaret 23 Kasım 2026 Pazartesi günü kaldırıldı (O-48).
- **Çıkış belirtecinin alan denetimi.** Bu işaret `apps/platform_core/platform_core/identity/sign_out.py` dosyasındaydı. Kitaplıktaki `verify_logout_token` işlevi `exp`, `jti`, `events` ve `sid` alanlarını denetler. Kanıt `libs/oidc_verify/tests/test_security_findings.py` dosyasındadır. Örnekler `test_missing_jti_is_malformed` ve `test_events_must_be_object` testleridir. `platform_core` ikinci denetimi güvenlik payı olarak tutar. Koddaki işaret 23 Kasım 2026 Pazartesi günü kaldırıldı (O-48).
