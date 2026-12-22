# Backend güvenlik denetimi

Depo kökünde `dev/bin/security-audit` komutunu çalıştırın.
Komut için Python 3.9 veya üstü, `uv`, `uvx` ve çalışan Colima gerekir.
Bandit adımı sabitlenmiş Python 3.12 ortamında çalışır.
İlk çalıştırmada araç paketlerinin ve Gitleaks imajının indirilmesi gerekebilir.

Komut aşağıdaki işleri yapar.

1. Bandit ile Git’in izlediği backend Python dosyalarını tarar.
   Ardından Press imajının kilidini OSV-Scanner ile ağsız tarar. Kilit `deploy/images/press-requirements.lock.txt` dosyasıdır.
2. Semgrep kurallarını doğru ve hatalı örneklerle sınar.
3. Backend kaynak kodunu Semgrep ile denetler.
4. Gitleaks ile koda yazılmış gizli bilgileri arar.
5. Uç listesi betiğinin birim testlerini çalıştırır.
6. Tüm uçları ve misafire açık uçları ayrı ayrı listeler.
7. Her uç için iki yetki testi adı arar.

Bir adım başarısız olursa komut hata koduyla çıkar.

Press kilidi taraması için OSV-Scanner 2.7.1 ve açık veritabanı gerekir. İkisini `dev/security/osv-setup` betiği indirir. Bu betik ağ ister. Kapının kendisi ağ istemez. Dosyalar `~/.cache/frappesetup-osv` klasörüne iner. Veritabanı yedi günden eskiyse kapı düşer. Bu yüzden betiği en az haftada bir çalıştırın. Araç bulunamazsa da kapı düşer.

OSV istisnası `osv-exceptions.toml` dosyasına girer. Press imajının kilidi için ayrı bir dosya vardır. Adı `osv-exceptions-press.toml` olur. Bu dosyadaki istisna öteki kilitlere uygulanmaz. OSV-Scanner `owner` anahtarını kabul etmez. Bu yüzden sahip, gerekçenin başına yazılır. Örnek: `reason = "Owner: press-tr. ..."`.
Gitleaks Git'in izlediği ve dışlamadığı yeni backend dosyalarını tarar.
Tarama, Git geçmişini kapsamaz.
Gitleaks sonucu gösterirken gizli değerleri örter.
Bandit önce bilinen hatalı örneği sınar. Ardından örnek klasörlerini kapsam dışında tutar.
Bandit, uzantısına bakmadan Python ile başlayan betikleri de tarar.
`# nosec` yorumu tarama sonucunu değiştirmez.
Kullanılmayan Bandit istisnası ya da açık bulgu kapıyı durdurur.

## Her uç için iki test

Uç, sunucunun istek kabul eden bir işlemidir.
`@frappe.whitelist` işareti Frappe'ye işlemi dışarıdan çağırma izni verir.
`notlar.py` içindeki `oku` ucu için aynı klasöre `test_notlar.py` ekleyin.

- `test_oku_guest_denied` girişsiz isteğin korunan işlemi yapamadığını doğrular.
- `test_oku_foreign_data_denied` kullanıcının başkasına ait korunan kayda erişemediğini doğrular.

İşlev bir sınıftaysa test adında sınıfı da yazın.
Örneğin `Not.oku` için `test_Not_oku_guest_denied` adını kullanın.
Uç `__init__.py` içindeyse test dosyası `test___init__.py` olur.
Testleri dosya düzeyinde veya test sınıfında tanımlayabilirsiniz.

Testleri gerçek istek yolundan çalıştırın. Uydurma kişi ve kayıt kullanın.
Misafire açık uçta, girişsiz kişinin korunan veriyi alamadığını sınayın.
Eksik test adı kapıyı durdurur. Betik testin içeriğini veya sonucunu ölçmez.
İlgili uygulamanın test komutu bu davranışı ayrıca sınar.

## Kuralların kapsamı

Semgrep kodda tanımlı kalıpları arar.
Yeni kurallar aynı işlev içinde verinin kaynaktan kullanıldığı yere akışını izler.
Kurallar, yardımcı işlevler ve dosyalar arasındaki akışı kapsamaz.

- Ham istek adresi ve yanıt gövdesi günlükte görünmemeli.
- Testin hata iletisi ham yanıt içermemeli. Durum kodu yeterliyse onu kullanın.
- İşletim sistemine verilen komut argümanında gizli değer bulunmamalı.
  Aracın desteklediği korumalı giriş yolunu kullanın.

Olumlu ve olumsuz denemeler `dev/security/fixtures/` altındadır.
Misafir uçta Frappe'nin `rate_limit` işaretini kullanın.
`rate_limit` satırını `whitelist` satırının altına yazın.
Uç listesi bu sırayı ve işaretin içe aktarıldığı yeri denetler.
Her uçta HTTP yöntemlerini boş olmayan bir liste veya demetle yazın.
Çağrının içine doğrudan yazılan sorgu ve süre seçenekleri denetlenir.
Kod incelemesinde değişkene taşınan seçenekleri de denetleyin.
Zorunlu bir istisnayı ilgili işin karar kaydında açıklayın.

