# Gizli değerler: tarama, şifreli ortam dosyası ve anahtar yenileme

Bu belge G-112 gereksinimini anlatır. Parola, API anahtarı ve belirteç birer gizli değerdir. Gizli değerler depoya girmez. Sunucunun ortam dosyası şifreli saklanır.

Belgede dört konu var:

1. Commit öncesi tarama
2. sops ve age ile şifreli ortam dosyası
3. 90 günde bir anahtar yenileme
4. Sır yalnız kendi dosyasında durur: canlı deneme

Testler `dev/tests/test_secret_hygiene.py` dosyasındadır. Testi şu komut koşar:

```bash
python3 -I dev/tests/test_secret_hygiene.py
```

## 1. Commit öncesi tarama

Tarama aracı gitleaks'tir. gitleaks, commit'e girecek değişikliği okur. Değişiklikte gizli değer bulursa commit'i durdurur.

Kanca iki uygulamanın `.pre-commit-config.yaml` dosyasındadır:

- `apps/platform_core/.pre-commit-config.yaml`
- `apps/press_tr/.pre-commit-config.yaml`

Kancanın sürümü `dev/security/tool-versions.env` dosyasındaki `GITLEAKS_VERSION` değeriyle aynıdır. Sürüm değişince iki yeri birlikte değiştirin. Test farkı yakalar.

### Kancayı bağlama

Kancayı bir kez bağlayın. Adımlar şöyledir:

1. `pre-commit` aracını kurun. Örneğin `pipx install pre-commit` komutunu çalıştırın.
2. Deponun kökünde `dev/bin/install-secret-hook` komutunu çalıştırın.

Betik yalnız deponun kendi `pre-commit` kancasını yazar. Bu dosya `.git/hooks/pre-commit` yolundadır.

Betik `core.hooksPath` ayarını değiştirmez. Kişisel Git yazar koruması bu ayardadır. Koruma önce deponun kancasını çalıştırır. Sonra yazar kimliğini denetler. Böylece iki denetim birlikte çalışır.

`pre-commit install` komutunu kullanmayın. Bu komut `core.hooksPath` ayarı varken çalışmaz.

Depoda başka bir `pre-commit` kancası varsa betik durur. Bu durumda gitleaks çağrısını o kancaya elle ekleyin.

`--no-verify` kullanmayın. Kanca yanlış alarm verirse bulguyu inceleyin. İnceleme bitince bulgunun parmak izini `dev/security/.gitleaksignore` dosyasına yazın. Dosyaya sorumlu rolü ve gerekçeyi de yazın.

### Ek tarama

Kanca yalnız yeni değişikliği tarar. Git geçmişinin tamamını `dev/security/history-scan` tarar. Bu tarama güvenlik kapısının parçasıdır.

## 2. Şifreli ortam dosyası: sops ve age

sops, bir dosyadaki değerleri şifreler. Anahtar adları okunur kalır. age ise şifreleme anahtarını üretir.

age anahtarının iki yarısı vardır:

- Açık yarı `age1` ile başlar. Herkes görebilir. Dosyayı şifrelemeye yarar.
- Özel yarı `AGE-SECRET-KEY-1` ile başlar. Dosyayı açmaya yarar. Özel yarı depoya hiç girmez.

### Dosyalar

- `.sops.yaml` dosyası şifreleme kuralını tutar. Kural `deploy/secrets/` klasöründeki `*.sops.env` dosyalarına uyar.
- `deploy/secrets/example.sops.env` dosyası örnektir. Değerleri uydurmadır ve şifrelidir.
- `deploy/secrets/` klasörüne şifresiz dosya konmaz. Test bunu denetler.

Örnek dosyanın anahtarı yalnız bu örnek için üretildi. Anahtarın özel yarısı şifrelemeden sonra silindi. Bu yüzden örnek dosya açılamaz. Dosya yalnız biçimi gösterir.

### Şifreleme ve açma

Gerçek anahtarla şu adımları DevOps sorumlusu uygular:

1. `age-keygen -o age.key` komutuyla anahtar üretin. Özel anahtarı parola kasasına koyun.
2. Açık yarıyı `.sops.yaml` dosyasındaki kurala ekleyin.
3. Şifresiz dosyayı depo dışında hazırlayın.
4. Dosyayı şifreleyin:

   ```bash
   sops encrypt --filename-override deploy/secrets/<ortam>.sops.env \
       --input-type dotenv --output-type dotenv <düz-dosya> > <ortam>.sops.env
   ```

