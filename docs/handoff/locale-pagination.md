# Dil ve sayfalama testlerinin devri

AJA-97, G-73 ve G-150 için sunucu testlerini ve liste ucunu taşır.
Panel işi kapsam dışı: atonota-web.

## Yapılanlar

1. Liste ucu `platform_core.api.collection.list_records` adını taşır.
2. Uç bir sayfada en çok 20 satır döndürür. `limit_start` en çok 10000 satır atlar. Kararın numarası O-82'dir.
3. Alt tablo yalnız tek üst kaydın içinde okunur.
4. Sabit metin denetimi `dev/check_translations.py` dosyasındadır.
5. Denetimin testi `dev/tests/test_translation_guard.py` dosyasındadır. Bu test 4. dal kapısında koşar.
6. Yerel sorgu planı henüz alınmadı. Plan `docs/explain-collection-local.md` dosyasına yazılacak.

## Sabit metin denetimi

Denetim `frappe.throw` ve `frappe.msgprint` çağrılarına bakar.
İletinin `_()` içinden geçmesi gerekir.
Düz, biçimli veya birleştirilmiş metin satır numarasıyla raporlanır.
Test ve yama dosyaları taranmaz. Bu dosyalar kullanıcıya metin göstermez.

Denetimi tek başına şu komut koşar:

```bash
~/.local/bin/python3.14 -B dev/check_translations.py
```

## Güvenlik incelemesi

Okuyucu kullanıcı Website User türündedir.
Bu yüzden yeni uç `hooks.py` içindeki `website_user_allowed_methods` listesine eklendi.
Yeni uç dışarıya açık bir okuma yoludur.
SecOps ucu `13f573ee6d7d4b8f5bdb11669d48c7802310a2fe` commit'inde inceledi ve onayladı.
İnceleme notu üzerine `limit_start` için 10000 satırlık üst sınır eklendi.
SecOps ucu `7824d8e662061901aa7746fd140c384278e73818` commit'inde yeniden inceledi ve onayladı (K-09).
P3 notu üzerine, olmayan üst kayıt ile okunamayan üst kayıt aynı 403 yanıtını döner.

## Alt tablo alan izni

Frappe liste yolu, üst kayıttaki tablo alanının izin düzeyini denetlemez.
Yeni uç bu alanı kendisi denetler. Riskin geri kalanını eski depodaki AJA-183 görevi izler.

## Frappe test ortamı gelince yapılacaklar

Kod commit'lendi. Frappe testleri GitHub CI'da koşmaz. Bu testleri Jenkins ve yerel `dev/bin/test` koşar.
2 Aralık 2026 Çarşamba günü yerel Docker soketi yanıt vermedi. Bu yüzden şu adımlar bekliyor:

1. Ucu eklemeden önceki commit'te sayfalama testini koşun. Test düşmelidir. Örnek komut: `PANE_PORT=<port> dev/bin/test platform_core --module platform_core.shell.test_pagination`.
2. Son commit'te dilin, sayfalamanın ve özetin testlerini koşun.
3. Aynı yerel veritabanında sorgu planını alın.
4. Planı `docs/explain-collection-local.md` dosyasına yazın.
5. Altı dal kapısını sırayla koşun.
