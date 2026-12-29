# XLIFF aktarma komutu için HTTP ucu açılmaz

Karar tarihi 27 Aralık 2026 Pazar günüdür. Bu karar CC-P298 kapsamındadır.

Bu not D-9 kuralının bir istisnasıdır. Kararı işi yapan ajan verdi. Proje sahibi kararı değiştirebilir.

## Kural

D-9 kuralı, elle başlatılan her komut için bir HTTP ucu ister.
HTTP ucu, bir programın ağ üzerinden çağırdığı sunucu adresidir.

Bu karar tek bir komutu bu kuralın dışında tutar.
`dev/translation_xliff.py` komutu için yeni HTTP ucu yazılmaz.

## Komutun işi

Frappe çeviriyi `translations/tr.csv` dosyasında tutar. Bu dosyaya katalog denir.
XLIFF, çeviri araçlarının ortak dosya biçimidir. Komut XLIFF 2.1 sürümünü kullanır.

Komutun üç işi vardır:

1. `export` kataloğu XLIFF dosyasına yazar.
2. `import` XLIFF dosyasını kataloğa geri yazar.
3. `check` yan dosyayı ve karakter sınırlarını denetler.

Bağlam sütunu XLIFF içinde bağlam notu olur. Geri aktarmada yine bağlam sütunu olur.

## Yan dosya

Yan dosya kataloğun yanında durur. Adı `tr.notes.json` olur.
Dosya bir satır için çevirmen notunu ve en çok karakter sayısını tutar.
Satırı kaynak metin ve bağlam birlikte belirler.

Örnek:

```json
{
  "version": 1,
  "entries": [
    {"source": "Enabled", "context": "PLT AI API", "note": "Checkbox label.", "max_length": 20}
  ]
}
```

Çeviri sınırı aşarsa komut geri aktarmayı durdurur. Komut hatada satırın adını yazar. Katalog değişmez.
Komut yan dosyadaki sınırı kullanır. XLIFF dosyasındaki sınır daha küçükse komut onu kullanır.
Çevirmen XLIFF içindeki sınırı silse bile yan dosyadaki sınır geçerli kalır.

## Güvenlik

XLIFF dosyası dışarıdan gelir. Dosya bir dış varlık taşıyabilir.
Dış varlık, XML okuyucusuna başka bir dosyayı okutan tanımdır.
XLIFF 2.1 bu tanıma ihtiyaç duymaz.

Komut dosyada `DOCTYPE` veya `ENTITY` tanımı görürse dosyayı reddeder.
Komut bu denetimi XML okumasından önce yapar. Bu yüzden tanımdaki dosya hiç açılmaz.

## Gerekçe

1. Komut depo dosyalarını değiştirir. Değişiklik PR ile gelir ve bir kişi inceler.
2. Komut site kaydını ve veritabanını okumaz. Komut sunucuya bağlanmaz.
3. Bir HTTP ucu dışarıdan dosya kabul ederdi. Bu, saldırı yüzeyini büyütürdü.
4. Yapay zekâ aynı işi komutu çalıştırarak yapabilir. Sonucu yine PR incelemesinden geçer.

## Kapsam dışı

- ARB, Android XML ve `.xcstrings` biçimleri bu kararda yoktur.
- Canlı arayüzde çeviri düzenleme ön yüz deposunun işidir.
- Çeviri yönetim sistemi [0040 numaralı karardadır](0040-translation-management-system.md).

## Kullanım

```sh
python3.14 dev/translation_xliff.py export apps/platform_core/platform_core/translations/tr.csv tr.xlf
python3.14 dev/translation_xliff.py import tr.xlf apps/platform_core/platform_core/translations/tr.csv
python3.14 dev/translation_xliff.py check apps/platform_core/platform_core/translations/tr.csv
```
