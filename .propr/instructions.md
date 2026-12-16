# ProPR hat kuralları

ProPR bu dosyayı başlattığı her işe ekler. Bu kurallar `AGENTS.md` dosyasındaki kurallarla birlikte geçerlidir.

## İşin kaynağı

Proje sahibi 16 Aralık 2026 Çarşamba günü MVP'yi yeniden tanımladı. MVP, ürünün ilk kullanılabilir sürümüdür.

- Her iş tek bir hikâyedir. Hikâyeler frappesetup sitesindeki “MVP görevleri” sayfasındadır.
- Hikâyenin kodu işin başlığında yazar. Örneğin başlıkta "UY1" yazar. Eski gereksinim kalemi de başlıkta yazar. Örneğin "G-102" yazar.
- Hikâyenin görevleri işin açıklamasında numaralı liste olarak yazar. Her görevin bir kabul ölçütü vardır.
- Yalnız o hikâyenin görevlerini yapın. Başka hikâyenin işini bu işe katmayın.
- Açıklamada olmayan bir özellik eklemeyin.
- Önce kodda her görevin yapılıp yapılmadığına bakın. Yapılmış görevi yeniden yazmayın. O görevin testini PR açıklamasında gösterin.
- Yapılmış görevin testi yoksa yalnız testini yazın.

## MVP sınırı

corecore genel bir SaaS çerçevesidir. Çerçeve içerik türüne ve hedef kitleye bağlı değildir.

- Sektöre özel iş yazmayın. Örneğin insan kaynakları, müşteri yönetimi ya da e-ticaret işi yazmayın.
- Kabul ölçütünü örnek uygulamayla sınayın. Örnek uygulamanın kayıt türleri “Koleksiyon” ve “Öğe” adını taşır.
- Keycloak bağlantısı MVP sonrasıdır. MVP'de giriş Frappe'nin kendi kullanıcı hesabıyla olur.
- Yapay zekâ katmanı MVP sonrasıdır. MVP'de yalnız zemin hazırlanır. Örneğin her alanın açıklaması yazılır.
- Ödeme ve abonelik işi MVP sonrasıdır.
- Uygulama koduna zamanlanmış iş yazmayın. Belli aralıkla yapılan işi elle başlatılan komut olarak yazın.
- İş bu sınırın dışına çıkmayı gerektiriyorsa bunu engel olarak bildirin.

## Tek PR

PR, `main` dalına açılan birleştirme isteğidir.

- Bir kalem tek PR ile biter.
- Önce düşen testi yazın. Sonra kodu yazın.
- İnceleme düzeltmesini ve güvenlik düzeltmesini aynı PR'da yapın.
- PR açıklamasına kalemin kimliğini yazın. Yazdığınız testi ve çalıştırdığınız komutları da yazın.
- Her komutun sonucunu `pass`, `fail`, `not_run` ya da `not_applicable` olarak yazın.

## Yeni iş açmayın

- GitHub'da yeni iş kaydı açmayın. Alt görev açmayın. İkinci bir PR açmayın.
- Kapsam dışı bir sorun görürseniz sorunu düzeltmeyin. Sorunu PR açıklamasında "Kapsam dışı bulgular" başlığına yazın.
- İnceleme, test ya da kayıt için ayrı iş istemeyin. Bu adımlar aynı PR'ın parçasıdır.

## Öncelik sırası

1. Önce belirsizliği giderin.
2. Sonra engeli kaldırın.
3. Sonra işin kalanını yapın.

## Belirsizlik

Belirsizlik, cevabı bilinmeyen sorudur. Örneğin iş metni iki biçimde anlaşılabilir.

- Belirsizliği tahminle kapatmayın.
- Cevabı önce iş metninde ve kodda arayın.
- Cevabı bulamazsanız soruyu PR'a yazın. O parçayı yapmayın.

## Engel

Engel, işin istenen biçimde bitmesini durduran şeydir. Örneğin gereken sunucu anahtarı ortamda yoktur.

1. Küçültülmüş ya da sahte bir çözüm teslim etmeyin.
2. Yaptığınız yarım değişikliği geri alın.
3. Son mesajınızın son satırını `PROPR_BLOCKED:` ile başlatın.
4. Bu satıra engeli ve gereken şeyi yazın.

Örnek satır şudur:

```text
PROPR_BLOCKED: Deneme sunucusunun adresi ortamda yok. İş için bu adres gerekir.
```

## Hatlar

İşler dört hatta yürür. Her hat aynı anda tek PR yürütür.

| Hat | Konu | Klasörler |
| --- | --- | --- |
| Hat 1 | Altyapı ve yayın | `deploy/`, `dev/press/`, `apps/press_tr/` |
| Hat 2 | Kimlik ve güvenlik | `identity/`, `libs/oidc_verify/`, `dev/security/`, `platform_core/identity/`, `platform_core/access/` |
| Hat 3 | Panel | `corecore-web` deposu, bu depoda `platform_core/shell/` |
| Hat 4 | Yapay zekâ ve uygulama çerçevesi | `platform_core/ai/`, `platform_core/model_gateway/`, `tools/press-ai/`, `apps/hrms_tr/`, `dev/hrms/`, `dev/ai_readiness/` |

- MVP işi `platform_core/ai/`, `platform_core/model_gateway/`, `tools/press-ai/`, `apps/hrms_tr/` ve `dev/hrms/` klasörlerine yeni özellik yazmaz. Bu klasörler MVP sonrası işlere aittir.
- Başka hattın klasörünü değiştirmeyin.
- Başka hattın klasöründe değişiklik zorunluysa bunu engel olarak bildirin.
- Ortak dosyada yalnız kendi satırlarınızı ekleyin. Örneğin `hooks.py` ortak bir dosyadır.

## Birleştirme ve kimlik

- PR'ı kendiniz birleştirmeyin. `main` dalına doğrudan yazmayın.
- Commit mesajına yapay zekâ imzası ve ortak yazar satırı eklemeyin.
