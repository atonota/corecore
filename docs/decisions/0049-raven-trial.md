# Karar notu 0049: Raven deneme kurulumunda

Karar tarihi 29 Aralık 2026 Salı günüdür. Bu not CC-P439 işi içindir.
Proje sahibi Raven'ın eklenmesini 28 Aralık 2026 Pazartesi günü onayladı.

## İhtiyaç

Raven, ekip için kanal ve mesaj uygulamasıdır. CC-P398 yalnız Şef ile konuşmayı kapsar.
Ekip konuşması için ikinci bir sohbet sunucusu veya mesaj veritabanı kurulmaz.
Raven'ın yerleşik konuşma ve saklama özellikleri kullanılır.

## Seçenekler

| Seçenek | Sonuç |
| --- | --- |
| Kendi kanal ve mesaj kayıt türlerimizi yazmak | Reddedildi. Hazır işlev önceliği Raven'dır. |
| Raven kodunu `platform_core` içine kopyalamak | Reddedildi. AGPL lisanslı kod çekirdeğe girmez (O-12). |
| Raven'ı ayrı uygulama olarak sabit sürümle kurmak | Seçildi. |

## Sürüm ve kaynak

| Uygulama | Sürüm | Git kaydı | Kaynak | Lisans |
| --- | --- | --- | --- | --- |
| Raven | v3.3.0 | `a3ff80b9421f537352d93373dc04c3056ef73871` | https://github.com/frappe/raven | AGPL-3.0 |

- Raven v3.3.0, Frappe için `>=15.111.0,<=17.0.0-dev` ister. İmajdaki Frappe 16.68.0 sürümüdür.
- Sürümler `deploy/images/tenant-trial.Dockerfile`, `dev/Dockerfile.tenant` ve `deploy/parity/release.env` dosyalarında aynıdır.
- Python bağımlılıkları özetleriyle `deploy/images/tenant-trial-requirements.lock.txt` dosyasındadır.
- `blurhash-python` paketinin Python 3.14 için hazır derlemesi yoktur. Kaynak paketi sabitlenir. Deneme imajı bu yüzden C derleyicisi kurar.

## Çekirdekteki ince bağlantı

`platform_core/access/raven_access.py` Raven'ı mevcut üyelik kurallarına bağlar. Raven kodunu değiştirmez.

- Üye Website User hesabıdır (G-16). Panel oturumu Raven'ı da açar. Yeniden giriş istenmez.
- Etkin üyeliği ve "Raven User" rolü olan üye, Raven'ın kendi yöntemlerini çağırabilir.
- Üyelik bitince çerez oturumları kapanır. Jetonla gelen istek de Raven'a ulaşamaz. Yanıt 404 olur.
- Kayıt izin kancası Raven kayıtlarını üyeliği olmayan kullanıcıya kapatır.
- Başka şirketin kullanıcısı kanalın var olup olmadığını öğrenemez. Var olan ve olmayan kanal aynı yanıtı alır.
- Kurulumdan ve her güncellemeden sonra "Raven User" rolünün Desk erişimi kapanır.
- Raven'ın kendi yapay zekâ ayarları kapalı tutulur. Veri model geçidinin dışına çıkmaz.

## Sınır

- Raven kodu değiştirilmez ve kendi uygulamalarımıza kopyalanmaz.
- Canlı kiracı imajı Raven'ı taşımaz. Kodu yalnız geliştirme ve deneme imajları taşır.
- Raven'ı yalnız deneme ortamı (`deploy/parity`) siteye kurar.
- Müşteriye açmadan önce bir avukat AGPL-3.0 lisansına bakmalıdır.
- `platform_core` Raven'ı zorunlu istemez. Raven kurulu değilse site açılır.
- Raven'ın kendi zamanlanmış işleri vardır. Frappe zamanlayıcısı sunucuda açıktır (D-16).

## Bakım

Yeni Raven sürümü gelince Frappe sürüm aralığını denetleyin.
Sonra üç dosyadaki sürümü ve kilit dosyasını birlikte değiştirin.

## Geri dönüş

Raven satırlarını Dockerfile dosyalarından ve `parity.py` listesinden çıkarın.
Kurulu deneme sitesinde `bench --site <site> uninstall-app raven` komutunu çalıştırın.
Çekirdekteki bağlantı Raven yokken hiçbir şeyi değiştirmez.
