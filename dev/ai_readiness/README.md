# Yapay zekâ uygunluk kapısı

## Denetimler ve bulguların kapanışı

Depo kökünde `dev/bin/ai-readiness` komutunu çalıştırın.
Kapı her bulgu için dosyayı, satırı ve kuralı gösterir.
Programdan okumak için komuta `--json` ekleyin.

- `0` hiçbir hata bulgusu olmadığını gösterir.
- `1` en az bir hata bulgusu olduğunu gösterir.
- `2` komut veya çalışma ortamı hatasını gösterir. Örneğin Git yolu bulunmayabilir.

Tablodaki **Her kipte** ifadesi, kural çalışıp hata bulduğunda kapının durduğunu belirtir.
Yalnız uyarı veya `not_run` sonucu kapıyı durdurmaz.
`not_run`, denetimin bir kısmının veya tamamının çalışmadığını belirtir.
Kapı tek tek denetimleri kapatan bir seçenek sunmaz.
Orkestratör, ad denetiminin kipini `dev/naming/enforcement.json` dosyasından yönetir.

| Kural | Kapı neyi bulur? | Kapı ne zaman durur? | Bulguyu nasıl kapatırsınız? |
| --- | --- | --- | --- |
| `input` | Okunamayan dosya, bozuk kaynak veya eksik modül sınırı. | Her kipte. | Dosyayı veya modül sınırı kaydını düzeltin. |
| `doctype` | Kayıt türünde veya alanında eksik açıklama. | Her kipte. | Eksik açıklamayı DocType tanımına ekleyin. |
| `endpoint`, `test-endpoint` | Ağ işleviyle OpenAPI sözleşmesinin uyuşmaması veya ağdan açılan test işlevi. | Her kipte. | İşlevi ve sözleşmeyi eşleyin. Test işlevini ağ erişimine kapatın. |
| `provider`, `model` | Yasak sağlayıcı kitaplığı veya uygulama koduna yazılan model adı. | Her kipte. | Sağlayıcı işlemini model geçidine taşıyın. Model adını kayıt listesine yazın. |
| `scheduler` | Kanca veya kayıt yoluyla eklenen zamanlanmış iş. Kapı, başka bir modülün kanca dosyasına `scheduler_events` yazmasını da bulur. Kapı Python kodunda `Scheduled Job Type`, `Auto Repeat`, `Auto Email Report`, `Scheduler Event`, `Days Before`, `Days After` ve `Scheduled Job Log` adlarını da bulur. Kapı kanca modülüne ya da `frappe.get_hooks` işlevine yapılan her yazmayı bulur. Olayı "Days Before" ya da "Days After" olan bildirim kaydı da bulgudur. Zamanlanmış iş günlüğüne bağlı `Server Script` de bulgudur. | Her kipte. | Zamanlamayı kaldırın. İş için onaylı elle başlatma yolunu kullanın. |
| `bytecode` | `apps` altındaki derlenmiş Python dosyası (`.pyc`, `.pyo`). Kapı bu dosyaları okuyamaz. | Her kipte. | Derlenmiş dosyayı silin ve kaynak dosyayı depoya koyun. |
| `frappe-tracked` | Git'in izlediği `apps/frappe` dosyası. Frappe çekirdeği depoya girmez. | Her kipte. | Dosyayı `git rm --cached` ile indirin. Frappe'yi `FRAPPE_SOURCE` ile verin. |
| `hook-dynamic` | Kanca dosyasında içe aktarma veya dolaylı kanca kaydı. Kanca dosyası `hooks.py` ya da `hooks/__init__.py` dosyasıdır. Kanca dosyası hiçbir modülü içe aktaramaz. Uygulama paketinin `__init__.py` dosyası da aynı kurala uyar. İstisna yoktur. Örneğin `from . import __version__ as app_version` satırı da bulgu verir. | Her kipte. | Kancayı dosyanın en üst düzeyinde tek atamayla yazın. İçe aktarma satırını kaldırın. |
| `ai-tool` | Eksik araç işlevi, açıklama veya yazma önizlemesi. Kapı, ağdan çağrılabilen yazma işlevini de bulur. | Her kipte. | Geçerli işlevleri ve açıklamaları ekleyin. Önizlemeyi ayırın. Yazmayı ortak insan onayı yoluna bağlayın. |
| `sql` | Yapay zekâ araçlarında ham SQL veya doğrudan veritabanı erişimi. Kapı çözülemeyen araç kancasını da bildirir. | Her kipte. | Frappe'nin izin denetleyen veri yolunu kullanın. Kanca adresini düzeltin. |
| `website-user` | İzin listesinde eksik, ağdan kapalı veya yöneticiye ya da servise ayrılmış yöntem. | Her kipte. | Uygun olmayan yöntemi listeden çıkarın. Hazır Frappe yöntemleri için sözleşmenin 5. bölümünü kullanın. |
| `decision-number` | Aynı dört haneli numarayı taşıyan karar notları. | Her kipte. | Orkestratörün verdiği boş numarayı kullanın. Bağlantıları da güncelleyin. |
| `forbidden-name` | Git'in izlediği ad, içerik ve kayıt mesajlarında D-13 ihlali. Kapı Git taraması hatasını da bildirir. | Her kipte. | Adı proje kararındaki karşılığıyla değiştirin. Kayıt geçmişi için orkestratöre bulgu adresini bildirin. |
| `naming.*` | Ad betiğinin bulduğu kural ihlali. | `advisory` kipinde uyarı. `enforce` kipinde yalnız `legacy-name`, `turkish-name`, `module-name` ve `translation-binding` durdurur. | Bildirilen adı veya çeviri bağını düzeltin. |
| `naming-config`, `naming` | Geçersiz ad ayarı veya çalışmayan ad betiği. | Hatalı kip dosyası veya bozuk betik her kipte durdurur. Betik yoksa yalnız `enforce` durdurur. | Kip dosyasını düzeltin. Gereken ad betiğini geri yükleyin. |
| `translation-columns`, `translation-duplicate` | Üç sütun taşımayan kayıt veya yinelenen kaynak ve bağlam çifti. | Her kipte. | Kaynak, çeviri ve bağlam sütunlarını tamamlayın. Yinelenen çifti tek kayda indirin. |
| `translation-core` | Frappe ile aynı bağlamsız kaynağa verilen farklı çeviri veya okunamayan katalog. | Her kipte. Katalog yoksa `not_run` görünür. | Çekirdek çevirisini kullanın veya farklı anlama bağlam ekleyin. Katalog okuma hatasını giderin. Çekirdekteki yazım hatasını düzelten bağlamsız satır yalnız `translations.py` içindeki `CORE_CORRECTIONS` listesindeyse geçer. Liste bugün yalnız Türkçe `Connected App` kaydını taşır. |
| `dependency-frappe` | Frappe 16.56.0'ın kesin sürümünü dışarıda bırakan uygulama kuralı. | Her kipte. Kaynak veya desteklenen sürüm kuralı yoksa ilgili karşılaştırma `not_run` kalır. | `pyproject.toml` kuralının Frappe sürümüne izin vermesini sağlayın. |
| `dependency-rule`, `dependency-input` | Uygulamalar arasında farklı sürüm kuralı veya okunamayan bağımlılık dosyası. | Her kipte. Desteklenmeyen biçim `not_run` olarak atlanır. | Sürüm kurallarını eşleyin. Varsa TOML dosyasındaki okuma hatasını düzeltin. |
| `shellcheck.SC…` | Kabuk betiklerinde söz dizimi, tırnak veya taşınabilirlik sorunu. | Her kipte uyarı. Sabit imaj yoksa `not_run` görünür. | Sahip iş, bildirilen satırı ShellCheck kuralına göre düzeltir. |

