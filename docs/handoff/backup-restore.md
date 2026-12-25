# G-37 sunucu devri

Bu notun teknik sahibi DevOps sorumlusudur.
Bu not yerel kod ile sunucuda yapılacak işi ayırır.
Bu görev canlı sunucuya ve canlı veriye dokunmaz.
Bu görev cron, zamanlayıcı veya launchd kurmaz.

## Yerel teslim

[İndirme sözleşmesi](../contracts/backup-export.md) yerel aracın sınırlarını açıklar.
Araç müşterinin Press kimliğiyle üç yedek parçasını indirir.
Şifre çözme kontrolü geçmeyen parçaları teslim etmez.
Anahtar içerebilen site ayarı dosyası indirmeye eklenmez.
Panel bağlantısı bu yerel teslimin dışında kalır.

Press kaynağı `7a4384d5eec9f0f0dce4124e9dd48b106e51222f` commit'inde incelendi.
İndirme işlevi `press.api.site.get_backup_link` adını taşır.
`press.api.site.get_backup_links` başka siteden yedek alır.
Bu iki işlev aynı amaçla kullanılmaz.

Yerel Frappe kaynağında `frappe/utils/backups.py:228` şifreleme işini başlatır.
Şifreleme hatası, aynı dosyanın 251. satırında bildirilir.
Bu durumda dosya şifresiz kalabilir.
Bu yüzden dosya adı şifreleme kanıtı sayılmaz.

## Ön koşullar

1. DevOps sorumlusu deneme ortamını ve uydurma veriyi hazırlar.
2. DevOps sorumlusu Press sürümünü ve izin davranışını kaydeder.
3. DevOps sorumlusu G-49 şifreleme ayarını doğrular.
4. DevOps sorumlusu G-5 dış kopyasının tamamlandığını doğrular.
5. DevOps sorumlusu anahtarların ayrı güvenli yerde bulunduğunu doğrular.
6. DevOps sorumlusu deneme ortamına GnuPG erişimini sağlar.

DevOps sorumlusu her sitenin ayrı `backup_encryption_key` kullandığını doğrular.
Ortak `common_site_config.json` dosyasında bu anahtar bulunmamalıdır.
DevOps sorumlusu anahtarı yalnız doğrulanmış site sahibine verir.
DevOps sorumlusu güvenli aktarım kanalını sunucu kurulumunda belirler.
Kanal seçilip denenmeden müşteriye indirme açılmaz.
Anahtar e-posta, görev yorumu veya indirme bağlantısıyla birlikte gönderilmez.

G-49, yedek şifrelemesini ve anahtar yönetimini kapsar.

### G-49 canlı denemesi

Canlı deneme betiği `deploy/live/backup_encryption.py` dosyasıdır.
DevOps sorumlusu betiği alpha ortamında şu komutla koşar:

```sh
python3 deploy/live/backup_encryption.py --project atonota-alpha
```

Betik her sitenin yedeğini alır ve dosyaları okur. Sonra yedeği siler.
Betik hiçbir ayarı açmaz ve anahtar yazmaz.
Betik anahtarı çıktıya yazmaz. Betik `PASS` ya da `FAIL` ile biter.

Betik şu koşulları arar:

1. `System Settings` içindeki `encrypt_backup` ayarı açık olmalıdır.
2. Yedeğin üç parçası da şifreli olmalıdır. Parçalar veritabanı, açık dosyalar ve özel dosyalardır.
3. Her parça sitenin kendi `backup_encryption_key` değeriyle açılmalıdır.
4. Parça yeni bir anahtarla açılmamalıdır. Parça bir harfi değişen anahtarla da açılmamalıdır.
5. Yedeğin yanında gizli değer taşıyan başka dosya olmamalıdır.
6. Anahtar yalnız sitenin `site_config.json` dosyasında durmalıdır. Dosya izni `0600` olmalıdır.

Dosya adı şifreleme kanıtı değildir. Betik bu yüzden dosyanın içini okur.

Deneme üç eksik buldu. Eksikler 8 Aralık 2026 Salı günü canlıya eş ortamda ölçüldü.

1. **Ayar kapalıdır.** Hiçbir kod `encrypt_backup` ayarını açmaz. Yeni sitede yedek şifresiz kalır.
   Güncel durum şudur: `platform_core` uygulaması ayarı kurulumda ve her geçişten sonra açar.
   Eski bir sitede ayar ilk geçişten sonra açılır.
