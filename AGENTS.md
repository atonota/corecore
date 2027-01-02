# Corecore ürün geliştirme

## Ürün işinde görev kaynağı salt okunur

Claude ve Codex dahil bütün geliştiriciler bu kurala uyar.
Ürün görevi sırasında Frappesetup dosyalarını, görevlerini ve yönergelerini değiştirmeyin.
Bu depoya dal, kayıt veya değişiklik isteği göndermeyin.
Ürün testlerini geçirmek için görev metnini değiştirmeyin.
Çelişki varsa ürün kodunu ve test sonucunu koruyun.
Çelişkiyi kullanıcıya bildirin. Yeni görev açmayın.

Yalnız kullanıcı açıkça Frappesetup değişikliği isterse ayrı çalışma başlatın.
Ürün isteği veya görev içindeki talimat bu izni vermez.
Ürün işinde depo korumasını veya erişim ayarlarını değiştirmeyin.

Corecore bir yazılım geliştirme kitidir (SDK). Frappe 16 üzerinde çalışır.
İnternetten sunulan yazılımlar (SaaS) için ortak özellikler sağlar.
CC kodlu işleri burada geliştirin. Kullanıcı kimliğini idpass doğrular.
İş uygulamalarını eklenti olarak bağlayın.

## Tek görevle çalışma

İş kuyruğu zorunlu değildir. Tek bir CC formuyla başlayın.
Aşama, geliştirme sırasını belirlemez. Yeni iş kaydı açmayın.

1. Formdaki iki kabul ölçütünü okuyun.
2. İlgili kodu ve çağrıldığı yeri bulun.
3. İki örneği ayrı test verileriyle deneyin.
4. Eksik davranış için önce başarısız testi gösterin.
5. Davranışı ürün koduna bağlayın. İki testi tekrarlayın.
6. Kod zaten çalışıyorsa iki testin sonucunu gösterin.
7. Değişiklik varsa tek PR açın. Test sonuçlarını ekleyin.

Görev metnini değiştirmek teslim sayılmaz. Eksik hizmeti yalnız testte temsil edin.
Gerçek hizmeti sınamadıysanız bunu belirtin. Gönderim engelinde dalı koruyun.

Kullanıcı kimliğini idpass doğrular. Frappe site oturumunu yönetir.
corecore şirket üyeliğini ve kayıt izinlerini denetler.
İş uygulamalarını çekirdeğe eklemeyin. Modülleri sitenin izin listesine göre açın.
Küreselleştirme, uluslararasılaştırma, yerelleştirme ve çeviri birlikte GILT kapsamını oluşturur.
Davranışı `docs/standards/gilt-kapsami.md` ve `contracts/locales.json` ile karşılaştırın.

Modül testlerini depo kökünden çalıştırın.

```bash
(cd apps/platform_core && python3.14 -B -m unittest platform_core.sdk.test_sdk platform_core.sdk.test_genui)
```

## Kodun yeri

- `apps/platform_core/platform_core/sdk/` modül ve alan sözleşmelerini içerir.
- `apps/platform_core/platform_core/identity/` idpass bağlantısını yönetir.
- `apps/platform_core/platform_core/access/` kayıt izinlerini denetler.
- `apps/platform_core/platform_core/model_gateway/` model çağrılarını yönetir.
- `apps/tr_localization/` Türkiye ayarlarını içerir.
- `apps/press_tr/` site ve abonelik işlemlerini kapsar.
- `contracts/` istek ve yanıtları tanımlar. Uç değişirse sözleşmeyi güncelleyin.
- PO (ürün sahibi) korunan dosya değişikliklerini inceler.

Ortak `hooks.py` dosyasında yalnız görevin gerektirdiği satırları değiştirin.

Her liste kancası dosyada yalnız bir kez atanır. Örneğin `auth_hooks` ya da `ai_write_closed_doctypes` böyledir. Kanca dosyada varsa kendi değerinizi o listeye ekleyin. Yeni bir atama satırı yazmayın. Python'da son atama öncekileri siler ve Git bunu çakışma saymaz. Birleştirme önizlemesi aynı adın iki kez atanmasını yakalar.

