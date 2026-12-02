# G-151 destek yaşam döngüsü ve yükseltme takvimi

Bu not aylık raporun nasıl üretildiğini anlatır.
Raporu DevOps sorumlusu ve ürün sahibi okur.

Destek bitiş tarihi, üreticinin bir sürüme yama vermeyi bıraktığı gündür.

## Kaynaklar

- Veri `dev/support_lifecycle.json` dosyasında durur.
- Rapor betiği `dev/support_lifecycle.py` dosyasıdır.
- Testler `dev/tests/test_support_lifecycle.py` dosyasındadır.

Betik yalnız Python'un kendi parçalarını kullanır. Betik ağa çıkmaz.
Betik zamanlanmış iş kurmaz. Betiği ayda bir kez bir kişi çalıştırır.

## Raporu üretme

1. Depo kökünde şu komutu çalıştırın: `python3 -I dev/support_lifecycle.py`
2. Betik raporu ekrana yazar.
3. Raporu dosyaya yazdırmak için `--out rapor.md` ekleyin.
   Rapor dosyası veri dosyasıyla aynı olamaz. Aynıysa betik durur ve veriyi değiştirmez.
4. Eski bir günün raporu için `--as-of 2026-12-02` ekleyin.

Aynı veri ve aynı tarih her zaman aynı raporu verir.

## Rapor ne gösterir

Rapor bileşenleri dört bölüme ayırır:

- Destek süresi biten bileşenler ilk bölümdedir.
- 6 ay içinde bitecek bileşenler ikinci bölümdedir.
- Desteği süren bileşenler üçüncü bölümdedir.
- Bitiş tarihi yayımlanmayan bileşenler dördüncü bölümdedir.

Bitiş günü hâlâ destekli gün sayılır. Bileşen ertesi gün "bitti" olur.

Rapor sonra yükseltme takvimini ve kuralları yazar.

## Veriyi güncelleme

Destek durumunu son etiketin tarihinden çıkarmayın. Durumu üreticinin destek tablosundan okuyun.

1. Her ay her kaydın `source` adresini açın.
2. Tarih değiştiyse `support_ends` alanını düzeltin.
3. `checked_on` alanına baktığınız günü yazın.
4. Yeni bir bileşen eklerseniz kaynağını da yazın.

Betik eksik kaydı kabul etmez. Örneğin `support_ends` alanı boşsa betik rapor üretmez ve hatayı yazar.

Betik adres olmayan kaynağı da kabul etmez. Kaynak `http` ya da `https` ile başlar ve sunucu adı içerir. Örneğin `source` alanına `TODO` yazarsanız betik rapor üretmez. Betik adresi açmaz, yalnız yazımını denetler.

Bazı bileşenler bitiş tarihi yayımlamaz. Bu kayıtlarda `support_model` alanı `latest-only` olur.
Bu bileşenlerde yalnız en yeni sürüm yama alır.

## Yükseltme takvimi

Takvim aynı veri dosyasının `upgrade_schedule` bölümündedir.

- Çekirdek küçük sürümü her ay yükselir.
- Kiracı aracının yeni etiketi her ay önce rc ortamında denenir.
- Kimlik sunucusu her küçük sürümde yükselir. Önce o sürümün yükseltme kılavuzu okunur.
- Ön yüz bağımlılıkları grup hâlinde yükselir.

Her yükseltme rc ortamındaki uçtan uca test kanıtıyla yapılır.

## Acil güvenlik yaması

Acil güvenlik yaması takvimi beklemez. Yama hemen uygulanır. Bu kural G-142 kalemine bağlıdır.

Veri dosyasında `waits_for_schedule` alanı `false` olmalıdır. Alan başka bir değer alırsa betik durur.

## Henüz yapılmayanlar

- Rapor canlı sunucuda denenmedi. Betik sunucuya bağlanmaz.
- alpha ortamındaki gece denemesi bu işte kurulmadı. Kural yalnız veri olarak yazıldı.
- Raporun aylık çalıştırılması bir kişinin işidir. Bu iş için zamanlanmış görev açılmadı.