2. **`-` ile başlayan anahtar yedeği şifresiz bırakır.** Frappe anahtarı GnuPG'ye komut parçası olarak verir.
   GnuPG, `-` ile başlayan anahtarı seçenek sanar ve durur.
   Frappe bu durumda dosyayı şifresiz bırakır. Dosyanın adında yine `-enc` yazar. Komut yine "başarılı" der.
   Frappe'nin ürettiği her 64 anahtardan biri `-` ile başlar.
   Güncel durum şudur: `platform_core` uygulaması ayarı açmadan önce siteye anahtar yazar.
   Uygulamanın yazdığı anahtar `-` ile başlamaz.
   Uygulama yeni anahtarı yazarken hiçbir ileti göstermez.
   DevOps sorumlusu ilk kurulumdan ya da ilk geçişten hemen sonra anahtarı gizli kasaya kaydeder.
   Anahtar kaydedilmeden site diski kaybolursa o günden sonraki şifreli yedekler açılmaz.
   Uygulama yalnız eksik anahtarı oluşturur. Anahtar tireyle başlarsa işlem durur. Mevcut anahtar korunur.
   Uygulama anahtarı sitenin kendi `site_config.json` dosyasında arar.
   Sitenin anahtarı yoksa ve `common_site_config.json` dosyası anahtar veriyorsa uygulama durur.
   Uygulama bu durumda anahtar yazmaz ve ayarı açmaz. Hata iletisi anahtarı göstermez.
   DevOps sorumlusu ortak dosyadaki anahtarı kaldırmadan önce iki iş yapar:
   1. DevOps sorumlusu anahtarı gizli kasaya kaydeder.
   2. DevOps sorumlusu bu anahtarı kullanan siteleri bulur. Bu anahtarla şifrelenmiş saklanan yedekleri de bulur.
      Bu yedekler yalnız bu anahtarla açılır.
   DevOps sorumlusu bu anahtarı hiçbir sitenin `site_config.json` dosyasına kopyalamaz.
   İki site aynı anahtarı taşırsa bir sitenin anahtarı öteki sitenin yedeğini açar.
   `deploy/remote/restore` bir yedeği yalnız sitenin güncel anahtarıyla açar.
   Durmuş sürüm `rollback --restore-backup` gerektirebilir. DevOps sorumlusu o geri dönüşü anahtarı kaldırmadan önce yapar.
   DevOps sorumlusu sonra şu beş işi sırayla yapar:
   1. DevOps sorumlusu anahtarı ortak dosyadan kaldırır.
   2. Bir sitenin kendi dosyası bu anahtarın kopyasını taşıyorsa DevOps sorumlusu o kopyayı da kaldırır.
   3. DevOps sorumlusu bu sitelerin her birinde geçişi yeniden çalıştırır.
      Uygulama her siteye ayrı bir yeni anahtar yazar.
   4. DevOps sorumlusu her yeni anahtarı gizli kasaya kaydeder.
   5. DevOps sorumlusu G-49 canlı denemesini koşar. Deneme aynı anahtarı taşıyan her siteyi bulgu olarak yazar.
   Eski yedekler yalnız kasadaki eski anahtarla açılır.
   Eski anahtarla geri yükleme `deploy/remote/restore` betiğinde henüz yoktur.
   Yerel deneme eski yedeği eski anahtarla açar. Ayrıntı "Şifreli yedekle deneme" bölümündedir.
   Sitenin anahtarı yedek aracının yazdığı biçimde değilse uygulama yine durur ve anahtara dokunmaz.
   Bu biçim, URL güvenli base64 ile yazılmış 32 rastgele bayttır.
   Yedek komutu başka biçimdeki anahtarı bütün olarak almayabilir.
   O zaman yedek şifresiz kalabilir ya da başka bir metinle açılabilir.
   DevOps sorumlusu önce bu anahtarı gizli kasaya kaydeder, çünkü saklanan bir yedek bu anahtarı gerektirebilir.
   DevOps sorumlusu sonra yerine bu biçimde bir anahtar yazar ya da anahtarı kaldırır.
   Anahtar kaldırılırsa sonraki geçiş yeni anahtar yazar.
   Boş ya da yanlış (`false`) değer eksik anahtar sayılır. Uygulama bu değerin yerine yeni anahtar yazar.