Frappe kaynağının yolunu `FRAPPE_SOURCE` değişkenine yazın.
İsterseniz yolu `--frappe-root <yol>` seçeneğiyle verin. Bu seçenek önceliklidir.
Kaynak yoksa çekirdek karşılaştırmaları atlanır.
Kip dosyası yoksa kapı ad denetimini `advisory` kipinde çalıştırır.

## Yapay zekâ kapsamı

Kapı, yapay zekâ kapsamını üç türde ölçer: alan, işlev ve sınıf.
`--json` çıktısının `coverage` anahtarı her tür için pay ve paydayı verir.

- `covered` paydır. `total` paydadır.
- Alan, DocType tanımında `description` taşıyorsa kapsanır. Düzen alanları sayılmaz.
- Açık sınıf, işlev ve sınıf yöntemi belge metni taşıyorsa kapsanır. Adı `_` ile başlayanlar ve test modülleri sayılmaz.
- `skipped`, okunamayan dosya sayısıdır. Bu dosyalar kapsanmış sayılmaz.
- `status` değeri `measured`, `partial` ya da `not_run` olur. `partial`, bazı dosyaların atlandığını gösterir. `not_run`, ölçülen birim olmadığını gösterir.

Kapsam çıktısında yalnız sayılar bulunur. Kaynak metni ve açıklama metni çıktıya girmez.
Kapı hiçbir modeli çağırmaz. Kapsam ölçümü kapının çıkış kodunu değiştirmez.

