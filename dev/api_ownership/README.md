# API sahiplik kaydı (G-126)

Her API ucunun bir sahip kaydı vardır.
Kayıt `contracts/api-ownership.json` dosyasındadır.

## Kayıtta ne yazar

Her kayıt bir uçtur. Kayıtta şu alanlar bulunur:

- `endpoint` alanı ucun adını tutar. Örneğin `platform_core.api.access.get_rules`.
- `app` ve `file` alanları ucun uygulamasını ve dosyasını tutar.
- `owner_team` alanı sahip işi tutar. Ad `AGENTS.md` içindeki klasör tablosundan gelir.
- `status` alanı üç değerden birini alır: `upstream-ready`, `new-custom`, `upstream-patch`.
- `version` alanı ucun sürümünü tutar. Biçim `1.2.3` şeklindedir.
- `methods` ve `access` alanları koddaki `frappe.whitelist` ayarıyla aynı olur.
- `methods` alanı bir listedir. Her yöntem ayrı öğe olur. Örnek: `["GET", "POST"]`.

`overrides` bölümü `override_whitelisted_methods` satırlarını tutar.
Bu satırlarda `target` alanı bizim fonksiyonumuzu gösterir.

## Denetim

Denetim kodu tarar ve kayıtla karşılaştırır.
Şu durumlarda denetim düşer:

1. Kodda bir uç var ama kayıtta yok.
2. Kayıtta bir uç var ama kodda yok.
3. Kayıtta sahip takım ya da sürüm boş.
4. Kayıttaki dosya, yöntem ya da erişim kodla uyuşmuyor.
   Kayıttaki `methods` alanı liste değilse denetim düşer. Örnek: `"GET, POST"`.
   Yöntemler tek öğede birleşirse de denetim düşer. Örnek: `["GET, POST"]`.
   Kayıttaki `methods` listesinde metin olmayan öğe varsa da denetim düşer.
5. İki uygulama aynı hazır ucu değiştiriyor.
6. Denetim bir `override_whitelisted_methods` satırını okuyamıyor.

Denetim `frappe` içe aktarmasını dekoratörün çalıştığı kapsamda arar.
Örneğin `try` ya da `if` içindeki `import frappe` satırı da sayılır.
Böylece bu bloklarla yazılan uç kayıttan kaçamaz.

Bir işlevin içindeki içe aktarma yalnız o işlevde geçerlidir.
Bu içe aktarma başka bir işlevi uç yapmaz.
Sınıf gövdesindeki içe aktarma yalnız o sınıfın işlevlerinde geçerlidir.

Denetim `hooks.py` dosyasının en üst düzeyindeki üç yazımı okur:

- `override_whitelisted_methods = {"ad": "hedef"}`
- `override_whitelisted_methods: dict[str, str] = {"ad": "hedef"}`
- `override_whitelisted_methods["ad"] = "hedef"`

Ad ve hedef düz metin olmalıdır. Başka yazım denetimi düşürür.
Örneğin `override_whitelisted_methods.update(...)` satırı denetimi düşürür.

Kanca atama yapmadan da gelebilir. Denetim bu satırları da düşürür:

- `from .settings import override_whitelisted_methods`
- `from .settings import x as override_whitelisted_methods`
- `from .settings import *`
- `globals()["override_whitelisted_methods"] = {...}`

Yorum satırı ve açıklama metni denetimi düşürmez.

Yeni uç ekleyen kişi kayda da bir satır ekler.

Denetimi depo kökünden şu komutla koşun:

```bash
python3.14 -I dev/api_ownership/registry_check.py .
```

Denetimin testleri şu komutla koşar:

```bash
python3.14 -I -m unittest discover -s dev/api_ownership
```

Kodda Python 3.12 sözdizimi var. Bu yüzden Python 3.9 ile tarama hata verir.
`dev/tests/test_api_ownership_registry.py` aynı denetimi gerçek kodda koşar.

## Kararlı API sözleşmesi (G-173)

Kayıttaki her uç `stability` alanını taşıyabilir.
Alan iki değerden birini alır: `stable` ya da `experimental`.
Alan yoksa uç deneyseldir. Deneysel uç her sürümde değişebilir.

Kararlı uç bir büyük sürüm boyunca uyumsuz değişmez.
Kararlı ucun sürümü en az `1.0.0` olur.
Kararlı ucun imza geçmişi `contracts/api-stability.json` dosyasındadır.
İmza dört bilgiden oluşur: parametreler, ek anahtar kabulü, yöntemler ve erişim.

Denetim şu durumlarda düşer:

1. Koddaki imza geçmişin son kaydından farklı.
2. Kayıttaki sürüm geçmişin son sürümünden farklı.
3. İki kayıt arasında uyumsuz değişiklik var ve büyük sürüm artmadı.
4. Kararlı uç işaretlenmeden silindi.
5. Kullanımdan kalkacak uç `docs/api-changelog.md` notunda yok.
6. Çalışma anı dosyası sözleşmeyle aynı değil.

Uyumsuz değişikliğe şu örnekler girer:

- Bir parametre silinir.
- İsteğe bağlı parametre zorunlu olur.
- Yeni zorunlu parametre eklenir.
- Bir HTTP yöntemi silinir.
- Misafir erişimi kalkar.

Yeni isteğe bağlı parametre uyumludur. Küçük sürüm artışı yeter.

Kararlı ucu değiştiren kişi şu adımları izler:

1. Geçmişin sonuna yeni sürümle bir kayıt ekler.
2. Aynı sürümü `contracts/api-ownership.json` kaydına yazar.

Kararlı ucu kaldıran kişi şu adımları izler:

1. Uca `deprecated` notunu ekler.
2. Not `since`, `date`, `removal` ve `replacement` alanlarını taşır.
3. Notu `docs/api-changelog.md` dosyasına yazar.
4. Çalışma anı dosyasını günceller.
5. Sonraki büyük sürümde geçmişe `{"version": "2.0.0", "removed": true}` kaydını ekler.

Çalışma anı dosyası `apps/platform_core/platform_core/api_stability/deprecations.json` yoludur.
Uç çağrılınca yanıt `Deprecation` ve `X-API-Deprecation` başlıklarını taşır.

Denetimi depo kökünden şu komutla koşun:

```bash
python3.14 -I dev/api_ownership/stability_check.py .
```

Denetim geçerse kararlı uç sayısını ve her kararlı ucun adını yazar.
Denetim düşerse her hatayı ucun adıyla yazar.

`test_cc_p405.py` denetimi gerçek kodun bir kopyasında koşar (CC-P405).
Test kopyada kararlı ve deneysel bir ucun parametresini değiştirir.
