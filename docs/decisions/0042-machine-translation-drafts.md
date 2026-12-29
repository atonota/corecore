# Karar notu 0042. Makine çevirisi taslakları

Karar tarihi 27 Aralık 2026 Pazar günüdür. Bu karar CC-P355 kalemi içindir.

Proje sahibi kararları ajana bıraktı (D-10). Ajan en güvenli ve en yalın seçeneği seçti. Proje sahibi kararı değiştirebilir.

## Sorun

Sunucu çevirisi bugün yalnız Türkçedir. Görev 15 dil için daha çeviri istiyor. İlk çeviri makine taslağı olur. Taslak insan incelemesini bekler.

## Seçilen yol

Taslaklar ayrı bir klasörde durur. Klasörün yolu `translations/drafts/<dil>.csv` biçimindedir.

Çatı yalnız `translations/<dil>.csv` dosyasını okur. Bu yüzden taslak kullanıcıya hiç görünmez. Kullanıcı eksik metni İngilizce görür.

Taslak satırında dört sütun vardır:

1. İngilizce kaynak metin
2. Makine taslağı
3. Bağlam
4. İnceleme durumu

Her satırın inceleme durumu `needs_review` olur. Bu değer “inceleme bekliyor” demektir.

## Denetim

`platform_core/translation_drafts.py` modülü taslağı yazar ve denetler. Denetim şu durumlarda düşer:

- Satırda inceleme işareti yoksa.
- Taslakta kaynağın yer tutucusu eksikse. Örneğin `{0}` silinmişse.
- Taslakta kaynağın etiketi değişmişse. Örneğin `<b>` yerine `<i>` yazılmışsa.
- Kaynak metin Türkçe katalogda yoksa.
- Satır yasal bir metinse.
- Bir dilin taslak dosyası yoksa.

Denetimi depo kökünden şu komutla çalıştırın:

```bash
(cd apps/platform_core && python3.14 -B -m platform_core.translation_drafts check platform_core ../press_tr/press_tr)
```

GitHub CI aynı denetimi `dev-tests` adımında çalıştırır. Test dosyası `test_cc_p355.py` dosyasıdır.

## Yasal metinler

Yasal metinler makineyle çevrilmez. Kullanım koşulları, aydınlatma metni, rıza metni ve sözleşme metni bu kapsamdadır. Bu satırlar taslağa girmez.

## Dillerin kaynağı

- İngilizce taslaklar kaynağı kopyalar. Yazımı bölgeye uyarlar. Örneğin en-GB taslağında “color” yerine “colour” yazar.
- fr-CA ve fr-CH taslağı fr taslağından gelir.
- de-CH taslağı de taslağından gelir. “ß” harfi “ss” olur.
- Öteki diller makine çevirisiyle gelir.

Sitede çeviri için `GatewayTranslator` sınıfı kullanılır. Sınıf metni sitenin model geçidine gönderir. Yalnız katalog metni gider. Kayıt verisi gitmez.

Bu ilk taslakları yapay zekâ modeli üretti. İnceleyen kişi onayladığı satırı `translations/<dil>.csv` dosyasına taşır.

## İnsan onayı ve yayın (CC-P429)

Taslak satırı yalnız insan onayıyla yayına çıkar. Onayı dili bilen bir kişi verir. Ajan çeviri onaylamaz.

Onay `translations/reviews/<dil>.json` dosyasında durur. Kayıtta kaynak metin, bağlam, onaylanan çeviri, inceleyenin rolü ve inceleme tarihi bulunur. Kayıtta kişi adı bulunmaz. Rol `Local Reviewer` ya da `Language Reviewer` olur.

Komutları uygulama klasöründen çalıştırın:

```bash
(cd apps/platform_core && python3.14 -B -m platform_core.translation_review approve platform_core de --source "<kaynak>" --context "<bağlam>" --role "Local Reviewer" --date 2026-12-29)
(cd apps/platform_core && python3.14 -B -m platform_core.translation_review promote platform_core de)
(cd apps/platform_core && python3.14 -B -m platform_core.translation_review report platform_core ../press_tr/press_tr)
```

- `approve` onayı kaydeder. İnceleyen kişi düzeltilmiş metni `--translation` ile verebilir. Metin kaynağın yer tutucularını korumalıdır.
- `promote` onaylı satırları `translations/<dil>.csv` dosyasına taşır. Çatı yalnız bu dosyayı okur.
- `promote --source` onaysız bir satırı isterse komut durur. Satırı yazar ve hiçbir dosyayı değiştirmez.
- Kaynak metin değişirse onay düşer. Satır yeniden onay bekler. `promote` düşen onayın yayımladığı metni kaldırır.
- `check` yayındaki her satır için onay arar. Onayın çevirisi yayındaki metinle aynı olmalıdır. Onaysız satır varsa komut hata verir. `test_cc_p429.py` bu denetimi GitHub CI'da çalıştırır.
- Kuraldan önce yayımlanan bir Almanca satır vardır. Bu satır kodda adıyla yazılıdır.
- Yasal metin bu yolla onaylanmaz. Bu yüzden taslak dillerinde yayımlanamaz.
- `report` her dilde bekleyen kritik satır sayısını gösterir.

Kritik metinler önce incelenir. Bunlar giriş, ödeme, silme, güvenlik ve yasal iletilerdir. `contracts/critical_messages.json` içindeki sunucu iletileri de kritiktir.

Rapor için HTTP ucu da vardır: `platform_core.translation_review_api.critical_review_report`. Ucu yalnız System Manager çağırır. Uç hiçbir dosya yazmaz. Onay ve yayın depo komutu olarak kalır. Böylece site uygulama koduna yazmaz. Onay dosyası ve yayın dosyası incelenen bir PR ile gelir.