## Yapay zekâ envanteri

Kapı, aynı taramada her işlevi yapay zekâ envanterine bağlar.
Envanter, işlevlerin listesidir. `--json` çıktısının `inventory` anahtarında bulunur.
Özel, iç içe ve asenkron işlevler de envantere girer. Test modülleri girmez.

- `owner` işlevin sahibidir: uygulama, modül ve işlevi içeren kapsam.
- `inputs` her parametrenin adını, türünü ve tür ipucunu verir. Varsayılan değer girmez.
- `output` dönüş türü ipucudur. İpucu yoksa değer `null` olur.
- `purpose` izinli kullanım amacıdır. Değeri `ai_tools` bildirimindeki role göre seçilir.
  `tool_handler`, `tool_preview`, `tool_prepare` ve `tool_registration` değerleri vardır.
  Bildirimde adı geçmeyen işlev `none` alır. Bu işlev kapalıdır.
- `tool` yalnız bildirimdeki araç işlevi için `true` olur.

Envanter hiçbir işlevi araca dönüştürmez. Araç yalnız `ai_tools` kancasıyla açılır.
Tür ipucundaki metin ve sayı sabitleri yalnız tür adıyla yazılır. Belge metni çıktıya girmez.
Metin çıktısı envanterdeki işlev ve araç sayısını `ai_inventory.function` satırında verir.

## Sınıf envanteri

Kapı, aynı taramada her sınıfı `--json` çıktısının `classes` anahtarına yazar. Test modülleri girmez.

- `responsibility` sınıfın sorumluluğudur: belge metni var mı ve açık yöntemlerin adları.
- `inherits` doğrudan üst sınıflardır. Bu kalıtım ilişkisidir.
- `composes` sınıfın içerdiği sınıflardır. Bileşim, `self.part = Part()` ataması ya da sınıf alanı tür ipucudur.
- `ancestors` bütün üst sınıflardır. Kalıtım döngüsü sonsuz tarama üretmez. Her sınıf bir kez ziyaret edilir.
- `depends_on` ilişkili sınıfların modülleridir. Sınıfın kendi modülü girmez.

Belge metni çıktıya girmez. Metin çıktısı sınıf sayısını `ai_inventory.class` satırında verir.

`dev/bin/ai-readiness --list-interfaces` modül arayüzlerini listeler.
İç işlev aktarımları listeye uyarı olarak girer.
Testleri çalıştırmak için `dev/bin/ai-readiness --self-test` kullanın.
Düzeltmeden sonra aynı taramayı yeniden çalıştırın.

- [0010 karar notu](../../docs/kararlar/0010-ai-readiness-gate.md)
- [Arka uç sözleşmeleri](../../docs/sozlesmeler.md)

## Onaylı işlevlerde SecOps incelemesi

Kapı, onaylı bir işlevin dosyasında yapılan değişikliği tek başına yakalayamaz.
Onaylı işlev şu an `press_tr.exchange_rates.update_rate` işlevidir.
Bu işlevin dosyasını değiştiren her PR'ı SecOps inceler.
İnceleme bitmeden PR birleşmez.

## Adlı izin listesi

`dev/ai_readiness/scheduler_allow_list.py` dosyası `scheduler` kuralının tek istisna yeridir.
Liste dosya yolunu ve adı birlikte yazar. Joker ve klasör girdisi yoktur.
Her girdinin yanında nedeni yazılıdır.
Bu dosyayı ya da listedeki bir dosyayı değiştiren her PR'ı SecOps inceler.