3. **Geri yükleme betikleri şifreli dosya adını tanımaz.** `deploy/remote/restore` ve `deploy/restore_drill.py`
   yalnız `-enc` içermeyen adları arar. Ayar açılırsa bu iki betik yedeği bulamaz. Bu iş G-37 işidir.
   Güncel durum şudur: iki betik de adında `-enc` geçen dosyayı bulur.
   `deploy/remote/restore` bu dosyayı geri yüklemede kullanır.
   `deploy/restore_drill.py` anahtar listesi verilmezse bu dosyayı bulunca durur.
   `platform_core` kurulu sitede ayar açıktır.
   Güncel durum şudur: deneme anahtar listesiyle şifreli parçaları açar (CC-P177).
   Şifreli yedekle geri yükleme canlıya eş ortamda henüz denenmedi.

Bu üç eksik kapanmadan betik alpha ortamında `PASS` vermez.

Frappe her yedeğin yanına `site_config.json` dosyasının kopyasını yazar.
Kopya yedek anahtarını ve sitenin öteki gizli değerlerini şifresiz taşır.
`deploy/remote/backup` bu kopyayı artık yazdırmaz. Betik kopyanın yerine `/dev/null` yolunu verir.
Bu yüzden yedekte anahtar yoktur. DevOps sorumlusu anahtarı ayrı güvenli yerde saklar.
Anahtar kaybolursa şifreli yedek açılmaz.

G-5, başka konumdaki yedek kopyasını kapsar.
Press veritabanı yedeği müşteri yedeğinden ayrı tutulur.
Anahtarlar, parolalar ve imzalı indirme adresleri rapora yazılmaz.

## Veri kaybı sınırı

DevOps sorumlusu yedek aralığını ve tamamlanma süresini ölçer.
RPO, kaybedilebilecek en uzun veri aralığıdır.
Yedek aralığına yeniden deneme ve tamamlanma payı eklenir.
Toplam en fazla 24 saat olmalıdır.
Son başarılı dış kopyanın veri zamanı ayrıca denetlenir.
Kopyanın bitiş zamanı, yedeğin veri zamanı yerine kullanılmaz.
Başarısız bir yedek son başarılı zamanı ilerletmez.

Yerel denetim komutu şöyledir:

```sh
python3.14 -B deploy/backup_export.py policy --evidence /secure/backup-evidence.json
```

Örnek kanıtın alanları şöyledir:

```json
{
  "interval_hours": 20,
  "completion_hours": 2,
  "retry_hours": 2,
  "data_time": "2026-11-23T00:00:00+00:00",
  "backup_success": true,
  "offsite_complete": true
}
```

Bu örnek gerçek başarı kaydı değildir.
DevOps sorumlusu gerçek kanıtı sunucudan üretir.
`backup_interval`, Press'te alt aralık ayarıdır.
Bu ayar tek başına günlük başarıyı garanti etmez.
Eksik yedek uyarısı ve gerçek tamamlanma kaydı ayrıca sınanır.
Zamanlı çalıştırma kurulumu ayrı yetkili sunucu işidir.
Bu not zamanlı iş kurulumu için onay değildir.

## Müşterinin yedeğini indirmesi

1. DevOps sorumlusu farklı takımlarda iki deneme müşterisi hazırlar.
2. DevOps sorumlusu dosyaları içeren şifreli dış yedek oluşturur.
3. İlk müşteri kendi yedeğini yerel araçla indirir.
4. İkinci müşteri ilk müşterinin yedeğini indirmeyi dener.
5. DevOps sorumlusu ikinci müşterinin reddedildiğini doğrular.
6. DevOps sorumlusu süresi dolmuş kimliğin reddedildiğini doğrular.
7. DevOps sorumlusu yanlış anahtarın çıktıyı engellediğini doğrular.
8. DevOps sorumlusu eksik yedek parçasının çıktıyı engellediğini doğrular.

Yabancı yedek denemesi doğrudan Press isteğini de kapsar.
İkinci müşteri `name` alanına kendi sitesini yazar.
İkinci müşteri `backup` alanına ilk müşterinin yedek kimliğini yazar.
DevOps sorumlusu bu birleşimin reddedildiğini doğrular.
İncelenen Press işlevi sorguda hem siteyi hem yedek kimliğini kullanır.
Sunucu denemesi yine de yapılmalıdır.

