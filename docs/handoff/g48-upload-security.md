# G-48 devir notu: dosya yükleme güvenliği

Bu not G-48 gereksiniminin P1 kısmını anlatır. S3 pilotu P2 işidir. Bu dal S3 işini yapmaz.

## Ne yapıldı

Kiracı sitesi yükleme güvenliği ayarlarıyla açılır. Ayarları `platform_core/config/turkey_setup.py` yazar. Bu kod G-41 Türkiye ayarlarını da yazar. Aynı iki kanca kodu çağırır: `setup_wizard_complete` ve `after_migrate`. Bu yüzden `hooks.py` değişmedi.

System Settings içinde şu değerler yazılır:

- `max_file_size` değeri 25 olur. Birim MB'dir.
- `strip_exif_metadata_from_uploaded_images` değeri 1 olur.
- `allow_guests_to_upload_files` değeri 0 olur.
- `only_allow_system_managers_to_upload_public_files` değeri 1 olur.
- `allowed_file_extensions` alanına izinli uzantılar yazılır.

Kod yalnız farklı olan değeri yazar. İkinci koşu hiçbir şeyi değiştirmez.

## Uzantı listesi

Orkestratör listeyi 25 Kasım 2026 Çarşamba günü seçti. Karar sonradan değişebilir.

İzinli uzantılar şunlardır: pdf, jpg, jpeg, png, webp, gif, heic, csv, txt, xlsx, xls, ods, docx, doc, odt, pptx, xml, zip.

- `xml` izinlidir. E-fatura ve e-arşiv dosyaları XML'dir.
- `svg`, `html`, `htm` ve `js` izinli değildir. Bu dosyalar tarayıcıda kod çalıştırabilir.
- Çalıştırılabilir dosyalar da izinli değildir.

Liste `turkey_setup.py` içindeki `ALLOWED_FILE_EXTENSIONS` değeridir. Karar değişirse listeyi yalnız orada değiştirin. Sonra `ALLOWED_EXTENSIONS` test değerini de değiştirin.

Kod uzantıları büyük harfe çevirir. Her uzantıyı ayrı satıra yazar. Frappe uzantıyı bu biçimde karşılaştırır. Liste boş olursa kod sitedeki değere dokunmaz.

## İçerik denetimi

Frappe yalnız dosyanın uzantısına bakar. Örneğin adı `fatura.pdf` olan bir program bu denetimden geçer. Bu yüzden 22 Aralık 2026 Salı günü içerik denetimi eklendi (AJA-38).

Denetimi `platform_core/upload_guard.py` dosyası yapar. Dosya `File` türünü genişletir. Kayıt `hooks.py` içindeki `extend_doctype_class` listesindedir.

Denetim dosya diske yazılmadan önce çalışır. Frappe uzantıyı denetler. Hemen sonra içerik denetimi gelir. Bir kural tutmazsa yükleme `FileTypeNotAllowed` hatasıyla reddedilir.

İki kural vardır:

1. Program her adla reddedilir. Windows, Linux ve macOS programları bu kapsamdadır. İlk satırı `#!` olan betik de reddedilir.
2. Bilinen bir türün dosyası o türün imzasını taşımalıdır. İmza, dosyanın ilk baytlarındaki sabit işarettir. Örneğin `.pdf` dosyası PDF imzasını taşımalıdır.

Bazı türler birden çok imzayı kabul eder:

- Resim adlı dosya her resim imzasıyla kabul edilir. Telefonlar resmi çoğu zaman başka bir resim uzantısıyla kaydeder.
- Şifreli Office dosyası eski Office biçimindedir. Bu yüzden `.xlsx`, `.docx` ve `.pptx` eski biçimle de kabul edilir.
- `.doc` dosyası RTF biçimiyle de kabul edilir. `.xls` dosyası XML biçimiyle de kabul edilir.
- PDF imzasından önce HTML işareti varsa dosya reddedilir.

İmzası denetlenen türler iki gruptur:

- Birinci grup PDF ve resim türleridir: pdf, png, jpg, jpeg, gif, webp ve heic.
- İkinci grup arşiv ve Office türleridir: zip, xlsx, docx, pptx, ods, odt, xls ve doc.

`csv`, `txt` ve `xml` dosyalarının imzası yoktur. Bu dosyalarda yalnız 1. kural uygulanır.

Denetim Frappe'nin uzantı denetimiyle aynı durumlarda çalışır. Denetim yalnız bir web isteği sürerken çalışır. Arka plan işinde yazılan dosya denetlenmez. Klasör ve uzak adres de denetlenmez.

Hata mesajı yalnız uzantıyı gösterir. Kullanıcının verdiği dosya adını göstermez.

## Testler

Birim testleri `dev/tests/test_turkey_setup_defaults.py` dosyasındadır. Testler sahte Frappe ile koşar. Her ayar için ayrı bir test vardır.

İçerik denetiminin birim testleri `dev/tests/test_upload_guard.py` dosyasındadır. Bu testler de sahte Frappe ile koşar.

Gerçek site testi `platform_core/tests/test_upload_security.py` dosyasındadır. Test sekiz şeyi dener:

- Beş ayarın sitede doğru değeri alması denenir.
- Misafirin dosya yükleme isteği HTTP 403 yanıtıyla reddedilir.
- Listede olmayan `.exe` uzantısı `FileTypeNotAllowed` ile reddedilir.
- Karar verilen listede `.svg` ve `.html` reddedilir. `.csv` kabul edilir.
- 25 MB'tan 1 bayt büyük dosya reddedilir. Tam 25 MB'lık dosya kabul edilir.
- Yetkisiz kullanıcının herkese açık yüklemesi HTTP 403 yanıtıyla reddedilir. Aynı kullanıcının özel yüklemesi kabul edilir. Sistem yöneticisinin herkese açık yüklemesi kabul edilir.
- Adı `.pdf` ya da `.txt` olan program HTTP 417 yanıtıyla reddedilir. Gerçek PDF kabul edilir.
- Adı `.png` olan HTML sayfası reddedilir. Gerçek PNG kabul edilir.

