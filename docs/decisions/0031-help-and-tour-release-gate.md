# Karar notu 0031. yardım ve tur için yayın kapısı

Karar tarihi 22 Aralık 2026 Salı günüdür. Bu karar G-141 kalemi içindir. Kaynak iş AJA-2490 kaydıdır.

Proje sahibi kararları ajana bıraktı (D-10). Ajan en güvenli ve en yalın seçeneği seçti. Proje sahibi kararı değiştirebilir.

## Sorun

Satılan her uygulama kendi yardımını ve turunu getirmelidir. Yayın kapısı bunu denetler. Yayın kapısı, yayından önce koşan ve eksikte duran denetimdir.

Tur içeriği ön yüzdedir. Sunucu yalnız tur ilerlemesini saklar (G-139). Bu yüzden bir uygulamanın başlangıç turunu sunucuda bildirme biçimi yoktu.

## Kararlar

1. Uygulama başlangıç turunu kendi `hooks.py` dosyasında bildirir. Kancanın adı `start_tours` olur. Değer, tur kimliklerinin listesidir.
   - Örneğin şöyle yazılır: `start_tours = ["hrms_tr.getting-started"]`.
   - Tur kimliği G-139 kimlik kuralına uyar. Kimlik uygulamanın adıyla ve bir noktayla başlar.
   - Ön yüz aynı kimlikle turu açar. İlerleme `PLT Tour Progress` kaydına aynı kimlikle yazılır.
2. Uygulama yardım konularını `fixtures/` klasöründe getirir. Kayıt türü `PLT Help Topic` olur.
   - Konu yayımlanmış olmalıdır. Konu uygulama katmanında olmalıdır.
   - Konu bu uygulamaya ait olmalıdır. Konu belge türünün bir alanını anlatmalıdır.
   - Bu koşullar sağlanırsa belge türü kapsanmış sayılır.
   - Alt tablolar kendi konusunu istemez. G-138 kapsama raporu da alt tabloları saymaz.
3. Keşif kuralları G-140 kuralıdır. Kanca adı `discovery_rules` olur. Kapı kuralları G-140'ın kendi denetimiyle sınar.
   - Bozuk kural yayını durdurur.
   - Kuralın hiç olmaması yalnız uyarıdır. Kabul ölçütü yalnız yardım ve tur eksikliğinde durmayı ister.
4. Kapı `hooks.py` dosyasını çalıştırmaz. Dosyayı yalnız okur. Bu yüzden kanca değerleri düz liste olmalıdır. Kodla kurulan değer yayını durdurur.
5. Kapı `dev/content_gate.py` betiğidir. Site gerekmez. Betik `dev-tests` CI denetiminde koşar.
6. Yayın listesi `dev/content_gate.json` dosyasındadır. Listedeki her uygulama kapıyı geçmelidir. Liste bugün boştur.
   - Bugün hiçbir uygulama yardım konusu ve başlangıç turu getirmiyor. Liste dolu olsaydı ana dalın CI denetimi düşerdi.
   - Bir uygulamanın içeriği hazır olunca o uygulamanın işi uygulamayı listeye ekler.
   - Örneğin `hrms_tr` uygulamasının klasörü başka bir hattındır. Bu PR o klasöre dokunmaz.

## D-9 istisnası

D-9 kuralı, elle başlatılan her komut için bir HTTP ucu ister. Bu kapı için yeni uç yazılmadı.

- Kapı sitedeki veriyi okumaz. Kapı depodaki kaynak dosyaları okur.
- Sitedeki yardım kapsamını G-138 ucu zaten verir. Ucun adı `platform_core.api.help.get_help_coverage` olur.

## Frappe davranışı

Frappe `fixtures/` klasöründeki her `.json` dosyasını yükler. Bu davranış `frappe/utils/fixtures.py` dosyasının 32. ile 41. satırları arasındadır. Satırlar bir Frappe kaynak kopyasında okundu. Kopyanın sürümü 17.0.0-dev idi. Davranış Frappe 16.x kurulumunda container içinde doğrulanmadı.
