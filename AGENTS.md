# Corecore ürün geliştirme

Bu depo Frappe 16 üzerinde çalışan SaaS (Software as a Service — hizmet olarak yazılım) SDK (Software Development Kit — yazılım geliştirme kiti) kodunu içerir. CC kimlikli iş burada uygulanır. Kimlik sağlayıcısı ayrı idpass ürünüdür. İş uygulamaları eklentiyle bağlanır.

## Çalışma sırası

1. Verilen tek görevin iki kabul ölçütünü okuyun. İlgili kodu, çağrı noktasını ve yakın testi bulun. Eski görev takibi, karar sitesi ve başka depolar ön koşul değildir.
2. Gerekli sözleşme için docs/contracts.md ve ilgili docs/standards dosyasını kullanın. Eski proje kaydı geçmiş kararları açıklar. Güncel ürün talebi kapsamı belirler.
3. Eksik davranış için önce başarısız test yazın. Ürün davranışını erişilebilir bir uygulama yolunda gerçekleştirin. Olumlu ve olumsuz testi çalıştırın. Yalnız plan, belge, yorum, durum ya da örnek veri değişikliği teslim sayılmaz.
4. İki davranış zaten varsa uygulama yolunu ve çalıştırılan iki testi gösterin. Benzer dosya veya görev başlığı yeterli kanıt değildir.
5. Eksik dış servisi yalnız testte temsil edin. Gerçek bağlantı testini ayrı bildirin. Uzak yazma, yayın ve onay eksikliği yerelde kod geliştirmeyi durdurmaz. Değişiklikleri koruyun.

## Klasörler ve sahipleri

Aşağıdaki liste yön bulmak içindir. Bir davranış için gerekli sınıfı, çağıranı, sözleşmeyi ve testini aynı değişiklikte güncelleyin. Korumalı dosya incelemesi ve yetki sınırları geçerlidir. Ortak dosyalarda diğer değişiklikleri koruyun.

| Klasör | İçerik | Sahip iş |
| --- | --- | --- |
| `dev/` | Geliştirme ortamı, betikler, ortak compose dosyası | dev-ortam |
| `dev/compose.keycloak.yaml` | Keycloak ve onun veritabanı | kimlik-realm |
| `dev/compose.press.yaml` | Press bench'i | press-tr |
| `apps/platform_core/` iskeleti | `hooks.py`, `pyproject.toml`, `modules.txt` | dev-ortam |
| `apps/platform_core/platform_core/identity/` | Giriş, çıkış, kimlik bağı, servis belirteci | platform-core-kimlik |
| `platform_core/api/__init__.py`, `api/auth.py`, `api/identity.py` | Kimlik uçları | platform-core-kimlik |
| `apps/platform_core/platform_core/shell/` | Açılış verisi ve DocType tanımı | platform-core-kabuk |
| `platform_core/api/shell.py`, `api/meta.py`, `www/panel.*` | Kabuk uçları ve `/panel` sayfası | platform-core-kabuk |
| `apps/platform_core/platform_core/ai/` | Yapay zekâ erişim katmanı | platform-core-yz |
| `apps/platform_core/platform_core/model_gateway/`, `api/model.py` | Sağlayıcı kaydı ve model geçidi | platform-core-gecit |
| `apps/press_tr/` | Press'in Türkiye uygulaması | press-tr |
| `identity/keycloak/realm/` | Realm tanımı | kimlik-realm |
| `identity/keycloak/themes/identity/` | idp pass giriş teması | kimlik-tema |
| `identity/identity_sync/` | Kullanıcı eşitleme servisi | identity-sync |
| `libs/oidc_verify/` | Ortak belirteç doğrulama kitaplığı | kimlik-realm |
| `apps/platform_core/platform_core/access/`, `api/access.py` | Erişim kuralı motoru | erisim-kurali |
| `dev/guvenlik/`, `dev/bin/guvenlik-denetimi`, `dev/security/`, `dev/bin/security-full`, `dev/bin/dast-scan`, `dev/bin/release-report`, `dev/bin/security-scorecard` | Güvenlik kapısı ve elle başlatılan taramalar | security-tooling |
| `apps/platform_core/platform_core/mobile/`, `api/mobile.py` | Telefon eşitlemesinin sunucu tarafı | platform-core-mobil |
| `e2e/` | Uçtan uca entegrasyon testleri | integration-e2e |
| `dev/naming/` | Geçmiş adların düzeltilmesi | naming-history-fix |
| `dev/ai_readiness/`, `dev/bin/ai-readiness` | Yapay zekâ uygunluk kapısı | ai-readiness-gate |
| `contracts/` | Uçların OpenAPI sözleşmeleri | Her uç kendi sahibinde |
| `docs/`, `AGENTS.md`, `PROJE-KAYDI.md` | Talimat, kayıt ve sözleşme | PO (ürün sahibi), değişiklik PR ile girer |

