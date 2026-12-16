# Arka uç uygulama şablonu

Bu klasör Frappe 16 tabanlı yeni arka uç uygulamaları için ortak şablonu tutar.
Şablon G-102 gereksiniminin UY1 hikâyesi için hazırlandı.
Şablon sektöre özel ad, alan veya iş kuralı taşımaz.
Üretilen uygulama platform çekirdeğine dokunmadan kurulur.

## Neden `tools/app_template/` seçildi

- `apps/` klasörü yalnız depoda kurulu gerçek uygulamaları tutar. Şablonun kendisi kurulu bir uygulama değildir.
- `dev/` klasörü geliştirme ortamı betiklerine aittir.
- `tools/` klasörü uygulama çerçevesi araçlarını barındırır. Şablon standart Python kitaplığı dışına yeni paket eklemez.

## Kullanım

Yeni bir uygulama üretmek için depo kökünden şu komutu çalıştırın:

```sh
python3 -m tools.app_template \
  --target-dir apps \
  --app-name sample_catalog \
  --app-title "Sample Catalog" \
  --app-prefix SMC \
  --app-title-tr "Örnek Katalog"
```

Kod lisansı varsayılan olarak `MIT` seçilir. Başka lisanslı bir uygulamaya bağlanan uygulama için `--app-license` seçeneğine `MIT`, `GPL-3.0`, `AGPL-3.0` veya `Apache-2.0` verilebilir.

## Üretilen dosyalar

- `pyproject.toml`: Frappe 16 sürüm aralığını, Python sürüm sınırını, lisansı ve Ruff ayarlarını bildirir. Ruff, Python kod biçimini ve kurallarını denetleyen araçtır. Üretilen uygulamada biçim ve kural denetimi `ruff format --check .` ve `ruff check .` komutlarıyla yapılır.
- `CHANGELOG.md`: uygulamanın sürüm notları dosyasıdır.
- `license.txt` ve `LICENSE-CONTENT`: seçilen kod lisansı (varsayılan MIT) ve CC BY 4.0 belge lisansı dosyalarıdır.
- `docs/glossary.yaml`: ad denetimi için uygulamanın terim sözlüğüdür.
- `<app_name>/hooks.py`: bağımlı uygulama listesini, lisansı ve kurulum kancalarını tutar. Kanca, Frappe'nin kurulum ya da yükseltme sırasında çağırdığı işlev bağlantısıdır.
- `<app_name>/install.py`: yeniden çalışmaya dayanıklı kurulum adımını ve çevrilen uygulama etiketini sağlar.
- `<app_name>/translations/tr.csv` ve `<app_name>/locale/tr.po`: Türkçe çeviri dosyalarıdır.
- `<app_name>/tests/test_scaffold.py`: site dışı bildirim testini ve Frappe test sitesinde koşan kurulum testini tutar.