5. Şifresiz dosyayı silin.
6. Sunucuda dosyayı açın. Çıktıyı `/etc/atonota/<ortam>/<servis>.env` yoluna yazın:

   ```bash
   umask 077
   SOPS_AGE_KEY_FILE=<özel-anahtar> sops decrypt <ortam>.sops.env > /etc/atonota/<ortam>/<servis>.env
   ```

Dosya izni `0600` olur. Sahip ve izin kuralı [ortamlar belgesindedir](ortamlar.md).

### Bu işin dışında kalanlar

- Bu iş canlı sunucuya dokunmaz.
- Gerçek ortamın age anahtarını bu iş üretmez.
- Gerçek ortamın şifreli dosyası bu depoya eklenmedi.
- Dağıtım betiği dosyayı henüz kendiliğinden açmaz. Bu bağlantı ayrı bir iştir.

## 3. Anahtar yenileme: 90 gün

Aşağıdaki anahtarlar 90 günde bir yenilenir. Anahtar sızdıysa yenilemeyi hemen yapın. 90 günü beklemeyin.

| Anahtar | Ne işe yarar | Nereden yenilenir |
| --- | --- | --- |
| `IYZICO_API_KEY` | iyzico ödeme API'sinin anahtarıdır | iyzico üye işyeri paneli |
| `IYZICO_SECRET_KEY` | iyzico isteğini imzalar | iyzico üye işyeri paneli |
| `MODEL_PROVIDER_API_KEY` | Her model sağlayıcı için ayrı anahtardır | İlgili model sağlayıcı paneli |
| `SMTP_PASSWORD` | E-posta gönderen hesabın parolasıdır | SMTP hizmetinin paneli |

iyzico anahtarları çift olarak yenilenir. API anahtarı ile gizli anahtar birlikte değişir.

Birden çok model sağlayıcı varsa her birinin anahtarını ayrı yenileyin.

### Yenileme adımları

Her anahtar için DevOps sorumlusu şu sırayı izler:

1. Sağlayıcı panelinde yeni anahtar üretin. Eski anahtarı henüz kapatmayın.
2. Şifreli ortam dosyasını `sops edit <ortam>.sops.env` komutuyla açın. Yeni değeri yazın.
3. Değişikliği önce alpha ortamında deneyin. Örneğin iyzico deneme ortamında bir ödeme deneyin.
4. Sonuç doğruysa sırayla beta, rc ve prod ortamına taşıyın.
5. Prod çalışınca eski anahtarı sağlayıcı panelinde kapatın.
6. Yenileme tarihini ve yapan kişiyi kayda yazın. Bir sonraki tarih, bu tarihten sonraki 90. gündür.

Yeni anahtarı commit mesajına, yoruma ve rapora yazmayın.

### age anahtarını değiştirme

age anahtarı sızdıysa şu adımları izleyin:

1. Yeni age anahtarı üretin.
2. `.sops.yaml` dosyasındaki açık yarıyı değiştirin.
3. `sops updatekeys <ortam>.sops.env` komutunu çalıştırın.
4. Dosyadaki bütün anahtarları da yenileyin. Eski age anahtarı dosyanın eski kopyalarını açabilir.

## 4. Sır yalnız kendi dosyasında durur: canlı deneme

Çalışan ortamda her sırrın tek bir yeri vardır:

- Site sırları sitenin `site_config.json` dosyasında durur. Dosya izni `0600` olur.
- Servis sırları `/etc/atonota/<ortam>/<servis>.env` dosyasında durur. Dosya izni `0600` olur.

Sır başka hiçbir dosyada bulunmaz. Örneğin log dosyasında sır değeri bulunmaz.

### Deneme betiği

Betik `deploy/live/secret_files.py` dosyasıdır. Betik hiçbir ayarı değiştirmez.
Betik siteye yalnız iki uydurma giriş isteği gönderir. Site bu iki isteği reddeder.

DevOps sorumlusu betiği alpha sunucusunda şu komutla koşar:

```bash
python3 -I deploy/live/secret_files.py --project atonota-alpha --secret-folder /etc/atonota/alpha
```

Betik altı adım koşar:

