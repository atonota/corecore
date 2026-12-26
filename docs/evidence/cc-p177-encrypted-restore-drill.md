# CC-P177 şifreli yedek denemesi

Bu dosya CC-P177 işinin yerel deneme sonucudur.
Deneme 26 Aralık 2026 Cumartesi günü yerel yığında yapıldı.
Yerel yığın, geliştirme bilgisayarındaki kapsayıcılardır.
Bu sonuç sunucu kanıtı değildir. Deneme hiçbir sunucuya dokunmadı.

Sonuç dosyalarının tamamı `docs/evidence/cc-p177-encrypted-restore-drill.json` dosyasındadır.
Bu dosyalarda anahtar yoktur. Dosyalar yalnız anahtarın sürüm adını taşır.

## Deneme ortamı

Kaynak site `test-cc-p177.localhost` adlı yerel deneme sitesidir.
Sitede `platform_core` ve `tr_localization` uygulamaları kuruludur.
Sitenin `System Settings` içindeki `encrypt_backup` ayarı açıktır.
Anahtar listesi deneme klasöründe durdu. Deneme klasörü depo klasörünün dışındaydı.
Liste dosyasının izni `0600` idi.
Deneme bitince liste dosyası silindi.

Yedeğin üç parçası da şifreliydi. Parçalar veritabanı, açık dosyalar ve özel dosyalardır.
Her parça OpenPGP iletisiyle başladı. İlk iki bayt `8c 0d` idi.
Saklanan yedek klasöründe site ayarı kopyası yoktu.

## CC-P177-A: şifreli yedeği boş siteye yükleme

Deneme geçti. Sonuç dosyası `pass` yazar.

1. Araç hedef sitenin boş olduğunu gördü.
2. Araç her parçayı `k2` sürümüyle açtı.
3. Araç parçaları yeni deneme sitesine yükledi.
4. Araç işaret notunu yeni sitede buldu.
5. Ekin baytları kaynaktakiyle aynıydı.
6. İzinli üye paylaşılan dosyayı aldı. Öteki üye ret aldı.
7. Kayıt sayıları iki sitede aynıydı.

Kurtarma süresi 93,35 saniye oldu. Hedef 300 saniyeydi.
Araç yedeği ve `backup-record.json` kaydını sakladı. Kayıtta `key_version` değeri `k2` idi.

## CC-P177-B: anahtar değişince eski yedeği yükleme

Deneme geçti. Sonuç dosyası `pass` yazar.

1. Geliştirici sitenin anahtarını değiştirdi. Yeni sürümün adı `k3` oldu.
2. Anahtar listesi `k2` anahtarını korudu. Listenin güncel sürümü `k3` oldu.
3. Araç saklanan yedeği yeni bir deneme sitesine yükledi.
4. Araç sürümü yedek kaydından okudu. Bu yüzden parçaları `k2` anahtarıyla açtı.
5. İşaret notu ve ek yeni sitede okundu.
6. Dosya izni ve kayıt sayıları A denemesindeki gibi doğrulandı.

Kurtarma süresi 36,46 saniye oldu. Hedef 300 saniyeydi.
Araç denemeden sonra saklanan yedeği sildi.

İlk B denemesi `k1` anahtarıyla yapıldı.
O denemede bütün kayıt kontrolleri geçti.
Kurtarma süresi 315,95 saniye oldu ve 300 saniyelik hedefi aştı.
Bilgisayarın yükü o sırada yüksekti. Bu yüzden A ve B yeniden koşuldu.
Yukarıdaki sonuçlar ikinci koşunun sonuçlarıdır.

## CC-P177-C: yanlış anahtar

Deneme beklenen hatayla durdu.

Anahtar listesi `k9` sürümünü verdi. Site bu anahtarı hiç kullanmadı.
Araç veritabanı parçasını açamadı.
Hata metni şuydu: "The database part does not open with key version k9. The key is wrong or the part is damaged".
Araç deneme sitesini kurmadı. Araç hiçbir parçayı yüklemedi.
Araç kaynak sitedeki deneme kaydını, dosyayı ve üyeleri sildi.
Araç yedeği ve açılan parçaların klasörünü de sildi.

## Komutlar

Geliştirici yığını `PANE_PORT=47730` ve `FS_COLIMA_PROFILE=default` ile açtı.
Komutlar şunlardı:

```bash
python3.14 -B deploy/restore_drill.py --site test-cc-p177.localhost --keyring <liste> --keep-backup --result a.json
python3.14 -B deploy/restore_drill.py --keyring <liste> --from-backup /home/frappe/frappe-bench/sites/restore-drill/02d91857c3596576ef977e1bcd72cbe4 --result b.json
python3.14 -B deploy/restore_drill.py --site test-cc-p177.localhost --keyring <yanlış liste> --result c.json
```

## İncelemeden sonraki deneme

Bağımsız inceleme bir GnuPG denetimi önerdi.
Araç artık GnuPG'nin iki onayını ister. Onaylar `DECRYPTION_OKAY` ve `GOODMDC` adını taşır.
Birinci onay parçanın açıldığını gösterir. İkinci onay parçanın bozulmadığını gösterir.
Onay gelmezse araç parçayı kullanmaz.
A denemesi bu denetimle `k3` anahtarıyla yeniden koşuldu. Deneme geçti.

## Denetim sonrası deneme

Araç anahtarı kapsayıcıya artık bir ortam değişkeniyle taşır.
Komut satırı yalnız değişkenin adını taşır. Değişkenin adı `RESTORE_DRILL_STDIN` olur.
Kapsayıcıdaki kabuk anahtarı GnuPG'nin standart girişine verir.
Kabuk sonra değişkeni siler.
A ve B denemeleri bu yolla `k3` anahtarıyla yeniden koşuldu. İki deneme de geçti.
