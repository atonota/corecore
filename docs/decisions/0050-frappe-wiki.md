# Karar notu 0050: Frappe Wiki yalnız deneme imajında

Karar tarihi 30 Aralık 2026 Çarşamba günüdür. Bu not CC-P444 işi içindir.

## İhtiyaç

Bugün yalnız ürünün kendi yardım konuları vardır. Ekibin yazdığı bilgi bankası yoktur.
Bilgi bankası için ayrı bir içerik deposu kurulmaz.
Frappe Wiki sayfası ve mevcut arama hizmeti kullanılır.

## Seçenekler

| Seçenek | Sonuç |
| --- | --- |
| Kendi sayfa ve sürüm kayıt türlerimizi yazmak | Reddedildi. Hazır işlev önceliği Frappe Wiki'dir. |
| Wiki kodunu `platform_core` içine kopyalamak | Reddedildi. Kaynak kopyası ve çekirdeğe zorunlu bağ olmaz. |
| Wiki'yi ayrı uygulama olarak sabit sürümle kurmak | Seçildi. Proje sahibinin kararıyla yalnız deneme ortamında kurulur. |

## Sürüm ve kaynak

| Uygulama | Sürüm | Git kaydı | Kaynak | Lisans |
| --- | --- | --- | --- | --- |
| Frappe Wiki | v3.7.0 | `4ddc7dc06fcc4585eb293f5d3a5932abe43ab35c` | https://github.com/frappe/wiki | MIT |

- Wiki v3.7.0, Frappe için `>=15.0.0,<=17.0.0-dev` ister. İmajdaki Frappe 16.68.0 sürümüdür.
- Sürümler `deploy/images/tenant-trial.Dockerfile`, `dev/Dockerfile.tenant` ve `deploy/parity/release.env` dosyalarında aynıdır.
- v3.7.0 kaynağında `Wiki Page` kayıt türü vardır: `wiki/wiki/doctype/wiki_page/wiki_page.json`, satır 119.
  `published`, `allow_guest`, `route`, `title` ve `content` alanları aynı dosyadadır.
- Etiket başka kayda taşınırsa imaj kurulumu durur.
- Python bağımlılıkları özetleriyle `deploy/images/tenant-trial-requirements.lock.txt` dosyasındadır.
  Bunlar `markdown-it-py`, `mdit-py-plugins`, `mdurl` ve `nh3` paketleridir. `duckdb` Frappe ile gelir.
- JavaScript bağımlılıkları Wiki'nin kendi kilit dosyalarıyla kurulur. Kilit değişmişse kurulum durur.

## Uygulama sırası

Kiracı imajı `sites/apps.txt` dosyasına sırayla `tr_localization` ve `platform_core` ekler.
Deneme imajı bunlardan sonra `wiki`, `telephony`, `helpdesk` ve `raven` ekler.
Wiki çekirdekten sonra gelir. Geliştirme imajı da aynı sırayı kullanır.
`deploy/tests/test_cc_p444.py` sürüm kaydını ve sırayı denetler.

## Sınır

- Wiki yalnız deneme ortamında kurulur. `deploy/bin/build-release` canlı imajı yalnız
  `deploy/images/tenant.Dockerfile` dosyasından derler. Bu imajda Wiki ve Wiki paketleri yoktur.
- Wiki canlıya alınmadan önce iki denetim gerekir. Bu denetimler henüz yoktur:
  sayfa görünürlüğü (ekip, şirket, herkese açık) ve zararlı HTML (XSS) temizliği.
- Wiki kodu değiştirilmez ve kendi uygulamalarımıza kopyalanmaz.
- `platform_core` Wiki'yi zorunlu istemez. Wiki kurulu değilse site açılır.
- Ürünün hazır yardım konuları Wiki'ye taşınmaz.

## Bakım

Yeni Wiki sürümü gelince Frappe sürüm aralığını ve Python bağımlılıklarını denetleyin.
Sonra üç dosyadaki sürümü ve kilit dosyasını birlikte değiştirin.

## Geri dönüş

Wiki satırlarını `tenant-trial.Dockerfile` ve `dev/Dockerfile.tenant` dosyalarından, `release.env` dosyasından ve `parity.py` listesinden çıkarın.
Kurulu sitede `bench --site <site> uninstall-app wiki` komutunu çalıştırın.
