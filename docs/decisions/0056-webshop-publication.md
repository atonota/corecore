# Karar notu 0056: Webshop ürün yayını

Karar tarihi 2 Ocak 2027 Cumartesi günüdür. Bu not CC-P662 işi içindir.

## Sürüm ve kaynak

| Uygulama | Dal | Git kaydı | Uyum aralığı | Lisans |
| --- | --- | --- | --- | --- |
| Webshop | `version-16` | `ab836837e5dd2ed41ddf09d9eb9d2155648f0798` | Frappe ve ERPNext `>=16.0.0,<17.0.0`, Payments `<17.0.0` | GPL-3.0 |

- Webshop kendi sürümünü her dalda `0.0.1` yazar. Bu yüzden uyum `pyproject.toml` aralığından okunur.
- `develop` dalı v17 geliştirme dalıdır. v16 kurulumuna alınmaz.
- Webshop kodu kopyalanmaz ve değiştirilmez. Bağlantı yalnız `hooks.py` kancalarıyla kurulur.

## Kanıtlanan fark

- Webshop, Website Item yazma iznini Stock User rolüne de verir. Bu rol ürünü yayınlayabilir.
- Webshop `has_website_permission` kancası, giriş gerekmediğinde her ürünü açar.

## Karar

- Ürünü yalnız Website Manager ve System Manager yayınlar. Gizleme her yazara açık kalır.
  Webshop, pasif Item ürününü aynı kullanıcıyla gizler. Gizlemeyi kapatmak stok işini bozar.
- Yayında olmayan ürün, web izninde yalnız yayıncıya açılır.
- Uygulama `platform_core/access/webshop_publication.py` dosyasındadır.