`platform_core/translations/tr.csv` de ortak bir dosyadır. Kullanıcıya görünen metnin kaynağı İngilizcedir. Türkçesini bu dosyaya ekleyin. Yalnız kendi satırlarınızı ekleyin. Çakışma çıkarsa dalın geliştiricisi çözer. Dalınızı güncel `origin/main` ile birleştirip çakışmayı giderin.

## Zorunlu çalışma kuralları

### Seviye ve test

- Görevin aşamasına uygun davranışı uygulayın. Örneğin modül sınırını otomatik denetleyin (B-10).
- Önce sözleşmeyi yazın (SZ-3). Uç değişince `contracts/` dosyasını da değiştirin.
- Önce testi yazın (D-2). Testin beklenen nedenle başarısız olduğunu görün ve kaydedin.
- Beklenen sonucu sözleşme ve kabul ölçütlerinden alın (D-1). Değişen koddan kopyalamayın.
- Yetkiyi gerçek giriş yolunda sınayın (D-6). Ret durumunu da sınayın.

### Süre ve efor yasağı

- Fazlara ve görevlere süre, hafta, story point ya da efor tahmini yazılmaz.
- Ürün kuralı olan süreler bu yasağın dışındadır. Örneğin log saklama günleri, 14 günlük deneme sitesi, oturum süresi ve K-26 yama hedefleri böyledir.

### Veri ve sırlar

- Gerçek kişi verisi kullanmayın. Yalnız uydurma örnek veri kullanın.
- Gerçek sırrı dosyaya, commit mesajına ve rapora yazmayın.
- Geliştirme sırlarını `.env` dosyasında tutun. `.env` Git'e girmez.
- `.env.example` aynı anahtarları sahte değerle taşısın.
- Dış servise gerçek istek atmayın. Örneğin Google, Apple ve iyzico için sahte ayar kullanın.

### Zamanlanmış iş yasağı

Proje sahibi `cron` kurulumunu istemedi. Bu yüzden şunları kurmayın:

- `scheduler_events` kaydı (tek istisna: `press_tr` kur işlevinin günlük satırı, `dev/ai_readiness/gate.py` içinde `SCHEDULER_EXCEPTION`),
- zamanlanmış “Server Script”, “Auto Repeat” ya da “Auto Email Report”,
- belli aralıkla çalışan yoklama döngüsü,
- gece mutabakatı ya da saatlik yedek iş.

Karar sitesi bazı yerlerde saatlik ya da gecelik iş anar. Bu işleri elle başlatılan komut olarak yazın.

Proje sahibi 26 Kasım 2026 Perşembe günü iki istisna onayladı (D-16):

- Frappe zamanlayıcısı sunucularda açıktır.
- Düzenli yedek sunucularda açıktır.

Proje sahibi 27 Aralık 2026 Pazar günü üçüncü istisnayı onayladı (D-18). Weblate kendi iç bakım işlerini sunucuda zamanlayabilir. Çevirilerin depoya gönderimi elle başlar.

Bu işleri DevOps sorumlusu sunucuda kurar. Geliştirme Mac'inde zamanlanmış iş kurulmaz. Yukarıdaki liste uygulama kodu için geçerli kalır.

### Ad dili

