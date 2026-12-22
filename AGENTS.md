# Backend ajan talimatları

Bu klasör platformun sunucu kodunu tutar. Deponun kökündeki `AGENTS.md` karar sitesini anlatır. Backend işinde önce bu dosyayı uygulayın.

## Okuma sırası

1. Bu dosyayı okuyun.
2. [Proje kaydını](PROJE-KAYDI.md) okuyun. Seviye MVP'dir.
3. [Sözleşmeleri](docs/sozlesmeler.md) okuyun. Bileşenler bu adlarla konuşur.
4. Kod standartlarını okuyun. Standartlar `docs/standards/` klasöründedir.
   - Bu dosyalar proje sahibinin son kararıdır (D-15). Yalnız Frappe 16.x kullanın. Dosyalardaki Frappe 15 notlarını uygulamayın. Frappe 16'nın hazır özelliklerini tercih edin.
   - Telefon eşitlemesi ve giriş işinde `mobile.md` dosyasını da okuyun.
   - Python kodunda `frappe-python-standartlari.md` dosyasını uygulayın.
   - Öteki dosyalarda `frappe-python-disi-standartlari.md` dosyasını uygulayın.
   - Giriş temasında `headless-frontend-standartlari.md` dosyasının güvenlik ve erişilebilirlik kurallarını da uygulayın.
5. Karar sitesinin ilgili sayfasını okuyun. Sayfalar `src/content/docs/` klasöründedir.
   - Keycloak için `rail-4-keycloak.md` dosyasını okuyun.
   - Press için `rail-1-press.md` dosyasını okuyun.
   - Kiracı sitesi için `rail-2-gelistirme.md` ve `rail-2-yapilandirma.md` dosyalarını okuyun.
   - Yapay zekâ için `rail-5-ai.md` ve `ai-*.md` dosyalarını okuyun. `ai-bakis.md` dosyası özet kararları verir.

Karar sitesi proje kaydıyla çelişebilir. Bu durumda proje kaydını uygulayın. Çelişkiyi raporunuza yazın.

## Klasörler ve sahipleri

Her klasörün tek sahibi vardır. Başka işin klasörünü değiştirmeyin. Değişiklik gerekirse raporunuzda isteyin.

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
| `apps/hrms_tr/`, `dev/hrms/` | HRMS TR uygulaması ve ilk dikey dilim | ilk-dikey-dilim |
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

- Seviye MVP'dir. MVP kurallarını uygulayın. Örneğin modül sınırını otomatik denetleyin (B-10).
- Önce sözleşmeyi yazın (SZ-3). Uç değişince `contracts/` dosyasını da değiştirin.
- Önce testi yazın (D-2). Testin beklenen nedenle başarısız olduğunu görün ve kaydedin.
- Beklenen sonucu sözleşmeden ya da karar sitesinden alın (D-1). Değişen koddan kopyalamayın.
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
- İK uygulamasının teknik adı `hrms_tr` olur. Görünen adı “HRMS TR” olur. Yapay zekâ uygunluk kapısı yasaklı adı yakalar.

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

### Alt ajanlar

Proje sahibi çok sayıda paralel ajan istedi. Bu yüzden alt ajan kullanabilirsiniz. Alt ajan, sizin başlattığınız yardımcı ajandır.

- Birbirine bağlı olmayan işleri alt ajanlara bölün. Örneğin araştırma, test yazma ve bağımsız inceleme böyledir.
- İki alt ajana aynı dosyayı yazdırmayın.
- Alt ajanın sonucunu kendiniz doğrulayın. Testleri kendiniz çalıştırın.
- Alt ajan da bu dosyadaki kurallara uyar.
- Alt ajan sizin hesabınızın kullanım hakkını harcar. Gereksiz alt ajan açmayın.

### Yeni paket ve araç

- Önce Frappe'nin ve kurulu paketlerin hazır yolunu arayın (A-1, T-1).
- Yeni paket gerekiyorsa T-2 karar notu yazın. Not `docs/kararlar/` klasörüne girer.
- Notta ihtiyacı, seçenekleri, lisansı, bakımı ve geri dönüşü yazın.
- Paket açık kaynak lisanslıysa ve gerekçe yazılıysa ekleyebilirsiniz (D-10). AGPL lisanslı paketi `platform_core` içine almayın (O-12).

### Frappe davranışı

- Frappe ile ilgili her iddiayı kaynak kodda doğrulayın. Kaynağı container içindeki kurulumdan okuyun.
- Doğrulanan davranışı raporda dosya ve satırla yazın.
- Frappe'nin ve Press'in kodunu değiştirmeyin (M-4). Kanca ve kendi uygulamanızı kullanın.

## Standart akış

Bu akış proje sahibinin 11 Aralık 2026 Cuma günkü kararıdır. İşler ProPR'da yürür. ProPR işi başlatan, PR'ı açan ve inceleyen araçtır. PR, `main` dalına açılan birleştirme isteğidir.

Her geliştirme işi şu sırayla yürür:

