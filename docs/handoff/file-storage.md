# CC-197 kurum depolama alanı

Her kurumun kendi sitesi vardır.
Kurum, yüklenen dosyalar için ayrı bir depolama alanı seçebilir.
Bu seçim sitenin kendi `site_config.json` dosyasında durur.
Ortak `common_site_config.json` dosyası bu ayar için okunmaz.
Böylece tek bir ortak değer bütün kurumları aynı alana taşıyamaz.

## Ayar

DevOps sorumlusu ayarı kurumun sitesine yazar.

```json
"file_storage": {"backend": "<kayıtlı ad>", "...": "o deponun ayarları"}
```

Depo türünü bir uygulama sağlar.
Uygulama türü kendi `hooks.py` dosyasına yazar.

```python
file_storage_backends = {"<kayıtlı ad>": "my_app.storage.MyStorage"}
```

Sınıf, `platform_core.file_storage.FileStorage` sınıfından türer.
Gerçek bağlantıyı bu sınıf kurar.

## Davranış

1. Ayar yoksa Frappe dosyayı sitenin kendi klasörüne yazar.
2. Ayar varsa dosya yalnız seçili alana gider.
3. Dosyanın anahtarı her zaman site adıyla başlar. Örneğin `kurum-a.example.com/private/rapor.pdf` olur.
4. Seçili alana bağlantı yoksa yükleme reddedilir. Yanıt kodu 503 olur.
5. Bu durumda dosya sitenin klasörüne ya da başka bir alana yazılmaz.

## Sınırlar

Corecore içinde hazır bir nesne deposu türü yoktur.
Depo türü ayrı bir uygulamadan gelir.
Seçili alandaki özel dosyanın okunma yolu da o uygulamanın işidir.

## Deneme

Test dosyası `apps/platform_core/platform_core/tests/test_cc_197.py` yolundadır.
Test gerçek depoya bağlanmaz. Yerel bir örnek depo kullanır.

```sh
dev/bin/test platform_core --module platform_core.tests.test_cc_197
```