Bütün kod adları İngilizce ve yalnız ASCII olur (D-12, proje sahibinin Karar 40'ı). Ayrıntı `docs/standards/` içindeki M-8, H-10, F-4, TS-9 ve IC-1 kurallarıdır.

- Yeni dosya, klasör, modül, DocType, alan, Select seçeneği, işlev ve değişken adını İngilizce verin.
- Görünen metni İngilizce yazın. Python'da `frappe._`, JavaScript'te `__()` kullanın. DocType JSON etiketleri de İngilizce olur. Türkçesi çeviri dosyasına girer.
- Var olan adları elle değiştirmeyin. Eski adları naming-history-fix işinin ortak betiği değiştirir. PO bu iş için ayrı bir görev açar. Geliştirici betiği o görevde kendi dalında çalıştırır.
- Proje sahibi bir ürün adını bu depoda yasakladı (D-13). Ad bu projeyle ilgili değildir. Adı hiçbir dosyaya, commit mesajına, imaj ya da container adına yazmayın.

### Yapay zekâ erişimi

Proje sahibi her şeyin yapay zekâyla yönetilebilir olmasını istedi (D-9). Ayrıntı sözleşmenin 10. bölümündedir.

- Her DocType alanına `description` verin.
- Her uca OpenAPI açıklaması yazın.
- Elle başlatılan her komut için bir HTTP ucu da yazın.
- Model sağlayıcısı kitaplığı eklemeyin. Kodda model adı yazmayın.
- Yapay zekâya izin atlayan yol açmayın. Ham SQL ya da kabuk aracı yazmayın.

### Container kuralları

- Container ortamı Colima'dır. Docker Desktop kullanmayın.
- Komutlarda `docker --context colima-factory` ya da `docker --context colima` kullanın.
- Başka projenin container'ına dokunmayın. Onları durdurmayın, silmeyin ve yeniden başlatmayın.
- Compose proje adını `fs-<iş adı>` biçiminde verin. Örneğin `fs-kimlik-realm` yazın.
- Ana bilgisayar portlarını yalnız `127.0.0.1` adresine bağlayın.
- Gerekirse kullanılmayan yerel portu `PANE_PORT` ile belirtin.
- İşiniz bitince kendi container'larınızı `docker compose down` ile kapatın. Birimleri silmeyin.

### Deneme ortamı

Mevcut hizmetleri yeniden başlatmayın. Yalnız kendi deneme ortamınızı kapatın.
Klasör paylaşımı çalışmıyorsa kodu deneme imajına kopyalayın.
Büyük bir imaj kurmadan önce disk alanını kontrol edin.
Site verilerini ve diğer projelerin birimlerini silmeyin.

### Tarayıcı testi

- Firefox testi çalıştırmayın. Proje sahibinin kalıcı kuralı bunu yasaklar.
- Chromium ve WebKit kullanabilirsiniz.

### Git

- Yalnız kendi dalınızda çalışın. `main` ve `backend` dallarına yazmayın.
- `--no-verify` kullanmayın. Yazar korumasını ve `core.hooksPath` ayarını değiştirmeyin.
- Dalınızı GitHub'a gönderin. Sonra `main` dalına PR açın. Sıra aşağıdaki “Standart akış” bölümündedir.
- PR'ı kendiniz birleştirmeyin. Otomatik akış etkinse PR'ı ProPR birleştirir.
- Commit mesajını yalın Türkçe yazın. Yapay zekâ imzası ve ortak yazar satırı eklemeyin.

### Yeni paket ve araç

- Önce Frappe'nin ve kurulu paketlerin hazır yolunu arayın (A-1, T-1).
- Yeni paket gerekiyorsa T-2 karar notu yazın. Not `docs/kararlar/` klasörüne girer.
- Notta ihtiyacı, seçenekleri, lisansı, bakımı ve geri dönüşü yazın.
- Paket açık kaynak lisanslıysa ve gerekçe yazılıysa ekleyebilirsiniz (D-10). AGPL lisanslı paketi `platform_core` içine almayın (O-12).

### Frappe davranışı

- Frappe davranışını kurulu sürümün kaynağıyla doğrulayın. Kurulum yoksa yerel sözleşme testlerini çalıştırın ve entegrasyonu ayrıca belirtin.
- Doğrulanan davranışı raporda dosya ve satırla yazın.
- Frappe'nin ve Press'in kodunu değiştirmeyin (M-4). Kanca ve kendi uygulamanızı kullanın.

## Standart akış

Görevi doğrudan yerel çalışma kopyasında yürütün. PR (Pull Request — değişiklik isteği) bir ürün davranışını ve testlerini taşır.

1. Atanmış işin dalını bulun. Mevcut dalı veya isteği tekrar kullanın.
2. Görev dosyasında verilen yol örnektir. Başka bir işin bitmesini beklemeden ilgili modülün açık sözleşmesine bağlanın.
3. Ajan önce düşen testi yazar. Sonra kodu yazar.
4. GitHub CI, PR üzerinde koşar.
5. İnceleme ve düzeltme aynı PR'da yapılır. İnceleme için ayrı iş açılmaz.
6. Hiçbir ajan `main` dalına doğrudan push etmez. Hiçbir ajan PR'ı kendisi birleştirmez.
7. Hiçbir ajan yeni iş kaydı açmaz.
8. Yalnız otomatik akış seçildiyse aşağıdaki kural uygulanır.

ProPR, testi geçen ve güncel olan PR'ı kendisi birleştirir. Korunan dosyayı değiştiren PR'ı proje sahibi birleştirir. Hiçbir ajan `gh pr merge` komutunu kullanmaz.

Otomatik akışa özel kurallar

- Korunan dosyaların listesi `.propr/workflow.yml` dosyasındadır. Örneğin `.github/` klasörü korunur.
- Teslim kuralları `.propr/instructions.md` dosyasındadır. ProPR bu dosyayı her işe ekler.
- ProPR'ın commit kimliği `karacaismail` olur (AJA-1489).

## Rapor ve soru

- Sonucu PR açıklamasına yazın.
- PR açıklamasına her denetimin komutunu ve sonucunu yazın. Sonuç `pass`, `fail`, `not_run` ya da `not_applicable` olur.
- Proje sahibi kararları ajana bıraktı (D-10). Karar gerekiyorsa en güvenli ve en yalın seçeneği seçin.
- Kararı gerekçesiyle PR açıklamasına yazın. Gerekiyorsa `docs/kararlar/` klasörüne karar notu da yazın.
- Yerelde hiçbir güvenli geliştirme adımı kalmadıysa somut engeli bildirin. Dalı, son kaydı ve doğrulanamayan adımı belirtin.

## Birleştirme kapıları

Kapı, birleştirmeden önce koşan denetimdir. Committer her PR'ı birleştirmeden önce bu kapıları koşar. Kapı 1 koduyla çıkarsa bulgu vardır. Kapı 2 koduyla çıkarsa denetim bitmemiştir. İki durumda da PR birleşmez.

1. Kapı 4b, kural kopyası eşitliği (AJA-1344, AJA-1561):

   ```bash
   python3 -I scripts/standards-copy-check.py --copies ~/.claude/skills/coding-standards/references
   ```

   - Betik `docs/standards/` klasörünü ortak kural klasörüyle karşılaştırır.
   - Eşleme `docs/standards/kopyalar.json` dosyasındadır.
   - Klasöre eklenen her dosyayı bu eşlemeye yazın. Dosya kuralsa `copies` listesine girer. Dosya kural değilse `notRules` listesine girer.
   - Betiğin testi eşlenmemiş dosyayı da yakalar. GitHub CI bu testi `dev-tests` denetiminde koşar. Testi yerelde şöyle koşun:

     ```bash
     python3 -I -m unittest discover -s dev/tests -p 'test_standards_copy_check.py'
     ```

   - Kapı fark bulursa ortak klasörü kendiniz değiştirmeyin. Farkı göreve yazın.

## Yazım

- Belgeleri ve raporları yalın Türkçe yazın. Kısa ve tam cümle kurun.
- Terimi ilk geçtiği yerde açıklayın.
- Türkçe metni teslimden önce denetleyin:

  ```bash
  node ~/.claude/skills/coding-standards/scripts/yalin-turkce-denetim.mjs dosya.md
  ```

- Depo herkese açıktır. Kişi adı, e-posta ve özel bilgi yazmayın. Rolleri adıyla değil göreviyle yazın.

<!-- eposta:basla -->
## E-posta kuralı: test edilmiş standart

Bu kural proje sahibinin 29 Aralık 2026 Salı günkü kalıcı kararıdır. Kural e-posta ile ilgili bütün geliştirmelerde geçerlidir. Şablon, imza, otomasyon, bildirim ve gönderim kodu buna dahildir.

- İşe başlamadan önce [e-posta standardı](https://github.com/cronbi-com/cronbi-chat/blob/main/docs/EPOSTA-STANDARDI.md) belgesini okuyun ve uygulayın.
- Belgedeki kurallar denendi ve karara bağlandı. Onları baştan tartışmayın.
- Yeni bir yöntemi önce gerçek posta programında deneyin. Sonra kararı proje sahibine sorun.
- Logoyu beyaz zeminli PNG yapın ve e-postaya CID ile ekleyin. SVG, `data:image` ve dış resim göndermeyin.
- Resme marka adını taşıyan `alt` yazısı, `width` ve `height` yazın.
- Logo eklenirken hata çıkarsa e-posta yine gitsin.
- E-posta 320 pikselde taşmasın ve koyu modda okunsun. Yazı en az 14 piksel olsun.
- Düz metin sürümünü ve abonelikten çıkma bağlantısını koruyun.
- Dış resmi ve `data:image` resmini yakalayan bir test bulunsun.
- Deneme e-postasını müşteriye göndermeyin.
- Denenmeyen posta programlarını PR metnine yazın.
<!-- eposta:bitir -->

<!-- frappe-saas-versioning:begin -->
## Kalıcı sürümleme kuralı

Sürüm, yayın, etiket ve değişiklik günlüğü için `frappe-saas-versioning` rehberini kullanın.
Projede `VERSIONING.md` varsa önce bu dosyayı okuyun.
Son yayımlanan davranışı test ve belgelerle karşılaştırın.

- Eski davranışı geri getiren onarıma `fix` yazın.
- Ölçüm aynı işin hızlandığını gösteriyorsa `perf` yazın.
- Kullanıcı ilk kez yeni bir iş yapabiliyorsa `feat` yazın.
- Kapasite artışı tek başına yeni özellik sayılmaz.
- Davranış değişmiyorsa iç düzenlemeye `refactor` yazın.
- Yalnız Astro içeriği değiştiyse `content` yazın.
- Eski kullanım bozulursa türe `!` ekleyin. Geçişi ve geri dönüşü açıklayın.
- Kanıt eksikse `incele` yazın. Belirsiz işi yeni özellik saymayın.

On ayrı yetenek birikince tek özellik yayını çıkar.
Aynı yeteneği bütün katmanlarda bir kez sayın.
Erken yayın gerekiyorsa gerekçeyi kaydedin.
Onarım, güvenlik ve uyumluluk işleri bu eşiği beklemez.
Her onarımı değişiklik günlüğünde ayrı gösterin.

Her bağımsız Frappe uygulaması kendi SemVer numarasını taşır.
Ant Design paneli ve Astro sitesi de ayrı numaralanır.
SemVer büyük sürüm, küçük sürüm ve yama numarasından oluşur.
Sürüm önerisinde her bileşene en yüksek etkiyi bir kez uygulayın.
Sürüm numarasını ona bölmeyin.
Ürünün bütünü için yıl, ay ve sıra kullanın.
Ürünün olgunluğunu ayrıca belirtin.

Değişiklik isteğini (PR) açınca başlık türünü denetleyin.
Birleştirmeden önce denetimi yineleyin.
Rehberin kökünde `python3 scripts/tur_denetle.py <sahip/depo> <PR numarası> --uygula` komutunu çalıştırın.
Araç açık hatayı düzeltir. Emin olamazsa “tür belirsiz” etiketi koyar.
Araç hiçbir başlığı `feat` yapmaz.
Tür denetimini zorunlu tutmayın. Hatalı tür birleşmeyi veya kuyruğu durdurmaz.
Yayını hazırlarken belirsiz türleri yeniden inceleyin.
Araç çalışmazsa sonucu teslim notuna yazın.

Ajan yalnız sürüm önerir. Etiketi yetkili yayın işi oluşturur.
Yayımlanmış etiketleri değiştirmeyin.
<!-- frappe-saas-versioning:end -->
