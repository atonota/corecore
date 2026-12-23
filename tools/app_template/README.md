# Arka uç uygulama şablonu

Bu klasör Frappe 16 tabanlı yeni arka uç uygulamaları için ortak şablonu tutar.
Şablon G-102 gereksiniminin UY1 hikâyesi için hazırlandı.
Şablon sektöre özel ad, alan veya iş kuralı taşımaz.
Üretilen uygulama platform çekirdeğine dokunmadan kurulmak üzere yapılandırılır.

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

`--app-title-tr` verilmezse üretici çeviri dosyalarına sabit ve nötr bir örnek etiket (`Application Workspace` -> `Uygulama Çalışma Alanı`) yazar.

Kod lisansı varsayılan olarak `MIT` seçilir ve şablon yalnız `MIT` metnini taşır. Başka bir lisans kullanılacaksa `--app-license <SPDX>` ile birlikte `--license-file <dosya>` seçeneğiyle tam lisans metni verilmelidir.

## Üretilen dosyalar

- `pyproject.toml`: Frappe 16 sürüm aralığını, Python sürüm sınırını, lisansı ve Ruff ayarlarını bildirir. Ruff, Python kod biçimini ve kurallarını denetleyen araçtır. Üretilen uygulamada biçim ve kural denetimi `ruff format --check .` ve `ruff check .` komutlarıyla yapılır.
- `CHANGELOG.md`: uygulamanın sürüm notları dosyasıdır.
- `license.txt` ve `LICENSE-CONTENT`: seçilen kod lisansı (varsayılan MIT) ve CC BY 4.0 belge lisansı dosyalarıdır.
- `docs/glossary.yaml`: ad denetimi için uygulamanın terim sözlüğüdür.
- `<app_name>/hooks.py`: bağımlı uygulama listesini, lisansı ve kurulum kancalarını tutar. Kanca, Frappe'nin kurulum ya da yükseltme sırasında çağırdığı işlev bağlantısıdır.
- `<app_name>/install.py`: yeniden çalışmaya dayanıklı kurulum adımını ve çevrilen örnek etiketi sağlar.
- `<app_name>/translations/tr.csv` ve `<app_name>/locale/tr.po`: Türkçe çeviri dosyalarıdır.
- `<app_name>/tests/test_scaffold.py`: site dışı `AppScaffoldTest` sınıfını ve Frappe test sitesinde koşan `AppSiteInstallTest` sınıfını tutar.

## Doğrulama kapsamı ve bilinen sınırlar

- `UY1.1` deneme sitesine kurulum ölçütü: `not_run`. Bu PR deneme sitesi açmaz; canlı site kurulumu `OU1` hikâyesinde denenir.
- `UY1.2` ikinci kurulumun kayıt çoğaltmaması site ölçütü: `not_run`. Yeniden çalışmaya dayanıklılık bu PR'da site dışı birim testiyle doğrulanır; canlı site kurulumu `OU1` hikâyesinde denenir.
- Üretici tek geliştiricinin elle koştuğu bir araçtır. Aynı hedefe eşzamanlı üretim desteklenmez.