1. Betik ortamın çalışan kapsayıcılarını bulur.
2. Betik sır dosyalarını okur. Her dosyanın izni `0600` olmalıdır.
3. Betik siteye uydurma bir parola ve uydurma bir belirteç gönderir. Betik site dosyalarını tarayıcı gibi ister. Site bu dosyaları vermemelidir.
4. Betik kiracı kapsayıcılarındaki dosyaları okur. Site, log, ev ve geçici klasörler okunur. Betik `/dev/shm` klasörünü de okur.
5. Betik çalışan programların argümanlarını ve ortam değişkenlerini okur.
6. Betik her kapsayıcının çıktısını ve ayarını okur.

Betik 4. adımda yalnız iki klasörü okumaz:

- `/home/frappe/frappe-bench/apps` klasörü uygulama kodunu tutar.
- `/home/frappe/frappe-bench/env` klasörü Python ortamını tutar.

Betik klasörü tam yoluyla atlar. Betik klasörü adına bakarak atlamaz.
Örneğin betik `sites/<site>/public/files/assets` klasörünü okur.
Bir bağ aranan klasörlerin dışını gösterebilir. Betik o zaman bağın gösterdiği yeri de okur.
Bir bağ atlanan iki klasörün içini de gösterebilir. Betik bağın gösterdiği yeri yine okur.
Örneğin `sites/assets/frappe` bağı `apps/frappe/frappe/public` klasörünü gösterir.
Site bu klasörü `/assets/frappe/` adresinden herkese verir. Bu yüzden betik bu klasörü okur.
Betik okumadığı her klasörü çıktıda `not read` satırıyla yazar.

Bench hesabı bazı klasörleri okuyamaz. Betik bu klasörleri `closed to the bench account` satırıyla yazar.
Bench hesabı kapalı klasörün üst klasörüne yazabiliyorsa betik bulgu yazar.
Bulgunun adı `unreadable folder` olur. Örneğin `logs` altındaki izni `000` olan klasör bulgudur.

Betik yalnız sırrın adını ve yerini yazar. Betik sır değerini hiç yazmaz.
Sonuç `PASS` ise betik 0 ile biter. Sonuç `FAIL` ise betik 1 ile biter.

### Canlıya eş ortamdaki test

Aynı adımlar canlıya eş yerel ortamda testle koşar. Test `deploy/parity/tests/test_secret_files.py` dosyasıdır.
Test gerçek yönetici parolasıyla giriş yapar. Sonra dosyaları okur.
Test bir de sırrı bilerek bir log dosyasına yazar. Betik bu sırrı bulmalıdır.
Test sırrı sunulan `public` klasörüne, `/dev/shm` klasörüne ve kapalı bir klasöre de yazar.

Komutlar şunlardır:

```bash
deploy/parity/parity.py up
deploy/parity/parity.py test
deploy/parity/parity.py trial secret-files
deploy/parity/parity.py down
```

### Bilinen iki sızıntı yolu

Test iki yol buldu. Site kuran kişi bu iki yola dikkat eder.

1. **Frappe veritabanı parolasını loga yazar.** `bench new-site` komutu `CREATE USER` satırını `database.log` dosyasına yazar. Satırda sitenin veritabanı parolası vardır. Site kurulunca parolayı `logs/database.log*` ve `sites/<site>/logs/database.log*` dosyalarından çıkarın. Canlıya eş ortamda bunu `deploy/parity/site_setup.py` yapar.
2. **bench her komutu loga yazar.** `bench` komutu bütün argümanlarını `logs/bench.log` dosyasına yazar. Sırrı `bench` komutuna argüman olarak vermeyin. Örneğin `bench set-config keycloak_client_secret <değer>` komutu sırrı loga yazar. Sırrı `site_config.json` dosyasına doğrudan yazın. `bench new-site` komutuna parolayı da argüman olarak vermeyin.

Betik alpha ortamında bu iki sızıntıyı da yakalar.

### Bu denemenin dışında kalanlar

- Betik veritabanının içini okumaz. Frappe parola alanlarını veritabanında şifreli tutar.
- Betik yalnız kiracı kapsayıcılarının dosyalarını okur. Öteki kapsayıcıların yalnız çıktısı ve ayarı okunur.
- Betik yedek dosyalarını da okur. Şifresiz bir yedekte sır bulunursa betik `FAIL` verir. Yedek şifrelemesi G-49 işidir.
- Betik sops ile age kurulumunu denemez. Bu kurulum sunucuda yapılır.
