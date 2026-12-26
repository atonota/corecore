# Karar notu 0033. Benzer görünen harf verisi

Karar tarihi 26 Aralık 2026 Cumartesi günüdür. Bu karar CC-P256 kalemi içindir.

Bu not bir T-2 karar notudur. T-2, yeni araç ya da veri eklemeden önce yazılan değerlendirmedir.

Proje sahibi kararları ajana bıraktı (D-10). Ajan en güvenli ve en yalın seçeneği seçti. Proje sahibi kararı değiştirebilir.

## Sorun

Bazı harfler birbirine çok benzer. Örneğin Kiril “а” harfi Latin “a” harfine benzer.

Bir kişi “paypal” adını Kiril “а” harfiyle yazabilir. Bu ad gözle gerçek addan ayrılmaz. Buna taklit ad denir.

Şirket adresi bugün yalnız ASCII harf kabul eder. ASCII, temel Latin harfleridir. Kişi adında ise böyle bir denetim yoktu.

## İhtiyaç

Sunucu benzer görünen metinleri aynı anahtara indirmeli. Bu anahtara iskelet denir.

Unicode bu kuralı UTS #39 belgesinde tanımlar. UTS #39, Unicode güvenlik kurallarıdır. Kural `confusables.txt` adlı veri dosyasını kullanır.

## Seçenekler

1. Python'un kendi kitaplığını kullanmak. Python bu veriyi taşımaz. Bu seçenek işi çözmez.
2. Yeni bir paket eklemek. Örneğin `confusable_homoglyphs` paketi vardır. Paket yeni bir bağımlılık getirir. Paketin bakımı ve verisinin sürümü bizim elimizde olmaz.
3. Unicode veri dosyasını depoya kopyalamak. İskelet işlevi yaklaşık 20 satırdır. Yeni paket gerekmez.

## Seçilen yol

Üçüncü seçenek seçildi. Yeni paket eklenmedi.

- Veri dosyası `apps/platform_core/platform_core/sdk/data/confusables.txt` yolundadır.
- Dosyanın sürümü Unicode 16.0.0'dır. Python 3.14 de Unicode 16.0.0 kullanır. İki sürüm aynı olmalıdır.
- Dosya kaynağından bayt bayt kopyalandı. Kaynak `https://www.unicode.org/Public/security/16.0.0/confusables.txt` adresidir.
- Dosyanın SHA-256 özeti şudur: `95bd0aad6dced5ebc63436f459c06ab21a8d107cd842fb57f5c3a1e91bca8611`.
- İşlev `platform_core.sdk.homoglyph.skeleton` adını taşır.

## Lisans

Verinin lisansı Unicode-3.0'dır. Bu lisans açık kaynak lisansıdır. Kopyalamaya ve dağıtmaya izin verir.

Lisansın tek koşulu telif bildirimini korumaktır. Bildirim dosyanın ilk satırlarındadır. Dosya bu yüzden değiştirilmeden tutulur.

Lisans metni `https://www.unicode.org/license.txt` adresindedir.

## Bakım

Python yeni bir Unicode sürümüne geçerse veri dosyası da yenilenir. Test bu iki sürümü karşılaştırır. Sürümler ayrılırsa test düşer.

## Geri dönüş

Veri dosyası ve işlev başka bir koda bağlı değildir. İkisi birlikte silinebilir. Kişi adı denetimi o zaman kalkar.

## Davranış

- Bir sözcükte Latin harfi ile Kiril ya da Yunan harfi birlikteyse sunucu adı reddeder. Yanıt 400 `InvalidInput` olur.
- Yalnız Kiril harfli ad kabul edilir. Örneğin “Иван” geçer.
- Türkçe harfler Latin harfidir. Örneğin “Ayşe Işık” geçer.
- E-posta adresinin “@” işaretinden önceki kısmı da aynı kurala uyar.
- Görünmeyen karakter taşıyan ad da reddedilir. Örneğin sıfır genişlikli birleştirici (U+200D) böyledir. Bu karakter ekranda görünmez. Karışık bir sözcüğü iki temiz sözcüğe bölebilirdi.
- İskelet, Unicode'un yok sayılan karakterlerini siler. Bu adım UTS #39 belgesinin 4. bölümündedir.
- Yeni ad sitedeki başka bir adla aynı iskelete sahip olabilir. Bu durumda ad kaydedilir. Yanıt `similar_name` uyarısını taşır. Uyarı öteki kişinin adını vermez.
- Uyarı yine de bir evet ya da hayır yanıtıdır. Bu yüzden yalnız etkin üyeler karşılaştırılır. Etkin üye, açık “Website User” hesabıdır. Personel ve kapalı hesaplar karşılaştırılmaz.
- Türkçe “ı” harfinin iskeleti “i” olur. Bu yüzden “Yılmaz” ile “Yilmaz” birbirine benzer sayılır ve uyarı verir.
- Şirket adresinin kuralı değişmedi.
