# Dil ve sayfalama testlerinin devri

Bu not G-73 ve G-150 işlerinin sunucu tarafını anlatır. İş eski depodan AJA-2447 kapsamında taşındı. Panel işi bu notun kapsamı dışındadır. Panel `atonota/corecore-web` deposundadır.

## Yapılanlar

1. Liste ucu `platform_core.api.collection.list_records` adını taşır.
2. Uç bir sayfada en çok 20 satır döndürür. Karar O-85'tir.
3. Alt tablo yalnız tek üst kaydın içinde okunur.
4. Üst kayıt yoksa istek 403 alır. Okunamayan kayıt da 403 alır.
5. Sabit metin denetimi `dev/check_translations.py` dosyasındadır.
6. Denetimin testi `dev/tests/test_translation_guard.py` dosyasındadır. GitHub CI bu testi `dev-tests` denetiminde koşar.
7. Sayfalama testi `apps/platform_core/platform_core/shell/test_pagination.py` dosyasındadır.
8. Dil biçimi testi `apps/platform_core/platform_core/shell/test_bootstrap_locale.py` dosyasındadır. Karar O-84'tür.

## Sabit metin denetimi

Denetim `frappe.throw` ve `frappe.msgprint` çağrılarına bakar. Kullanıcıya görünen ileti `_()` içinden geçmelidir. Düz, biçimli ya da birleştirilmiş metin satır numarasıyla raporlanır. Test ve yama dosyaları taranmaz. Bu dosyalar kullanıcıya metin göstermez.

Bir ileti başka hattın dosyasında olabilir. Bu iletiler `PENDING` listesinde bekler. Listedeki ileti düzelince sahibi kaydı siler. Düzelen ileti listede kalırsa test düşer. Şu an listede bir ileti var. İleti `apps/press_tr/press_tr/panel_settings.py` dosyasındadır.

Denetimi tek başına şu komut koşar. Komut Python 3.14 ister:

```bash
python3.14 -B dev/check_translations.py
```

## Güvenlik incelemesi

Okuyucu kullanıcı Website User türündedir. Bu yüzden yeni uç `hooks.py` içindeki `website_user_allowed_methods` listesine eklendi. Bu değişiklik `platform_core` Semgrep onay özetini değiştirir. Özet `dev/security/semgrep-exceptions.json` dosyasındadır. Güvenlik sorumlusu yeni özeti ve ucu inceler.

## Alt tablo alan izni

Frappe liste yolu, üst kayıttaki tablo alanının izin düzeyini denetlemez. Tablo alanı Frappe'nin izinli alan listesine de girmez. Bu yüzden yeni uç tablo alanının izin düzeyini kendisi denetler.

## Açık kalan adım

Yerel sorgu planı alınmadı. Plan, liste sorgusunun hangi dizini kullandığını gösterir. Sorumlu ekip planı aynı yerel veritabanında alır. Sonra planı bu nota ekler.