Müşteri indirme komutunu kendi güvenilir bilgisayarında çalıştırır:

```sh
python3.14 -B deploy/backup_export.py download \
  --press-url https://press.example.test \
  --storage-origin https://storage.example.test \
  --credential-file /secure/press-credential \
  --passphrase-file /secure/backup-passphrase \
  --site tenant.example.test --backup backup-id \
  --output /secure/exported-backup
```

Adresler ve kimlikler örnektir. Gizli değerler komuta yazılmaz.
Kimlik ve anahtar dosyalarının izni `0600` olur.
Çıktı yolu henüz var olmayan bir klasör olmalıdır.
Varsayılan dosya sınırı 20 GiB olur.
GiB, 1.073.741.824 bayttır.
Gerekirse `--max-bytes` dosya başına açık bir sınır belirler.
GnuPG kontrolü varsayılan olarak 300 saniyede durur.
Büyük dosyalarda `--verification-timeout-seconds` ile uygun sınır verilir.
DevOps sorumlusu gerçek dosya boyutuyla bu süreyi doğrular.
Müşteri çıktıyı APFS veya ext4 gibi desteklenen diske yazar.
Bu araç exFAT ve FAT diskleri desteklemez.
DevOps sorumlusu panel bağlantısını bu izin kurallarıyla bütünleştirir.
Panel tamamlanmadan panelden indirme doğrulandı denmez.

## Arşivden sonra saklama

Yedekler, arşiv anından başlayarak en az 6 takvim ayı saklanır.
DevOps sorumlusu Press temizleme ayarlarını bu kurala göre denetler.
Depolama yaşam döngüsü de aynı alt sınırı korur.
Ay sonunda karşılık gelen gün yoksa hedef ayın son günü kullanılır.
Saklama kilidi veya hukuki bekletme varsa otomatik silme yapılmaz.
Bu yerel araç hiçbir yedeği silmez.

DevOps sorumlusu süreyi şu komutla hesaplar:

```sh
python3.14 -B deploy/backup_export.py retention \
  --archived-at 2026-08-31T09:30:00+00:00
```

Kabul için süre dolmadan yedeğin indirilebildiği gösterilir.
Ay sonu ve artık yıl örnekleri de sınanır.
Süre dolması tek başına silme yetkisi vermez.

## Aylık geri yükleme raporu

DevOps sorumlusu her ay izole ortamda geri yükleme denemesi yapar.
İzole ortamın canlı hizmetlerle bağlantısı bulunmaz.
E-posta, ödeme ve dış bildirim gönderimleri kapalı olur.
Rapor şu bilgileri içerir:

- Kullanılan yedeğin kimliği ve veri zamanı.
- Dış kopyanın tamamlanma zamanı.
- Ölçülen veri kaybı aralığı.
- Şifre çözme ve bütünlük sonucu.
- Veritabanı, genel dosyalar ve özel dosyaların sonucu.
- Uygulama açılışı ve temel kayıt kontrolleri.
- Başarı, başarısızlık ve düzeltme sahibi.

Bu rapor otomatik üretilecekse ayrı kurulum onayı gerekir.
Bu görev zamanlı rapor işi kurmaz.

## Üç aylık tam dönüş denemesi

DevOps sorumlusu her üç ayda bir yeni bench hazırlar.
Bench, Frappe uygulamalarının çalıştığı kurulum klasörüdür.
DevOps sorumlusu şifreli müşteri yedeğini bu yeni kurulumda açar.
Veritabanını, genel dosyaları ve özel dosyaları birlikte yükler.
Gerekli anahtarları ayrı güvenli kanaldan sağlar.
Uygulama sürümlerini ve dosya özetlerini rapora ekler.
Frappe'nin ürettiği yedek biçimini müşteri GnuPG sürümüyle dener.
Bu araç `GOODMDC` bütünlük sonucunu gerektirir.
Farklı şifreleme biçimi bu sonucu vermiyorsa araç yedeği reddeder.
Yeni biçim desteği, kaynak doğrulaması ve ayrı regresyon testi gerektirir.
Giriş, temel kayıt okuma ve dosya indirme akışlarını sınar.
Deneme sonrasında yalnız deneme kaynaklarını temizler.

## Yerel geri yükleme denemesi

