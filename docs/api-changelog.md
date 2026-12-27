# API değişiklik notu

Bu not corecore uçlarının sürüm değişikliklerini anlatır. Uç, dışarıdan çağrılan sunucu işlevidir.

## Kararlılık düzeyleri

Her uç iki düzeyden birini taşır:

- `stable` düzeyi kararlı uçtur. Kararlı uç bir büyük sürüm boyunca uyumsuz değişmez.
- `experimental` düzeyi deneysel uçtur. Deneysel uç her sürümde değişebilir.

Düzey `contracts/api-ownership.json` dosyasındaki `stability` alanındadır. Alan yoksa uç deneyseldir.

## Kullanımdan kaldırma

Kararlı uç iki adımda kaldırılır:

1. Uç önce "kullanımdan kalkacak" diye işaretlenir.
2. Uç sonra yeni bir büyük sürümde silinir.

İşaretli uç bu notta adıyla yazılır. Uç çağrılınca yanıt iki başlık taşır:

- `Deprecation` başlığı işaretlenme gününü verir.
- `X-API-Deprecation` başlığı silinme sürümünü ve yerine geçen ucu verir.

Sunucu her çağrıyı günlüğe uyarı olarak da yazar.

## Kullanımdan kalkacak uçlar

Bugün kullanımdan kalkacak uç yoktur.

Yeni işaret bu listeye şu biçimde girer:

- `uç.adı` ucu 1.1.0 sürümünde işaretlendi. Uç 2.0.0 sürümünde silinir. Yerine `yeni.uç.adı` ucunu kullanın.

## Sürüm geçmişi

Bugün kararlı uç yoktur. Bütün uçlar deneyseldir.

### Yardım sözleşmesi 0.4.0

`platform_core.api.help.get_release_notes` ucu eklendi. Uç deneyseldir.

Bu uç sürüm notlarını okurun dilinde verir. Sürüm notu, bir sürümde nelerin değiştiğini anlatan kısa metindir. Notlar “PLT Release Note” kaydında durur. Her kayıt bir sürümü, bir dili ve bir metni tutar.

Uç notları şu sırayla seçer:

1. Sunucu önce okurun dilindeki notu arar. Örneğin `tr` dilini arar.
2. Not yoksa sunucu ana dili arar. Örneğin `tr-TR` için `tr` notunu arar.
3. Bu not da yoksa sunucu `en-GB` notunu verir. Yanıtta `fallback` alanı `true` olur.

Yalnız oturum açmış kullanıcı bu ucu çağırabilir. Bu not dosyası Türkçe kalır. Kullanıcıya görünen sürüm notları ise bu uçtan her dilde okunur.