Press istisnalarının gerekçeleri `semgrep-exceptions.json` dosyasındadır.
Kapı, listedeki dosyaların ve Semgrep kural dosyasının özetini karşılaştırır.
Özet taramadan önce veya sonra farklıysa kapı istisnayı uygulamaz.
Dosya, satır ve kural kimliği de birebir eşleşmelidir.
Listedeki dosyalardan biri veya Semgrep kuralı değişirse istisnaları yeniden inceleyin.
İnceleme bitince depo kökünde şu komutu çalıştırın.

```sh
uv run --no-project --offline --python 3.12 python -B dev/security/semgrep_exceptions.py --snapshot
```

Komut Python 3.12 ile çalışır. Sistemin `python3` aracı daha eski olabilir.
Kapı da bütün Python adımlarını 3.12 ile çalıştırır.
3.12 yoksa kapı hata verir ve 0 ile bitmez.

Komut her kapsam için bir özet yazdırır.
Özet `null` ise kapsama ait onayları yenilemeyin.
Onayları inceleyince yeni özeti aynı kapsamın `sha256` alanına yazın.
Ardından `dev/bin/security-audit` komutunu çalıştırın.

Press onaylarının tam listesi ilk kaydın `files` alanındadır.
`--snapshot` çıktısında bu kayıt `backend` anahtarının altında görünür.
Liste şu dosyaları kapsar.

- `apps/press_tr/press_tr/api/` altındaki beş onaylı uç dosyası.
- `press_identity/` altındaki hesap, kimlik, oturum ve anonimleştirme dosyaları.
- Aynı klasördeki silme, servis, OIDC, makine ucu ve istek denetimi yardımcıları.
- Kimlik bağının ve oturum eşlemesinin DocType tanımı ile kodu.
- Press kancaları, Press paket bildirimi ve `libs/oidc_verify/` doğrulama kitaplığının kaynakları.
- OIDC kitaplığının paket bildirimi.

Takım alanının tekilliğini tanımlayan `press_identity/custom/team.json` da özete girer.
Press belgeleri ve test çalıştırma betikleri bu özete girmez.
Ansible köprüsü yalnız yükleyiciyi ayarlar. Yetki kararı vermediği için özete girmez.

Erişim onayları yalnız listelenen dosyalara bağlıdır.
Aşağıdaki yollar `apps/platform_core/platform_core/` klasörüne göredir.

- `access/link_search.py` ve `api/access.py`, incelenen beş ucu tanımlar.
- `access/explain.py`, yetki açıklamasını ve kapsam özetini üretir.
- `access/rules.py`, belge türünün erişim kurallarını okur.
- `access/engine.py` ve `access/subject.py`, yetki kararını ve kullanıcı kapsamını hesaplar.
- `hooks.py` ve `access/hooks.py`, Frappe izin ve arama kancalarını bağlar.
- `access/reports.py`, izin kancasındaki rapor ve rapor dosyası koşullarını sağlar.

Kapsam dışındaki dosya değişikliği bu özeti değiştirmez.
İki onay kapsamı çakışırsa kapı hata verir.

Uç listesi `apps/<uygulama>/<paket>/` altındaki Python kaynaklarını okur.
Çalışırken eklenen uçlar için Frappe yapılandırmasını ayrıca inceleyin.
Sınıf yöntemini listede sınıf ve yöntem adıyla bulabilirsiniz.
Uygulama klasörü yoksa kapı hata verir.

## Kiracı uç envanteri (G-143)

Kiracı sitesi, müşterinin kendi Frappe sitesidir.
Envanter, kiracı sitesinin bütün `/api/method/*` uçlarını listeler.
Envanter `tenant-endpoints.json` dosyasındadır.
Dosyada kiracı imajının kurduğu üç uygulamanın uçları vardır.
Bu uygulamalar `platform_core`, `hrms_tr` ve `tr_localization` uygulamalarıdır.
Uygulama adları dosyanın `apps` listesindedir.
Kiracı imajı `deploy/images/tenant.Dockerfile` ve `dev/Dockerfile.tenant` dosyalarıyla kurulur.
Test, bu iki dosyadaki uygulamaları `apps` listesiyle karşılaştırır.
İmaja yeni bir uygulama girerse test kırmızı olur.
Listede olmayan uygulama `excluded_apps` bölümüne gerekçesiyle yazılır.
Örneğin `press_tr` Press tarafında çalışır. Bu yüzden listede yoktur.

Her satırda ucu çağıran istemci yazar.
Bu bilgi `source` alanındadır.
Kanıt `evidence` alanına yazılır.
Kaynak türleri dosyanın `sources` bölümünde açıklanır.
Örneğin `spa` panel arayüzüdür, `mcp` yapay zekâ istemcisidir.
Çağıranı bulunmayan uç `none` olur.

Desk uçları `desk` bölümündedir.
Desk, Frappe'nin kendi yönetim ekranıdır.
Her Desk ucunun bir gerekçesi vardır.
Örneğin `search_link` panelin bağlantı alanında kullanılır.

`test_tenant_endpoints.py` testi envanteri kodla karşılaştırır.
Yeni ya da silinmiş bir uç testi kırmızı yapar.
Yöntem veya misafir erişimi değişirse de test kırmızı olur.

Yeni bir uç eklediyseniz bu komutu çalıştırın:

```bash
python3.14 -B dev/security/tenant_endpoints.py --write .
```

Komut yeni satırı `unclassified` olarak ekler.
Sonra satırın `source` ve `evidence` alanlarını doldurun.
Kenar sunucudaki varsayılan ret bu işin parçası değildir.
O adım canlı sunucu ister.