Gerçek site testi ilk kez 3 Aralık 2026 Perşembe günü koştu. O gün test dört şeyi deniyordu. 4 testin 4'ü geçti.

Test 22 Aralık 2026 Salı günü sekiz şeyle yeniden koştu. 8 testin 8'i geçti. Komut `dev/bin/test platform_core --module platform_core.tests.test_upload_security` idi. Test `dev/bin/test` ile ayrı test sitesinde koşar.

## Canlı adım

Bu adımı DevOps sorumlusu yapar. Bu dal canlı sunucuya dokunmadı.

1. Değişiklik bir kiracı sitesine dağıtılır.
2. DevOps sorumlusu sitede `bench --site <site> migrate` komutunu koşar.
3. DevOps sorumlusu System Settings değerlerini okur.

Kabul ölçütü şudur:

- Beş ayar yukarıdaki değerleri alır.
- Misafir `/api/method/upload_file` isteği reddedilir.
- `.svg` ve `.html` uzantılı dosya reddedilir.

## Panel yüklemesi ve virüs taraması

Panel hesabı Frappe'de Website User türündedir. Bu hesap önce dosya yükleyemiyordu. Taranmamış dosya risk taşıyordu. 27 Aralık 2026 Pazar günü taramalı bir uç eklendi (CC-P354).

Uç `platform_core.api.panel_upload.upload_scanned_file` adını taşır. Kuralları `platform_core/access/upload_scan.py` dosyası uygular. Uç şu sırayla çalışır:

1. Uç erişim, boyut ve içerik denetimlerini yapar. Bu denetimler öteki yüklemelerle aynıdır.
2. Uç dosyayı karantina klasörüne yazar. Klasör `private/upload_quarantine` yolundadır.
3. Tarayıcı dosyayı okur.
4. Tarayıcı temiz derse uç `File` kaydını yazar.
5. Uç her durumda karantinadaki kopyayı siler.

Karantinadaki dosyayı kimse indiremez. Klasör indirme yollarının dışındadır. Tarama sürerken dosyanın `File` kaydı da yoktur.

Tarayıcı zararlı derse uç dosyayı siler. Sonra bir `PLT Upload Incident` kaydı açar. Kayıtta yükleyen, dosya adı, boyut, SHA-256 özeti ve tehdit adı bulunur. Kaydı yalnız sistem yazar. Kayıt değiştirilemez ve silinemez. System Manager kaydı okuyabilir. Kullanıcı 422 yanıtı alır.

Tarayıcı yanıt vermezse uç dosyayı siler ve yüklemeyi reddeder. Kullanıcı 503 yanıtı alır. Bu kural şu durumlarda geçerlidir:

- Sitede tarayıcı adresi yoktur.
- Tarayıcıya bağlanılamaz.
- Tarayıcı süre dolmadan yanıt vermez.
- Tarayıcı bilinmeyen bir yanıt verir.

Tarayıcı ClamAV hizmetidir. Uç bu hizmete TCP üzerinden `INSTREAM` komutuyla bağlanır. Site ayarları şunlardır:

- `upload_scanner_host` ayarı tarayıcının adresini tutar. Ayar boşsa her yükleme reddedilir.
- `upload_scanner_port` ayarı tarayıcının portunu tutar. Varsayılan değer 3310'dur.
- `upload_scanner_timeout` ayarı bekleme süresini saniye olarak tutar. Varsayılan değer 10'dur. En büyük değer 60'tır.

Bu iş sunucuya tarayıcı kurmadı. Tarayıcıyı DevOps sorumlusu kurar. Sonra site ayarlarını yazar.

Gerçek site testi `platform_core/tests/test_cc_p354.py` dosyasındadır. Test sahte bir ClamAV hizmeti açar. Bu hizmet gerçek `INSTREAM` dilini konuşur. 27 Aralık 2026 Pazar günü 6 testin 6'sı geçti. Komut `dev/bin/test platform_core --module platform_core.tests.test_cc_p354` idi.

## Bilinen sınırlar

- İçerik denetimi ZIP arşivinin içine bakmaz. Arşivdeki program reddedilmez.
- `upload_file` ucunda virüs taraması yoktur. Bu uçtaki denetim yalnız dosyanın ilk baytlarına bakar. Panel ucu dosyayı tarar. Ayrıntı “Panel yüklemesi ve virüs taraması” bölümündedir.
- HTML dışa aktarımı olan `.xls` dosyası reddedilir. Bazı bankalar bu biçimi verir. Kullanıcı dosyayı gerçek Excel biçiminde kaydetmelidir.
- HTML biçimindeki `.doc` dosyası da reddedilir.
- İlk satırı `#!` olan `.txt` ya da `.csv` dosyası reddedilir. Bu satır betik işaretidir.
- E-posta ekleri ve arka plan işleri denetlenmez. Frappe'nin uzantı denetimi de bu yollarda çalışmaz.
- Depolama kotası `Site Plan.max_storage_usage` ile izlenir. Bu dal kotaya dokunmadı.
- `after_migrate` test sitesinde de misafir yüklemesini kapatır. Misafir yüklemesini bekleyen bir test kendi ayarını açmalıdır.
