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

# CC-P240 arşiv sınırı ve virüs taraması

Zip dosyası küçük görünür ama açılınca çok büyüyebilir.
Xlsx, docx ve pptx dosyaları da zip biçimindedir.
Sunucu bu dosyaları kaydetmeden önce denetler.

## Arşiv sınırı

Sunucu arşivi diske açmaz.
Yalnız arşivin içindekiler listesini okur.
Üç sınırdan biri aşılırsa yükleme reddedilir:

1. Açılmış toplam boyut sınırı aşarsa yükleme reddedilir.
2. Dosya sayısı sınırı aşarsa yükleme reddedilir.
3. Açılmış boyut, arşiv boyutunun sınır katını aşarsa yükleme reddedilir.

Okunamayan arşiv de reddedilir.

DevOps sorumlusu sınırları sitenin ayarına yazar.
Ayar `site_config.json` ya da ortak ayar dosyasında durabilir.

```json
"upload_archive_limits": {"max_uncompressed_bytes": 209715200, "max_entries": 10000, "max_ratio": 100}
```

Ayar yoksa bu üç değer kullanılır.
Geçersiz bir değer de aynı varsayılan değere döner.

## Virüs taraması

Tarayıcı türünü bir uygulama sağlar.
Uygulama türü kendi `hooks.py` dosyasına yazar.

```python
upload_malware_scanners = {"<kayıtlı ad>": "my_app.scanner.MyScanner"}
```

Sınıf, `platform_core.upload_screening.MalwareScanner` sınıfından türer.
Gerçek tarayıcıya bağlantıyı bu sınıf kurar.

DevOps sorumlusu tarayıcıyı sitenin ayarında seçer.

```json
"upload_malware_scanner": "<kayıtlı ad>"
```

Tarayıcının ayarı varsa ayar şöyle yazılır:

```json
"upload_malware_scanner": {"backend": "<kayıtlı ad>", "...": "o tarayıcının ayarları"}
```

## Tarama davranışı

1. Tarayıcı seçilmemişse dosya taranmaz. Önceki davranış sürer.
2. Tarayıcı dosyayı temiz bulursa dosya kaydedilir.
3. Tarayıcı dosyayı zararlı bulursa dosya kaydedilmez.
4. Seçilen tarayıcı kayıtlı değilse dosya kaydedilmez.
5. Tarayıcı yanıt vermezse dosya kaydedilmez.

Corecore içinde hazır bir tarayıcı yoktur.
Sunucuya tarayıcı kurmak DevOps sorumlusunun işidir.

## Deneme

Test dosyası `apps/platform_core/platform_core/tests/test_cc_p240.py` yolundadır.
Test gerçek tarayıcıya bağlanmaz. Sahte bir tarayıcı kullanır.

```sh
(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p240)
```