`hooks.py` ortak bir dosyadır. Yalnız kendi işinizin satırlarını ekleyin. Var olan satırları değiştirmeyin.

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

- Fazlara ve görevlere süre, hafta, story point ya da efor tahmini yazılmaz. Sıra yalnız bağımlılıkla anlatılır. Deponun kökündeki `tests/consistency.spec.ts` site dosyalarını denetler.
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

Bu iki işi DevOps sorumlusu sunucuda kurar. Geliştirme Mac'inde zamanlanmış iş kurulmaz. Yukarıdaki liste uygulama kodu için geçerli kalır.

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
- Komutlarda `docker --context colima-factory` ya da `docker --context colima` kullanın. Hangisinin kullanılacağı “Disk dar” maddesindedir.
- Başka projenin container'ına dokunmayın. Onları durdurmayın, silmeyin ve yeniden başlatmayın.
- Compose proje adını `fs-<iş adı>` biçiminde verin. Örneğin `fs-kimlik-realm` yazın.
- Ana bilgisayar portlarını yalnız `127.0.0.1` adresine bağlayın.
- Port tabanını `PANE_PORT` değişkeninden alın. Her Pane'in kendi 10 portluk aralığı vardır.
- İşiniz bitince kendi container'larınızı `docker compose down` ile kapatın. Birimleri silmeyin.

### Bilinen ortam sorunları

kimlik-realm işi 22 Kasım 2026 Pazar günü bu sorunları buldu. Çözümler öteki projelere dokunmaz.

1. **Klasör bağlama çalışmaz.** Bu not proje sahibinin Mac'indeki yerel `factory` profilini anlatır. Bu profil yalnız bir klasörü görür. O klasör depo klasörü değildir. Depo klasörünü bağlarsanız container'da boş klasör görünür. Kendi bilgisayarınızda bağlı klasörleri profil ayarı gösterir. Ayar `~/.colima/<profil>/colima.yaml` dosyasının `mounts` bölümündedir. Kodu imaja `COPY` ile koyun ya da `docker cp` ile kopyalayın. Örnek: `backend/identity/keycloak/Dockerfile`.
2. **Yeni portlar bilgisayara açılmaz.** Profilin port yönlendirmesi bozuk. Portu bilgisayara ayrı bir ssh tüneliyle taşıyın. Örnek: `backend/identity/keycloak/bin/kc-dev.sh tunel`.
3. **`docker pull` hata verebilir.** Docker ayarındaki şifre yardımcısı eksik. İmajı boş bir `DOCKER_CONFIG` klasörüyle çekin. Kullanıcının Docker ayarını değiştirmeyin.
4. **Disk dar.** `colima-factory` profilinin Docker diski 22 Kasım 2026 Pazar günü %99 doldu. Kullanılmayan derleme önbelleği silindi. Boş yer yaklaşık 8 GB'tır.
   - Büyük imaj kurmadan önce `colima ssh -p factory -- df -h /var/lib/docker` ile boş yeri ölçün.
   - Frappe için yeni temel imaj üretmeyin. `frappe/erpnext:v16.55.0` ve `press-local-bench:latest` imajlarını temel alın.
   - Kendi eski `fs-*` imajlarınızı ve derleme önbelleğinizi silin. Başka projenin imajına dokunmayın.
   - Boş yer 5 GB'ın altına inerse raporlayın. Gerekirse `colima` profili kullanılır. O profilde 64 GB boş disk ama 8 GB bellek var.
   - 22 Kasım 2026 Pazar günü orkestratör ölü imaj ve birimleri sildi. Boş yer 5,7 GB oldu.
   - Aynı gün boş yer 2,3 GB'a düştü. Orkestratör geçici birimleri ve kullanılmayan önbelleği sildi. Boş yer 4,2 GB oldu. Geçici site için rastgele adlı birim açmayın. Bir deneme bitince kendi geçici birimini silin.
   - Aynı gün saat 10:15'te boş yer 718 MB'a düştü. Disk öteki projelerle ortaktır. Dolarsa öteki projelerin container'ları da bozulur.
   - Aynı gün proje sahibi `factory` profilindeki eski uygulamaları sildi. Boş yer 61 GB oldu. Derleme önbelleği de boşaldı. İlk derleme bu yüzden uzun sürer.
   - `colima-factory` profilinde yeniden imaj derleyebilir ve site açabilirsiniz. Önce boş yeri ölçün. Boş yer 10 GB'ın altına inerse yeni ortamı `colima` profilinde açın.
   - Port başına ayrı imaj etiketi biriktirmeyin. Örneğin `fs-kiraci-dev:3820` gibi etiketler birikiyordu. İşiniz bitince kendi etiketinizi silin.
   - `colima` (default) profilinde 57 GB boş disk ve yaklaşık 5 GB boş bellek var. `frappe/erpnext:v16.55.0` imajı orada da var.
   - Profili `FS_COLIMA_PROFILE=default` değişkeni seçer. `dev/bin/compose` ve `dev/bin/tunnel` bu değişkeni okur. Kendi betiğinizde `docker --context colima` kullanın.
   - `colima` profilinde başlatmadan önce `colima ssh -- free -g` ile en az 2 GB boş bellek ölçün. Bellek yoksa bekleyin ve başka bölümü yapın.
   - Bir deneme bitince kendi geçici sitesini ve birimlerini silin. Bir işin en çok bir sitesi açık kalır.
   - Her `up` imajı yeniden derlemesin. İmaj varsa yeniden kullanın.
   - Press gereken ağır ortamı `colima` profilinde açın. Önce `colima ssh -- free -g` ile en az 3 GB boş bellek ölçün.
