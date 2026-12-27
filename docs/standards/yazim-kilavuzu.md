# Ürün metni yazım kılavuzu

Bu kılavuz ekranda görünen metni anlatır. Kaynak metin İngilizcedir. Türkçesi `tr.csv` dosyalarına girer.

Terim sözlüğü `contracts/termbase.json` dosyasındadır. Terim sözlüğü, onaylı kelimelerin listesidir.

## Kaynak metin: en-GB

Kaynak metni İngiliz İngilizcesiyle yazın. Bu yazımın kodu `en-GB` olur.

- "-ise" yazımını kullanın. Örneğin "organise" yazın, "organize" yazmayın.
- "-our" yazımını kullanın. Örneğin "colour" yazın, "color" yazmayın.
- Tarihte sıra sayısı kullanmayın. "2 June" yazın, "2nd June" yazmayın.
- Tarihte virgül kullanmayın. Örneğin "4 June 2027" yazın.
- Saati "5:30pm" biçiminde yazın.
- Kod adları bu kurala girmez. Örneğin `color` alan adı aynen kalır.

Kılavuz GOV.UK yazım kılavuzunu temel alır. Gerekçe `gilt-kapsami.md` dosyasının 5. bölümündedir.

## Türkçe metin: hitap "siz"

Türkçe metinde kullanıcıya "siz" diye seslenin.

- Doğru: "Parolanızı değiştirin."
- Yanlış: "Parolanı değiştir."
- Aynı metinde hitabı değiştirmeyin.
- Kısa ve tam cümle kurun.

## Terimler

Sözlükteki terimi her satırda aynı karşılıkla yazın. Örneğin "password" her yerde "parola" olur.

Yasaklı karşılığı kullanmayın. Örneğin "password" için "şifre" yazmayın.

Tırnak içindeki ekran ve kayıt adları denetime girmez. Bu adlar yazıldığı gibi kalır.

## Çevrilmeyecek adlar

Bazı adlar Türkçede de aynı kalır. Örneğin `OAuth`, `MCP` ve `Keycloak` çevrilmez.

Kaynak metinde bu ad geçiyorsa Türkçe metinde de aynen geçmelidir. Ada Türkçe ek gelebilir. Örneğin "Keycloak'a" yazabilirsiniz.

Tam liste `contracts/termbase.json` dosyasındaki `do_not_translate` alanındadır.

## Denetim

Denetimi depo kökünde şu komut çalıştırır:

```bash
python3.14 -B dev/check_translations.py
```

Denetim her aykırı satırın dosyasını ve satır numarasını yazar. Önerilen terimi de yazar.

Bugünkü aykırı satırlar sözlükteki `pending` listesindedir. Satırın sahibi satırı düzeltir. Sonra satırı listeden siler. Düzeltilmiş satır listede kalırsa denetim düşer.

## Yeni terim ekleme

1. Terimi `terms` listesine yazın.
2. Kaynak terimi `source` alanına yazın.
3. Türkçe karşılığı `target` alanına yazın.
4. Yasaklı karşılıkları `forbidden` alanına yazın. Her çekimli biçimi ayrı yazın.
5. Denetimi çalıştırın.
6. Denetim aykırı satır bulursa satırları `pending` listesine yazın.

Var olan çevirileri bu iş için topluca değiştirmeyin.
