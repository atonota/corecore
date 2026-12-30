# Karar notu 0050: Frappe Wiki kiracı imajında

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
| Wiki'yi ayrı uygulama olarak sabit sürümle kurmak | Seçildi. |

## Sürüm ve kaynak

| Uygulama | Sürüm | Git kaydı | Kaynak | Lisans |
| --- | --- | --- | --- | --- |
| Frappe Wiki | v3.7.0 | `4ddc7dc06fcc4585eb293f5d3a5932abe43ab35c` | https://github.com/frappe/wiki | MIT |

- Wiki v3.7.0, Frappe için `>=15.0.0,<=17.0.0-dev` ister. İmajdaki Frappe 16.68.0 sürümüdür.
- Sürümler `deploy/images/tenant.Dockerfile`, `dev/Dockerfile.tenant` ve `deploy/parity/release.env` dosyalarında aynıdır.
- Etiket başka kayda taşınırsa imaj kurulumu durur.
- Python bağımlılıkları özetleriyle `deploy/images/tenant-requirements.lock.txt` dosyasındadır.
  Bunlar `markdown-it-py`, `mdit-py-plugins`, `mdurl` ve `nh3` paketleridir. `duckdb` Frappe ile gelir.
- JavaScript bağımlılıkları Wiki'nin kendi kilit dosyalarıyla kurulur. Kilit değişmişse kurulum durur.

## Uygulama sırası

Kiracı imajı `sites/apps.txt` dosyasına sırayla `tr_localization`, `platform_core` ve `wiki` ekler.
Wiki çekirdekten sonra gelir. Deneme ortamı da Wiki'yi bu sırayla kurar.
`deploy/tests/test_cc_p444.py` sürüm kaydını ve sırayı denetler.

## Sınır

- Wiki kodu değiştirilmez ve kendi uygulamalarımıza kopyalanmaz.
- `platform_core` Wiki'yi zorunlu istemez. Wiki kurulu değilse site açılır.
- Ürünün hazır yardım konuları Wiki'ye taşınmaz.

## Bakım

Yeni Wiki sürümü gelince Frappe sürüm aralığını ve Python bağımlılıklarını denetleyin.
Sonra üç dosyadaki sürümü ve kilit dosyasını birlikte değiştirin.

## Geri dönüş

Wiki satırlarını iki Dockerfile dosyasından, `release.env` dosyasından ve `parity.py` listesinden çıkarın.
Kurulu sitede `bench --site <site> uninstall-app wiki` komutunu çalıştırın.