5. **Colima'yı yeniden başlatmayın.** Kalıcı çözüm `colima restart factory` ister. Bu komut başka projelerin container'larını yeniden başlatır.


### Tarayıcı testi

- Firefox testi çalıştırmayın. Proje sahibinin kalıcı kuralı bunu yasaklar.
- Chromium ve WebKit kullanabilirsiniz.

### Git

- Yalnız kendi dalınızda çalışın. `main` ve `backend` dallarına yazmayın.
- Pane panelinde commit için şu biçimi kullanın:

  ```bash
  env -u GIT_COMMITTER_NAME -u GIT_COMMITTER_EMAIL git commit -m "mesaj"
  ```

- `--no-verify` kullanmayın. Yazar korumasını ve `core.hooksPath` ayarını değiştirmeyin.
- Dalınızı GitHub'a gönderin. Sonra `main` dalına PR açın. Sıra aşağıdaki “Standart akış” bölümündedir.
- PR'ı kendiniz birleştirmeyin. PR'ı ProPR birleştirir.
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

Görev bağımsız olarak Claude, Temporal veya ProPR ile yürütülebilir. PR (Pull Request — değişiklik isteği) bir ürün davranışını ve testlerini taşır.

1. Atanmış işin dalını bulun. Mevcut dalı veya isteği tekrar kullanın.
2. Görev dosyasında verilen yol örnektir. Başka bir işin bitmesini beklemeden ilgili modülün açık sözleşmesine bağlanın.
3. Ajan önce düşen testi yazar. Sonra kodu yazar.
4. GitHub CI, PR üzerinde koşar.
5. İnceleme ve düzeltme aynı PR'da yapılır. İnceleme için ayrı iş açılmaz.
6. Hiçbir ajan `main` dalına doğrudan push etmez. Hiçbir ajan PR'ı kendisi birleştirmez.
7. Hiçbir ajan yeni iş kaydı açmaz.
8. ProPR, testi geçen ve güncel olan PR'ı kendisi birleştirir. Korunan dosyayı değiştiren PR'ı proje sahibi birleştirir. Hiçbir ajan `gh pr merge` komutunu kullanmaz.

ProPR için şu kurallar da geçerlidir:

- Korunan dosyaların listesi `.propr/workflow.yml` dosyasındadır. Örneğin `.github/` klasörü korunur.
- Teslim kuralları `.propr/instructions.md` dosyasındadır. ProPR bu dosyayı her işe ekler.
- ProPR'ın commit kimliği `karacaismail` olur (AJA-1489).

## Rapor ve soru

- Sonucu PR açıklamasına yazın.
- PR açıklamasına her denetimin komutunu ve sonucunu yazın. Sonuç `pass`, `fail`, `not_run` ya da `not_applicable` olur.
- Proje sahibi kararları ajana bıraktı (D-10). Karar gerekiyorsa en güvenli ve en yalın seçeneği seçin.
- Kararı gerekçesiyle PR açıklamasına yazın. Gerekiyorsa `docs/kararlar/` klasörüne karar notu da yazın.
- Yerelde hiçbir güvenli geliştirme adımı kalmadıysa somut engeli bildirin. Engelin biçimi `.propr/instructions.md` dosyasındadır.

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