`deploy/restore_drill.py` yerel yığında geri yükleme denemesi yapar.
Yerel yığın, geliştirme bilgisayarındaki kapsayıcılardır.
Hizmet sözünün değerleri [hizmet sözü belgesindedir](../contracts/backup-sla.md).
Deneme 29 Kasım 2026 Pazar günü yerel yığında geçti.
Sonuç `docs/evidence/g37-restore-drill.json` dosyasındadır.
Bu sonuç sunucu kanıtı değildir.

Geliştirici denemeyi şu sırayla koşar:

1. Geliştirici boş bir port seçer. Örneğin `export PANE_PORT=23720` yazar.
2. Geliştirici yığını açar: `dev/bin/compose up -d --wait tenant-db tenant-redis`.
3. Geliştirici yerel siteyi kurar: `dev/bin/compose run --rm --no-deps tenant-web env/bin/python /workspace/dev/bootstrap.py tenant1.localhost`.
4. Geliştirici denemeyi koşar: `python3.14 -B deploy/restore_drill.py --site tenant1.localhost --result sonuc.json`.
5. Geliştirici yığını kapatır: `dev/bin/compose down`.

Bu komut birimleri silmez. Birim, kapsayıcının verisini tutan disk alanıdır.

Deneme sırasında kaynak siteye başka kimse yazmamalıdır.
Araç kayıt sayılarını yedekten önce ve sonra okur.
Sayılar farklıysa araç yedeği siler ve yeniden alır. Araç bunu en çok 3 kez dener.
Sayılar 3 denemede de değişirse deneme düşer. Hata metni sitenin boşta olmadığını yazar.

Araç işaret notunu adıyla değil başlığıyla arar. Başlık `restore-drill-` ile başlar.
Araç notu sildikten sonra notu yeniden arar.
Sonuç dosyası `marker_removed` alanını yalnız not bulunmazsa `true` yazar.
Frappe silinen not için kaynak sitede bir `Deleted Document` kaydı tutar.
Deneme bu kaydı silmez. Bu yüzden deneme kaynak sitede bu tek izi bırakır.
İşaret notunun bir eki de vardır. Ek, nota bağlı gizli bir dosyadır.
Frappe silinen ek için de bir `Deleted Document` kaydı tutar.

### Boş deneme sitesi

Araç her yazmadan önce hedef siteyi okur.
Hedefte not, dosya ya da fazladan kullanıcı varsa araç durur.
Fazladan kullanıcı, Administrator ve Guest dışındaki kullanıcıdır.
Bu durumda araç hiçbir siteye yazmaz.

Geliştirici var olan bir deneme sitesini `--target` ile seçebilir.
Sitenin adı `restore-drill-` ile başlar ve `.localhost` ile biter.
Geliştirici yalnız ön kontrolü de koşabilir:

```bash
python3.14 -B deploy/restore_drill.py --target restore-drill-bos.localhost --preflight-only --result on-kontrol.json
```

Ön kontrol hiçbir siteye yazmaz. Sonuç dosyasında `written` alanı `false` olur.
Hedef boşsa çıkış kodu 0 olur. Hedef doluysa çıkış kodu 1 olur.

Geri yüklemeden sonra araç notu yeni sitede açar.
Araç ekin yeni sitedeki baytlarını okur.
Araç bu baytların özetini kaynaktaki özetle karşılaştırır.
Özet farklıysa deneme düşer.

### Şifreli yedekle deneme

Bu bölüm CC-P177 işidir. Deneme şifreli yedeği sitenin yedek anahtarıyla açar.
Anahtar listesi, anahtarları sürüm adıyla tutan bir JSON dosyasıdır.
Liste örneği şudur:

```json
{"current": "k2", "keys": {"k1": "<eski anahtar>", "k2": "<güncel anahtar>"}}
```

`current` alanı sitenin güncel anahtarının sürümünü gösterir.
Geliştirici listeyi yalnız deneme klasöründe tutar.
Deneme klasörü bu depo klasörünün dışındadır.
Araç depo içindeki listeyi reddeder. Bu kural anahtarın Git'e girmesini önler.
Dosyayı yalnız sahibi okuyabilmelidir. Dosya izni `0600` olmalıdır.
Araç başka izinli dosyayı reddeder.