1. İşin kaynağı gereksinim kalemidir. ProPR planı her kalemi tek bir iş olarak verir.
2. İşler dört hatta yürür. Her hat aynı anda tek PR yürütür.
3. Ajan önce düşen testi yazar. Sonra kodu yazar.
4. GitHub CI, PR üzerinde koşar.
5. İnceleme ve düzeltme aynı PR'da yapılır. İnceleme için ayrı iş açılmaz.
6. Hiçbir ajan `main` dalına doğrudan push etmez. Hiçbir ajan PR'ı kendisi birleştirmez.
7. Hiçbir ajan yeni iş kaydı açmaz.
8. ProPR, testi geçen ve güncel olan PR'ı kendisi birleştirir. Korunan dosyayı değiştiren PR'ı proje sahibi birleştirir. Hiçbir ajan `gh pr merge` komutunu kullanmaz.

ProPR için şu kurallar da geçerlidir:

- Korunan dosyaların listesi `.propr/workflow.yml` dosyasındadır. Örneğin `.github/` klasörü korunur.
- Ayrıntılı hat kuralları `.propr/instructions.md` dosyasındadır. ProPR bu dosyayı her işe ekler.
- ProPR'ın commit kimliği `karacaismail` olur (AJA-1489).

## Rapor ve soru

- Sonucu PR açıklamasına yazın.
- PR açıklamasına her denetimin komutunu ve sonucunu yazın. Sonuç `pass`, `fail`, `not_run` ya da `not_applicable` olur.
- Proje sahibi kararları ajana bıraktı (D-10). Karar gerekiyorsa en güvenli ve en yalın seçeneği seçin.
- Kararı gerekçesiyle PR açıklamasına yazın. Gerekiyorsa `docs/kararlar/` klasörüne karar notu da yazın.
- İş ilerleyemiyorsa engeli bildirin. Engelin biçimi `.propr/instructions.md` dosyasındadır.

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

2. Kapı 5c, dosya boyutu (AJA-1339):

   ```bash
   python3 -I dev/gates/file_size.py --base-ref origin/main
   ```

   - Betik yalnız Git'in izlediği dosyaları ölçer. Satır ve bayt sayısına bakar.
   - Sınırlar `dev/gates/limits.json` dosyasındadır. Önerilen sınır 800 satır ve 512 KB değeridir.
   - Proje sahibi sınıra henüz karar vermedi. Bu yüzden kapı yalnız büyümeyi reddeder.
   - Bugün sınırı aşan dosyalar `dev/gates/baseline/file-size.json` listesindedir. Listedeki dosya büyüyemez. Listede olmayan dosya sınırı aşamaz.
   - Dosya küçülürse listeyi `python3 -I dev/gates/file_size.py --update` komutuyla güncelleyin. Liste hedef dala göre büyüyemez.
   - Betiğin testi depoyu da denetler. GitHub CI bu testi `dev-tests` denetiminde koşar.

3. Kural kapıları, tek komut (AJA-1342):

   ```bash
   dev/bin/rule-gates
   ```

   - Betik yedi kapıyı bu sırayla koşar:
     1. `module-boundaries` kapısı modül sınırını denetler.
     2. `naming` kapısı yeni ad bulgusunu denetler.
     3. `ruff` kapısı üç uygulamanın kod biçimini denetler.
     4. `permission-reasons` kapısı yetki atlayan satırları denetler. Her satırda G-4 gerekçesi olmalıdır.
     5. `file-size` kapısı dosya boyutunu denetler. Bu kapı yukarıdaki Kapı 5c'dir.
     6. `baseline-shrink` kapısı taban listelerini denetler.
     7. `security-audit` kapısı güvenlik denetimini koşar.
   - Taban listesi, kapının kabul ettiği eski bulguların listesidir. Liste hedef dala göre yalnız küçülebilir.
   - Bir kapı düşerse betik öteki kapıları yine koşar.
   - Betik sonda düşen kapıların listesini yazar. Listede her kapının çıkış kodu da yazar. En az bir kapı düştüyse betik 1 koduyla çıkar.
   - `security-audit` kapısı yerel `backend` dalını ister. Dal yoksa betik bu kapıyı koşmaz ve 2 kodunu yazar. Dalı şöyle kurun: `git update-ref refs/heads/backend origin/main`.
   - Hedef dal varsayılan olarak `origin/main` olur. Başka dal için `--base-ref <dal>` yazın.
   - Tek kapıyı koşmak için adını yazın. Örnek: `dev/bin/rule-gates file-size`.
   - Betik Python 3.14 ister. Jenkins aynı kapıları "Build release" aşamasından önce koşar.

## Yazım

- Belgeleri ve raporları yalın Türkçe yazın. Kısa ve tam cümle kurun.
- Terimi ilk geçtiği yerde açıklayın.
- Türkçe metni teslimden önce denetleyin:

  ```bash
  node ~/.claude/skills/coding-standards/scripts/yalin-turkce-denetim.mjs dosya.md
  ```

- Depo herkese açıktır. Kişi adı, e-posta ve özel bilgi yazmayın. Rolleri adıyla değil göreviyle yazın.
