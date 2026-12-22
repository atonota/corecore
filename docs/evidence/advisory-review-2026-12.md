# Güvenlik danışmanlığı taraması: Aralık 2026

Bu belge G-142 gereksiniminin ilk taramasıdır. Kaynak iş AJA-6892 kaydıdır.
Tarama 3 Aralık 2026 Perşembe günü yapıldı.
Danışmanlık, bir yazılımdaki güvenlik açığını duyuran nottur.

Süreç `dev/security/advisories/README.md` dosyasındadır.
Karar kayıtları `dev/security/advisories/records/` klasöründedir.

## Kısa sonuç

- 10 bileşenin hepsi tarandı.
- 139 yüksek ya da kritik danışmanlık bulundu.
- Her danışmanlık için bir karar kaydı yazıldı.
- `apply_now` kararı çıkmadı. Acil yama yönergesi başlamadı.
- 5 kayıtta karar `schedule` oldu. Bu açıklar sabit sürümü etkiler.
- Öteki 134 kayıtta karar `not_applicable` oldu.

Hiçbir bileşen bugün canlıda çalışmıyor.
Yayın imajı henüz bir kayıt deposunda yok.
Bu yüzden etkilenen sürümler sonraki yükseltmeye planlandı.

## Bileşen tablosu

| Bileşen | Sabit sürüm | Okunan kaynak | Yüksek ve kritik sayısı | Yazılan kayıt dosyaları |
| --- | --- | --- | --- | --- |
| frappe | 16.56.0 | `frappe/frappe` depo danışmanlıkları ve küresel GitHub danışmanlıkları | 37 (6 kritik) | 37 dosya. `schedule`: `GHSA-vwqr-4mjv-ffrm.json`. Öteki 36 dosya `not_applicable`. |
| erpnext | 16.55.0 | `frappe/erpnext` depo danışmanlıkları | 58 (8 kritik) | 58 dosya, hepsi `not_applicable`. |
| hrms | 16.54.1 | `frappe/hrms` depo danışmanlıkları | 2 | `GHSA-jfmr-9jv9-mrw4.json`, `GHSA-wfc6-cw72-cvhx.json`. İkisi de `not_applicable`. |
| press | v0.154.1, commit `7a4384d5eec9` | `frappe/press` depo danışmanlıkları | 4 | `schedule`: `GHSA-6hf4-95fw-5r7v.json`, `GHSA-w6p8-ff4p-2wrf.json`, `GHSA-v27x-f92f-g64g.json`. `not_applicable`: `GHSA-q4wg-jrr8-vpwf.json`. |
| agent | commit `1956afb39613` | `frappe/agent` depo danışmanlıkları | 0 | Kayıt yok. |
| crm | Kurulu değil, sürüm sabitlenmedi | `frappe/crm` depo danışmanlıkları | 5 | 5 dosya, hepsi `not_applicable`. |
| helpdesk | Kurulu değil, sürüm sabitlenmedi | `frappe/helpdesk` depo danışmanlıkları | 0 | Kayıt yok. |
| keycloak | 26.8.2 | `keycloak/keycloak` depo danışmanlıkları | 30 (1 kritik) | 30 dosya, hepsi `not_applicable`. |
| hocuspocus | Kurulu değil, sürüm sabitlenmedi | `ueberdosis/hocuspocus` depo danışmanlıkları | 2 | `GHSA-xwhh-v746-pj9m.json`, `GHSA-8v8m-xjrm-95h6.json`. İkisi de `not_applicable`. |
| frontend-dependencies | `atonota/corecore-web` commit `9ebc7ae` lock dosyası | `npm audit --package-lock-only` | 1 kritik | `schedule`: `GHSA-ghv9-86vm-4v8m.json`. |

## Sürümlerin kaynağı

Her sürüm depodaki bir dosyadan alındı.

- Frappe ve ERPNext sürümü `deploy/parity/release.env` dosyasındadır. Taban imaj `deploy/images/tenant.Dockerfile` dosyasında sabittir: `frappe/erpnext:v16.55.0` ve özet kodu.
- HRMS sürümü `deploy/images/tenant.Dockerfile` dosyasındadır. Dosya `v16.54.1` etiketini ve commit kodunu denetler.
- Press sürümü `deploy/images/press.Dockerfile` dosyasındadır. Press ortamda kapalıdır: `deploy/environments/alpha.env` içinde `ATONOTA_PRESS_ENABLED=0`.
- Agent sürümü `deploy/images/agent-patches/README.md` dosyasındadır.
- Keycloak sürümü `identity/keycloak/Dockerfile` dosyasındadır.
- CRM, Helpdesk ve Hocuspocus hiçbir imaj ya da paket dosyasında yoktur.

## Kullanılan komutlar

Depo danışmanlıklarını şu komut okudu:

```sh
gh api --paginate "repos/<sahip>/<depo>/security-advisories?per_page=100&state=published"
```

Küresel GitHub danışmanlıklarını şu komut okudu:

```sh
gh api "/advisories?affects=frappe&ecosystem=pip&per_page=100"
```

Press danışmanlıkları sürüm yerine commit verir.
Sabit commit'in düzeltmeyi içerip içermediğini şu komut gösterdi:

```sh
gh api repos/frappe/press/compare/<düzeltme commit'i>...7a4384d5eec9f0f0dce4124e9dd48b106e51222f
```

Sonuç `ahead` ise sabit commit düzeltmeyi içerir.
Sonuç `diverged` ise sabit commit düzeltmeyi içermez.

Bilinen saldırı bilgisi CISA KEV kataloğundan okundu.
Katalog sürümü 2026.11.30 idi.
Katalogda bu bileşenler için kayıt yok. Bu yüzden `known_exploited` her kayıtta `false` oldu.

## Planlanan yükseltmeler

1. Frappe 16.56.0 sürümü `GHSA-vwqr-4mjv-ffrm` açığından etkilenir. Düzeltme 16.60.1 sürümündedir. Taban imaj sonraki yükseltmede bu sürüme çıkar.
2. Press commit'i 7 Ekim 2026 tarihlidir. Üç düzeltme 21 Ekim 2026 tarihlidir. Press açılmadan önce `PRESS_COMMIT` yükseltilir.
3. `cross-spawn` 7.0.6 yalnız Windows'ta açık verir. Paket yalnız eslint ile gelen geliştirme bağımlılığıdır. Lock dosyası sonraki bağımlılık güncellemesinde 7.1.0 sürümüne çıkar.

## Okunmayan kaynaklar

- NVD kayıtları ayrıca okunmadı. Bulunan CVE numaraları GitHub danışmanlıklarında yazılıdır.
- Satıcıların sürüm notları ayrıca okunmadı.
- Keycloak 26.8 serisi için ayrı aralık yazılı değildir. Kayıtlar yayımlanan aralıklara göre değerlendirildi.

## Notlar

- `GHSA-f8m4-v488-rmrm` danışmanlığında `< 26.37.1` aralığı yazım hatasıdır. Düzeltme sürümü 26.7.1'dir. Kayıt aralığı `< 26.7.1` diye okudu.
- `atonota/corecore` deposundaki üç npm lock dosyası da denetlendi. Bunlarda yüksek ya da kritik bulgu yok. Dosyalar `e2e`, `identity/keycloak/keycloakify` ve `identity/keycloak/themes/identity/test` klasörlerindedir.