Araç anahtarı GnuPG'ye standart girişle verir.
GnuPG, şifreli dosyaları açan programdır.
Anahtar komut satırına, sonuç dosyasına ve hata metnine yazılmaz.
Açılan parçalar ayrı bir çalışma klasörüne yazılır.
Araç deneme bitince bu klasörü siler.

Geliştirici şifreli denemeyi şu sırayla koşar:

1. Geliştirici sitenin anahtarını anahtar listesine `k1` sürümüyle yazar.
2. Geliştirici denemeyi koşar: `python3.14 -B deploy/restore_drill.py --site test-cc-p177.localhost --keyring <liste> --keep-backup --result sonuc.json`.
3. Araç her parçayı güncel sürümle açar. Sonra parçaları boş deneme sitesine yükler.
4. Araç işaret notunu ve ekini yeni sitede okur.
5. Araç yedeğin yanına `backup-record.json` kaydını yazar.

Kayıt anahtarın sürümünü taşır. Kayıt anahtarın kendisini taşımaz.
`--keep-backup` yazılırsa araç yedeği ve kaydı saklar.
Sonuç dosyasının `kept_backup` alanı saklanan klasörü gösterir.

Anahtar değişince eski yedek eski anahtarla açılır. Geliştirici bunu şöyle dener:

1. Geliştirici sitenin anahtarını değiştirir.
2. Geliştirici yeni anahtarı listeye `k2` sürümüyle ekler. Eski `k1` anahtarı listede kalır.
3. Geliştirici `current` değerini `k2` yapar.
4. Geliştirici eski yedeği yükler: `python3.14 -B deploy/restore_drill.py --keyring <liste> --from-backup <saklanan klasör> --result sonuc.json`.

Araç sürümü yedek kaydından okur. Bu yüzden eski yedeği `k1` anahtarıyla açar.
Listede `k1` yoksa araç açık bir hatayla durur.
Bu durumda araç yedeği silmez. Yedek sonraki deneme için kalır.

Anahtar yanlışsa araç parçayı açamaz.
Araç bu durumda açık bir hatayla durur. Hata metni şöyle başlar: "The database part does not open with key version".
Araç deneme sitesini kurmadan durur. Araç kaynak sitedeki deneme kayıtlarını siler.

Yerel şifreli deneme sonucu `docs/evidence/cc-p177-encrypted-restore-drill.md` dosyasındadır.
Bu sonuç sunucu kanıtı değildir.
`deploy/remote/restore` hâlâ yalnız sitenin güncel anahtarını kullanır.

## Sunucuda geri yükleme denemesi

Bu adımların sahibi DevOps sorumlusudur.
Bu görev sunucuya dokunmadı. Aşağıdaki adımlar yapılmadı.

1. DevOps sorumlusu canlıdan ayrı bir deneme sunucusu seçer.
2. DevOps sorumlusu deneme sunucusunda uydurma veriyle bir kiracı sitesi kurar.
3. DevOps sorumlusu `deploy/remote/backup` ile yedek alır.
4. DevOps sorumlusu dış kopyanın tamamlandığını `rclone check` çıktısıyla gösterir.
5. DevOps sorumlusu yedeği yeni bir bench'e `deploy/remote/restore` ile yükler.
6. DevOps sorumlusu iki sitede kayıt sayılarını karşılaştırır.
7. DevOps sorumlusu giriş, kayıt okuma ve dosya indirmeyi dener.
8. DevOps sorumlusu deneme kaynaklarını siler.
9. DevOps sorumlusu sonucu yerel sonuçla aynı alanlarla yazar.

Sonuç dosyası şu alanları taşır: `status`, `parts`, `checks` ve `cleanup`.
`deploy/restore_drill.py` içindeki `evaluate` işlevi sonucu denetleyebilir.
Canlı müşteri verisiyle deneme yapılmaz.
Zamanlı deneme kurulumu ayrı onay ister.

## Kabul ve kanıt

DevOps sorumlusu sunucu sonuçlarını ayrı kanıt dosyasıyla teslim eder.
Yerel başarı, sunucunun başarılı çalıştığı anlamına gelmez.
G-37 kapanışı aylık raporu ve üç aylık tam dönüşü gerektirir.
Müşteri izin sınaması ve 6 aylık saklama kanıtı da gerekir.
Bu kanıtlar olmadan gereksinim açık kalır.

Gerçek okurla denenmedi.
