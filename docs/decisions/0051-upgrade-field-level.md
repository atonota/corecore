# Karar notu 0051: Yükseltme izin düzeyini düşürmez

Karar tarihi 30 Aralık 2026 Çarşamba günüdür. Bu not CC-P719 işi içindir.

## Kural

Bir geçiş, izlenen alanın geçişten önce geçerli olan düzeyini düşürmez.
Hedef şu üç değerin en yükseğidir: önceki geçerli düzey, geçişten sonraki geçerli düzey ve sürümün yükselttiği alan düzeyi.

- Önceki geçerli düzey geçişten önce kopyaya yazılır. Bu değer `permlevel` Property Setter kaydıdır. Kayıt yoksa alanın kendi düzeyi kullanılır.
- Kopyada alanın geçişten önceki standart düzeyi de vardır. Yeni standart düzey ondan yüksekse sayılır. Alan bu geçişte ilk kez standart oluyorsa her zaman sayılır.
- Hedef yerindeki düzeyden yüksekse tek bir `permlevel` ayarı yazılır. Bu yazım fixture kilidinden muaftır.
- Geçmişe yalnız yazılan düzey kaydedilir. `before` canlı düzeydir, `after` hedeftir.
- İzlenen alanlar kopyadaki özel alanlar ve daha önce standart olmuş müşteri alanlarıdır.

Kod `apps/platform_core/platform_core/access/upgrade_snapshot.py` içindeki `level_snapshot` ve `LevelKeeper` adlarındadır.
Test `apps/platform_core/platform_core/tests/test_cc_p719_level_table.py` dosyasındadır.

## Bilinen ve kabul edilen iki sonuç

1. Sürüm kendi verdiği düzeyi sonraki sürümde düşüremez. Düzeyi yönetici düşürür.
2. Sürüm her geçişte fixture ya da `custom/*.json` ile düzey gönderiyorsa, yöneticinin düşürdüğü düzey o değere geri çıkar.
