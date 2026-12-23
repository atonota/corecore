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
