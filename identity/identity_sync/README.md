# identity_sync

Bu servis Keycloak'taki kullanıcı değişikliklerini Press'e ve kiracı sitelerine taşır (G-81). Keycloak, kullanıcıların giriş yaptığı kimlik sunucusudur.

Servis yalnız Python'un kendi kitaplığını kullanır. Servis Python 3.11 ve sonrasında çalışır. Teknoloji kararı [karar notundadır](../../docs/kararlar/0001-identity-sync.md). Uçların sözleşmesi [OpenAPI dosyasındadır](../../contracts/identity_sync.openapi.yaml).

## Servis nasıl çalışır?

1. Servis bir olay alır. Örneğin kullanıcı e-postasını doğruladı.
2. Servis kullanıcının güncel durumunu Keycloak'tan okur.
3. Servis bu duruma göre eylemleri seçer. Örneğin Press'te takımı hazırlar.
4. Servis eylemleri sırayla çalıştırır.
5. Bir eylem başarısız olursa servis olayı bekleme kuyruğuna yazar.

Servis eylemi olayın içeriğinden seçmez. Kullanıcının güncel durumundan seçer. Bu yüzden aynı olay iki kez gelirse sonuç değişmez. Geç gelen olay da yanlış sonuç üretmez.

## Olaylar ve eylemler

| Kullanıcının durumu | Servisin yaptığı iş |
| --- | --- |
| Kullanıcı silindi ya da kapatıldı. | Servis kullanıcıyı bütün kiracılarda kapatır. Servis Press'e tek bir `all_organizations` isteği gönderir. Press kullanıcıyı bütün takımlardan çıkarır, kapatır ve API anahtarlarını geçersiz yapar. |
| Kullanıcının e-postası doğrulanmadı. | Servis iş yapmaz. İlk bağ yalnız doğrulanmış e-postayla kurulur. |
| Kullanıcı kendi kaydoldu ve Organization üyesi değil. | Servis bir Organization açar ve kullanıcıyı ekler. Sonra Press'te takımı hazırlar. |
| Kullanıcı Organization üyesi. | Servis Press'te takımı hazırlar. Servis kiracıda önce `change_email` ucunu çağırır. Sonra kullanıcıyı açar ya da günceller. |
| Kullanıcı bir Organization'dan çıktı. | Servis o Organization'ın takım üyeliğini kaldırır. Servis kullanıcıyı o kiracıda kapatır. |
| Keycloak belirsiz yanıt verdi. | Servis hiçbir kaydı değiştirmez. Olay bekleme kuyruğuna girer. |

Servis `change_email` ucunu her eşitlemede çağırır. Çünkü olayın adı e-postanın değiştiğini söylemez. E-posta aynıysa kiracı iş yapmaz. Kiracıda bağ yoksa kiracı 404 ve `IdentityNotFound` döner. Servis bu yanıtı hata saymaz.

Servis önce `change_email`, sonra `provision` çağırır. Çünkü kiracı, bağ eski e-postayı gösterirken `provision` isteğini reddeder.

Kapalı ya da silinen hesabın planı üyelik listesine bağlı değildir. Üyelik okunamasa da servis kapatma isteklerini gönderir.

Servis silinmeyi iki adımda doğrular. Keycloak önce kullanıcı için 404 dönmelidir. Sonra realm kullanıcı sayısını vermelidir. Yanlış adres de 404 döner. Bu yüzden tek 404 yanıtı kullanıcıyı kapatmaz.

Bir adım başarısız olursa servis öteki adımları yine dener. Örneğin Press yanıt vermese de kullanıcı kiracılarda kapanır.

Organization, Keycloak'ta bir müşteri kuruluşunu temsil eden kayıttır. Kurallar `identity_sync/mapping.py` dosyasındadır. Bu dosya ağa ve diske dokunmaz.

## Komutlar

Komutları `identity/identity_sync` klasöründe çalıştırın. Her komut elle başlar. Zamanlanmış iş yoktur (Proje kaydı D-6).

| Komut | İşi | HTTP karşılığı |
| --- | --- | --- |
| `python3 -m identity_sync serve` | HTTP sunucusunu başlatır. | Yok |
| `python3 -m identity_sync reconcile` | Keycloak, Press ve kiracı kullanıcılarını karşılaştırır. Farkı ve düzeltme planını gösterir. | `POST /v1/reconcile` |
| `python3 -m identity_sync operations` | Yarıda kalan çok adımlı işleri listeler. | `GET /v1/operations` |
| `python3 -m identity_sync resolve-operation` | Yarıda kalan bir işi kapatır. | `POST /v1/operations/<kimlik>/resolve` |
| `python3 -m identity_sync dead-letters` | Bekleme kuyruğunu listeler. | `GET /v1/dead-letters` |
| `python3 -m identity_sync replay-dead-letters` | Bekleyen olayları bir kez yeniden işler. | `POST /v1/dead-letters/replay` |
| `python3 -m identity_sync replay-deletions --since <UTC>` | Silme defterindeki tamamlanmış silmeleri verilen zamandan itibaren yeniden uygular. | `POST /v1/deletions/replay` |

`replay-dead-letters` komutu varsayılan olarak yalnız önizler. Yürütme için şu sırayı izleyin:

1. `replay-dead-letters` komutunu çalıştırın. Komut çalışacak işleri ve `preview_digest` değerini gösterir. Hiçbir kaydı değiştirmez.
2. İşleri inceleyin ve onay verin.
3. `replay-dead-letters --execute --preview-digest <özet> --approval-id <onay kimliği>` komutunu çalıştırın.

- Onay kimliği bir kez kullanılır.
- Plan önizlemeden sonra değiştiyse komut hiçbir şey yazmaz. Yeni önizleme alın.
- Liste uçları sayfalıdır. `GET /v1/dead-letters` ve `GET /v1/operations` en çok `limit` kadar kayıt döner. Varsayılan değer 100'dür. Başka kayıt varsa yanıt `next_offset` taşır.
- `replay-dead-letters` sonucu bilinmeyen olayı atlar. `--include-unknown` bu olayları da işletir. Önce hedefi denetleyin.
- `reconcile` fark bulursa 1 koduyla biter. Fark yoksa 0 koduyla biter.
- `reconcile` varsayılan olarak yalnız rapor üretir. Hiçbir kaydı değiştirmez.
- `reconcile --execute --preview-digest <özet> --approval-id <onay>` raporda gösterilen düzeltmeyi yürütür. Plan değiştiyse komut hiçbir şey yazmaz.
- Ayar ya da bağlantı hatasında komut 2 koduyla biter.

## Önizleme

Yazan her iş önce önizleme üretebilir. Önizleme şunları söyler:

- işin adı, örneğin `tenant.set_enabled`,
- işin hedefi, örneğin `kiraci1`,
- işi anlatan bir cümle,
- işin yıkıcı olup olmadığı.

Kullanıcıyı kapatmak ve takım üyeliğini kaldırmak yıkıcı işlerdir. Önizleme e-posta ve sır taşımaz.

## Yapay zekâ ve insan onayı

Yapay zekâ bu servisin yazma uçlarını doğrudan yürütemez. Kural ortak sözleşmenin 10. bölümündedir.

1. Yapay zekâ aracısı ucu `dry_run: true` ile çağırır. Servis yalnız okur.
2. Servis çalışacak işleri ve bir `preview_digest` değeri döner. Bu değer önizlemenin özetidir.
3. Onay katmanı işleri insana gösterir. Onay katmanı `platform_core` içindedir.
4. İnsan onaylar. Onay katmanı ucu `dry_run: false` ile çağırır.
5. İstek `preview_digest` ve `approval_id` alanlarını taşır.
6. Servis onay kimliğini tek kullanımlık olarak kaydeder. Aynı onay ikinci kez gelirse servis 409 ve `approval_used` döner.
7. Servis planı yeniden hesaplar. Plan değiştiyse servis 409 ve `preview_changed` döner ve iş yapmaz.
8. Servis yalnız onaylanan planı yürütür. Servis her olaydan hemen önce planı bir kez daha denetler.
9. Servis çağıranı, onay kimliğini, özeti ve sonucu günlüğe yazar.

İki uç bu akıştan geçmez. Bu uçlarda onayı işin sahibi verir. Kural ortak sözleşmenin 10. bölümündedir.

- `POST /v1/account-deletions` ucunda onay, hesap sahibinin yeni girişidir.
- `POST /v1/trial-signups` ucunda onay, e-posta sahibinin bağlantıyı açmasıdır (G-79). Kararın kaydı AJA-3554 işindedir.

Deneme ucunun kuralları şunlardır:

1. Ucu yalnız `IDENTITY_SYNC_TRIAL_AZP` listesindeki istemci çağırır. Varsayılan değer `press-service` olur.
2. Bu liste silme listesiyle istemci paylaşabilir. Öteki listelerle istemci paylaşamaz. Paylaşırsa servis açılmaz.
3. Gövde yalnız `email` ve `request_id` alanlarını alır. Başka alan gelirse servis 400 döner.
4. Aynı `request_id` ikinci kez gelirse servis işi tekrar yapmaz. Servis bir gün boyunca ilk sonucu döner.
5. Adres Keycloak'ta yoksa servis parolasız bir hesap açar. Hesabın rolü, grubu ve Organization üyeliği yoktur.
6. E-postası doğrulanmamış açık hesap bağlantıyı yeniden alır. Bu hesabın Organization üyeliği ve kimlik bilgisi olmamalıdır. Öteki hesaplar hiçbir şey almaz. Örneğin davet edilen hesap bağlantı almaz. Davet bağlantısı tek kullanımlık kod da ister.
7. Bağlantı `VERIFY_EMAIL` ve `UPDATE_PASSWORD` adımlarını taşır. Bağlantının ömrünü `IDENTITY_SYNC_TRIAL_LINK_LIFESPAN` ayarı verir. Varsayılan değer 3600 saniyedir.
8. `IDENTITY_SYNC_TRIAL_REDIRECT_URI` ayarı doluysa Keycloak kişiyi Press'in `/trial/devam/` sayfasına gönderir. Press istemcisinin adını `IDENTITY_SYNC_TRIAL_CLIENT_ID` ayarı verir. Varsayılan değer `press` olur.
9. Uç yapay zekâ aracı değildir. Günlük açık e-postayı yazmaz. Günlük anahtarlı özeti yazar.

Özet yazılacak her şeyi kapsar: her işin adını, hedefini ve bütün alan değerlerini. Örneğin e-posta önizlemeden sonra değişirse özet tutmaz.

Özet anahtarlıdır. Servis özeti HMAC-SHA256 ile üretir. Anahtar `IDENTITY_SYNC_DIGEST_KEY` ortam sırrındadır. Anahtarı bilmeyen biri bir e-posta tahminini özetle karşılaştıramaz.

Özet kuruluşun gerçek Keycloak kimliğini de kapsar. Servis kuruluşu plan sırasında arar. Yürütmede yeniden aramaz. Kuruluş önizlemeden sonra oluştuysa özet tutmaz.

Bir istek birden çok olay kapsayabilir. Herhangi bir olayın planı değiştiyse servis bütün isteği reddeder ve hiçbir olayı yazmaz.

## Yarıda kalan davet

Davet Keycloak'a üç adımda yazar: kullanıcıyı açar, üye yapar ve e-posta gönderir.

1. Servis her adımı yazmadan önce kaydeder.
2. Adım bitince servis kaydı günceller.
3. Süreç yarıda durursa kayıt hangi adımın belirsiz kaldığını gösterir.

`python3 -m identity_sync operations` komutu yarıda kalan işleri listeler. HTTP karşılığı `GET /v1/operations` ucudur.

İnsan önce Keycloak'ı denetler. Sonra işi kapatır:

```bash
python3 -m identity_sync resolve-operation <kimlik> --resolution completed
```

`completed` değeri işin hedefte tamamlandığını söyler. `abandoned` değeri işten vazgeçildiğini söyler. HTTP karşılığı `POST /v1/operations/<kimlik>/resolve` ucudur. Bu ucu yalnız onay katmanı çağırabilir.

`serve` komutu günlüğü standart hata akışına yazar. İşlem günlüğü satırı `execute operation=` ile başlar.

Servis beş istemci listesi tutar. O-38 kararı yetkileri şöyle ayırır:

- `IDENTITY_SYNC_PREVIEW_AZP` listesindeki istemci yalnız davetleri önizler.
- Press davetleri `press-invite-preview` istemcisiyle önizler. Bu istemci yalnız önizleme listesinde durur. Daveti yürütemez ve hesap silme isteyemez (AJA-3546).
- `IDENTITY_SYNC_EXECUTE_AZP` listesindeki istemci yürütebilir. Bu liste kiracı sitelerinin servis istemcilerini taşır. Örnek: `site-tenant1-service`.
- `IDENTITY_SYNC_SESSION_AZP` listesindeki istemci oturum kapatabilir. Bu liste aynı kiracı istemcilerini taşır.
- `IDENTITY_SYNC_OPERATOR_AZP` listesi platform işlemlerini açar. Bu istemci mutabakatı ve kuyruk yeniden işletmesini yürütür. Kuyruk ve işlem listelerini yalnız bu istemci okuyabilir.
- `IDENTITY_SYNC_DELETION_AZP` listesindeki istemci yalnız hesap silme isteyebilir. Bu istemci Press istemcisidir.
- Aynı istemci, onaylı kurtarmadan sonra eski anahtarları da silebilir. Bu yetki hesap silmeden daha dardır.

İnsan onayı kiracı sitesindeki yapay zekâ katmanında verir. Bu yüzden yürütmeyi kiracı sitesi çağırır.

- Yürütme listesi ile oturum listesi aynı istemcileri taşımalıdır. Listeler farklıysa servis açılmaz.
- Bu iki listedeki her istemci, `IDENTITY_SYNC_TENANTS` ayarındaki bir kiracının servis istemcisi olmalıdır. Örneğin `kiraci1` kiracısının istemcisi `site-tenant1-service` adını taşır. Kayıtsız bir kiracının istemcisi listeye yazılırsa servis açılmaz.
- Servis çalışırken de aynı kuralı uygular. Kiracıya bağlı olmayan istemci yürütme isterse 403 alır.
- Operatör, önizleme ve silme listeleri birbirinden ve kiracı listelerinden ayrıdır.
- Bu üç listede `site-` ile başlayan istemci bulunamaz. Kural, kayıtlı olmayan kiracı adlarını da kapsar.
- Operatör listesi boş olabilir. Bu durumda platform uçları bütün istemcileri reddeder.
- Kiracı yalnız kendi kuruluşuna davet gönderir. Başka kuruluşa davet 403 alır.
- Kiracı yalnız kendi kuruluşunun işlemini sonuçlandırır. Servis kuruluşu işlem kaydından okur.
- Gövdedeki kuruluş değeri işlem kaydındaki kuruluşu değiştiremez.
- Bu servis Keycloak'ta istemci açmaz. Yeni kiracının istemcisini kimlik-realm işi açar. O komutu insan başlatır.

Aracı belirteci yürütme listesine girmez. Önizleme listesindeki istemci yürütme isterse 403 alır.

Olay ucu bu akışın dışındadır. Olay Keycloak'ta zaten olmuş bir değişikliği taşır.

## Sonucu bilinmeyen iş

Servis hedefin yalnız kesin başarı yanıtını başarı sayar. Yanıtların biçimi OpenAPI dosyasındaki `Target` şemalarındadır. Bu şemalar Press'in ve kiracının kendi sözleşmelerinden gelir.

Servis yanıttaki son durumu istediği durumla da karşılaştırır. Örneğin kullanıcıyı kapattıysa yanıtta `enabled` yanlış olmalıdır.

- Hedef 202 dönerse iş bitmemiş olabilir. Boş yanıt da aynı durumdadır.
- Servis böyle bir olayı `unknown` durumuyla bekleme kuyruğuna yazar.
- İstek gitti ama yanıt okunamadıysa sonuç yine bilinmez. 502 ve 504 yanıtları da böyledir.
- Servis bu olayı işlenmiş saymaz. Servis olayı kendiliğinden yeniden denemez.
- Hesap silme işinde tek istisna vardır. Silme işinin her adımı tekrar edilebilir. Servis yarım kalan adımı yeniden çağırır. Ayrıntı "Silme işinde zaman aşımı" bölümündedir.
- Aynı olay yeniden gelirse servis yazmayı tekrarlamaz.
- İnsan hedefi denetler. Sonra olayı `--include-unknown` seçeneğiyle yeniden işletir.

## Mutabakat

Olay kaybolabilir. Örneğin Keycloak eklentisi olayı gönderemeyebilir. Mutabakat yedek yoldur. Komut zamanlanmaz. İnsan komutu elle başlatır.

Komut Keycloak'taki bütün kullanıcıları Press ve kiracı kayıtlarıyla karşılaştırır. Örnek farklar şunlardır:

- Kullanıcı Keycloak'ta kapalı ama kiracıda açık.
- Kullanıcının kiracıda bağı yok.
- Kullanıcı Press'te yanlış takımın üyesi.

Rapor e-posta taşımaz. Rapor her fark için düzeltme işini de gösterir. Düzeltme önizleme ve onay akışından geçer. Servis yalnız onaylanan planı yürütür.

Bazı farkların güvenli bir düzeltmesi yoktur. Servis bunları yalnız raporlar. Örneğin Press'te kapalı bir kullanıcıyı açan uç yoktur.

Mutabakat hedeflerin kullanıcı listesini `list_identities` ucundan okur:

- Liste sayfalıdır. Servis her istekte en çok 500 kayıt ister.
- Servis bütün sayfaları okur. Farkları ancak son sayfadan sonra hesaplar.
- Yanıt beklenen biçimde değilse ya da sayfalama bitmiyorsa servis hata verir. Yarım listeden sonuç çıkarmaz.
- Keycloak'ta silinen hesabın farkı `job_id` taşır. Hesabın ham kimliği yanıtta yer almaz.
- Press satırı `email` ve `organization_ids` alanlarını taşır (CC-P184). Servis bu alanlarla e-posta farkını ve fazla takım üyeliğini bulur.
- Satırda bu alanlardan biri yoksa servis o farkı karşılaştırmaz.

## Yarıda kalan iş

Süreç her an durabilir. Servis olayı kaybetmez ve yazmayı körlemesine tekrarlamaz.

1. Servis kabul ettiği olayı işe başlamadan önce bekleme kuyruğuna yazar.
2. Servis ilk dış yazmadan hemen önce kaydı `unknown` yapar.
3. Olay başarıyla bitince kayıt kuyruktan çıkar.

Süreç yazmadan önce durduysa olay elle yeniden işlenir. Süreç bir yazmadan sonra durduysa sonuç bilinmez. İnsan hedefi denetler ve olayı `--include-unknown` ile yeniden işletir.

## Süreçler arası sıra

Sunucu ve `replay-dead-letters` komutu ayrı süreçlerdir. İkisi aynı kayıt dosyasını açar.

- Servis her olayın işini bir iş kilidi altında yürütür. Kilit bir kilit dosyasındadır.
- İkinci süreç ilk süreç o olayı bitirene kadar bekler. Bekleme en çok 10 saniyedir.
- Süre dolarsa komut 2 koduyla biter. HTTP ucu 503 ve `busy` döner.
- Böylece aynı olay iki kez çalışmaz. Aynı kullanıcının iki olayı da sıraya girer.
- Servis her kaydı hemen kalıcı yazar. Yeniden işleme yarıda kesilirse biten olaylar kaybolmaz.
- Süreç ölürse kilit kendiliğinden açılır.

## Sözleşme metninin dili

OpenAPI dosyasındaki özet ve açıklama metinleri İngilizcedir. Araçlar ve yapay zekâ bu metinleri okur.

- Türkçe metin `translations/tr.csv` dosyasındadır.
- Dosyanın üç sütunu vardır: İngilizce kaynak, Türkçe çeviri ve bağlam.
- Bağlam, metnin sözleşmedeki yerini söyler. Örneğin `identity_sync.openapi.yaml: paths./healthz.get.summary` yazar.
- Sözleşmedeki bir metni değiştirirseniz çeviri dosyasındaki satırı da değiştirin. Bir test iki dosyanın uyuştuğunu denetler.

## Ayarlar

Servis ayarları ve sırları ortam değişkeninden okur. Örnek değerler `.env.example` dosyasındadır. O dosyadaki bütün değerler sahtedir. Gerçek sırrı depoya yazmayın.

## Kurtarmadan sonra eski anahtarın silinmesi

Anahtarını kaybeden kullanıcı Press'te kurtarma ister. Hesap sahibi olmayan bir inceleyici isteği onaylar. Sonra Press `POST /v1/recovery-key-removals` ucunu çağırır (AJA-420).

- Ucu yalnız Press çağırabilir. İzinli istemci `IDENTITY_SYNC_DELETION_AZP` ayarındadır.
- Gövde `issuer`, `subject`, `review_id` ve `approved_at` alanlarını taşır. Başka alan gelirse yanıt 400 olur.
- `approved_at` onayın zamanıdır. Birim Unix saniyesidir.
- Servis yalnız güçlü anahtarları siler. Bunlar `webauthn-passwordless` ve `webauthn` türleridir.
- Servis yalnız onaydan önce kurulan anahtarları siler. Kullanıcının sonra kurduğu anahtar kalır.
- Parola, tek kullanımlık kodlar ve kurtarma kodları silinmez.
- Servis en son kullanıcının bütün Keycloak oturumlarını kapatır.
- Uç tekrar edilebilir. Zaten silinmiş anahtar silinmiş sayılır. Tekrarlanan çağrı `removed` değerini 0 döner.
- Keycloak hata verirse yanıt 502 olur. Press kaydı "Removal Failed" yapar. İnceleyici ucu yeniden çağırabilir.
- Bir isteğin bütün Keycloak çağrıları tek bir toplam süreyi paylaşır (AJA-4335). Bu süre `IDENTITY_SYNC_ANONYMIZE_TIMEOUT` ayarıdır.
- Süre dolarsa servis kalan Keycloak çağrılarını yapmaz. Oturumlar da kapanmaz. Yanıt 502 olur. Günlük satırı `outcome=deadline_passed` yazar.
- Günlük satırı yalnız inceleme kaydının adını yazar. Örnek: `execute operation=remove_recovery_keys azp=press-service request_id=<kayıt adı> outcome=done removed=2`.

`tests.test_server_accounts.RecoveryKeyRemovalEndpointTest` ve `tests.test_keycloak_admin.RecoveryKeyRemovalTest` sınıfları bu kuralları sınar.

## Hesap silme

Müşteri hesabının silinmesini Press'te ister (Proje kaydı O-27). Press o zaman `POST /v1/account-deletions` ucunu çağırır.

- Ucu yalnız Press çağırabilir. İzinli istemci `IDENTITY_SYNC_DELETION_AZP` ayarındadır. Varsayılan değer `press-service` olur.
- Gövde `issuer`, `subject` ve `reauthenticated_at` alanlarını taşır.
- Press müşteriyi Keycloak'ta yeniden doğrular. `reauthenticated_at` bu girişin zamanıdır.
- Servis 300 saniyeden eski girişi reddeder. Yanıt 403 ve `reauthentication_required` olur.
- Bu uçta önizleme ve onay kimliği yoktur. Onay, hesap sahibinin yeni girişidir.

Akış beş adımdır ve sırası sabittir:

1. Servis Keycloak kullanıcısını kapatır. Bu adımda kullanıcıyı silmez.
2. Servis Press'e `all_organizations: true` isteği gönderir. Press kullanıcıyı kapatır ve API anahtarlarını geçersiz yapar.
3. Servis kullanıcıyı her kiracıda kapatır ve telefon kurulumlarını iptal ettirir.
4. Servis kişiyi gösteren alanları Press'te ve her kiracıda anonim yaptırır. İş kayıtları silinmez.
5. Servis Keycloak kullanıcısını siler.

- Her adım tekrar edilebilir.
- Adımlar birbirine bağlıdır. Bir adım başarısız olursa servis sonraki adımları yürütmez.
- Başarısız istek bekleme kuyruğuna girer. Servis kaç adımın bittiğini saklar.
- İnsan isteği `replay-dead-letters` komutuyla yeniden işletir. İş bitmemiş ilk adımdan sürer.
- Press aynı isteği yeniden gönderirse iş yine bitmemiş ilk adımdan sürer.
- İsteğin kimliği hesabın anahtarlı özetidir. Bu yüzden bir hesap her zaman tek istektir.
- Servis e-postayı hiç saklamaz. İş bitince kayıtta yalnız isteğin kimliği kalır.
- Hedef `anonymize_user` ucu 409 dönerse servis isteği yeniden dener.
- Keycloak'ın kendi `delete_account` eylemi kapalıdır. O eylem kullanıcıyı ilk adımda siler.

### Silme işinde zaman aşımı

Anonim yapma çağrısı öteki çağrılardan uzun sürer. Kiracı kullanıcının adını değiştirir ve bütün oturumlarını kapatır.

- Bu çağrının bekleme süresi `IDENTITY_SYNC_ANONYMIZE_TIMEOUT` ayarındadır.
- Varsayılan değer 30 saniyedir. En büyük değer 80 saniyedir.
- Öteki çağrılar `IDENTITY_SYNC_HTTP_TIMEOUT` ayarını kullanır. Bu ayarın varsayılanı 10 saniyedir.

Varsayılan değeri ölçüm belirledi:

- 22 Kasım 2026 Pazar günü boş bir kiracı sitesinde ölçüm yapıldı. Sitede ERPNext ve `platform_core` kuruluydu.
- 15 örnek kullanıcı tek tek anonim yapıldı. Her kullanıcının 5 iş kaydı vardı.
- Kiracının kendi işi ortanca 1,8 saniye sürdü. En uzun iş 2,5 saniye sürdü.
- Son MVP testinde makine çok yüklüydü. Aynı iş orada yaklaşık 12 saniye sürdü.
- 30 saniye bu en kötü ölçümün iki buçuk katıdır.

Silme isteğinin toplam süresi de sınırlıdır:

- İstek tek bir son an taşır. Son an `IDENTITY_SYNC_ANONYMIZE_TIMEOUT` sonra gelir.
- Adres çözümü, bağlantı kurulumu ve TLS kurulumu bu son anı aşmaz.
- İş kilidi beklemesi, veritabanı beklemesi, ağ okumaları ve yeniden deneme araları da bu son anı aşmaz.
- Veritabanı beklemesi üç parçadan oluşur: ortak bağlantı, yazmanın başlaması ve yazmanın kaydı. Üç bekleme birlikte bu son anı aşmaz.
- Kayıt için süre kalmadıysa servis yazmayı geri alır.
- Sonuç kayıtları ortak bir son an kullanır. Bu son an ilk son andan 5 saniye sonra gelir. Bütün kayıtlar birlikte bu süreyi aşmaz.
- Varsayılan ayarlarla servis en geç 35 saniyede cevap verir. En büyük ayarla bu süre 85 saniyedir.
- Press en çok 90 saniye bekler. Press zaman aşımında müşteriye "silme sürüyor" der.
- İş kilidi zamanında boşalmazsa servis 503 ve `busy` döner. Bu durumda iş başlamaz.

Bir adım yarıda kalabilir. Örneğin hedefin cevabı gecikir. O zaman servis şunu yapar:

1. Servis işi bekleme kuyruğuna yazar. Sonuç belli değilse durum `unknown` olur.
2. Silme işinin her adımı tekrar edilebilir. Aynı kimlik için yinelenen çağrı aynı cevabı alır.
3. Servis bu yüzden yarım kalan adımı yeniden çağırır. Servis kimlik listesinden sonuç çıkarmaz.
4. Anonim yapma adımı yalnız HTTP 200 cevabıyla biter. Cevapta `anonymized` ve `found` mantıksal değer olmalıdır.
5. Kimliği bilmeyen hedef 200 ile `found: false` döner. 404 cevabı sonuç sayılmaz ve iş `unknown` kalır (O-43).
6. Cevapta alan eksikse ya da alanın türü yanlışsa da iş `unknown` kalır.
7. Adım bitince iş sonraki adımdan sürer. Son adımda Keycloak kullanıcısı silinir.

Servis işi iki yerde sürdürür:

- Press aynı silme isteğini yeniden gönderdiğinde.
- Servis `/v1/events` ucunda bir olay işlediğinde. Olay başka bir kullanıcıya ait olabilir.

Her yeniden deneme için sayı ve ara sınırı vardır. Bu sınırlar iki yolda da geçerlidir:

- Servis bir iş için en fazla 5 deneme sayar. Zaman aşımı da sayılır.
- Kiracı sitesi HTTP 409 ile `AnonymizationPending` dönerse kayıtların güncellenmesi sürüyor.
  Servis işi `unknown` durumunda tutar. Bu yanıt deneme sayısını değiştirmez.
- İki deneme arasında en az 30 saniye geçer.
- Sınırlar kesin bir hatadan sonra da geçerlidir.
- Sınır dolarsa servis hedefi çağırmaz. Cevap işin kuyruktaki durumunu verir: `dead_lettered` ya da `unknown`.
- İnsan işi `--include-unknown` ile işletirse sınırlar uygulanmaz. Onaylı mutabakat da insan kararıdır ve sınırları uygulamaz.
- Bütün adımlar bitmiş ve yalnız son kayıt eksikse sınır yoktur. Bu durumda hedefe çağrı gitmez.

Olay yolunun ek sınırları şunlardır:

- Olay yolu tek bir son an taşır. Son an olay işlendikten 5 saniye sonra gelir.
- Kuyruk okuması, iş ayırma, bağlantılar, ağ okumaları ve yeniden deneme araları bu son anı aşmaz.
- Sonuç kayıtları silme isteğindeki gibi ortak bir son an kullanır.
- Veritabanı yalnız şu anda denenebilecek işleri seçer. Bir olay en çok 3 iş okur. Uzun kuyruk baştan sona okunmaz.
- Kuyruk sorgusu da son anda durur. Uygun iş bulamasa bile süreyi aşmaz.
- Servis hedefi çağırırken iş kilidini tutmaz. Böylece elle çalışan komutlar beklemez.
- Servis yazma isteklerini sırayla işler. Bu yüzden 5 saniyelik sınır öteki yazmaları da korur. Okuma istekleri bu sırayı beklemez.

Aynı iş için iki çağrı aynı anda çalışmaz:

- Servis her denemeden önce işi kendine ayırır.
- Ayırma ve tamamlanma denetimi aynı veritabanı adımındadır. Başka bir süreç işi bitirdiyse servis işi yeniden çalıştırmaz.
- İşi başka bir süreç ayırdıysa servis o işe dokunmaz. Cevap işin kuyruktaki durumunu verir.
- Servis her dış yazmadan önce ayırmayı uzatır. Ayırma o andan `IDENTITY_SYNC_ANONYMIZE_TIMEOUT` artı 30 saniye sürer.
- Bir adımın her yeniden denemesi de yeni bir yazmadır. Örneğin 409 cevabından sonraki deneme ayırmayı yeniden uzatır.
- Böylece ayırma geç başlayan son çağrıyı da kapsar.
- Sonuç belirsizse ayırma hemen kalkmaz. Hedef son çağrı üzerinde hâlâ çalışıyor olabilir. Bu sürede ikinci çağrı gitmez.
- Ayırma bu sürenin sonunda kendiliğinden biter. Böylece çöken bir süreç işi kilitli bırakmaz.
- Hedef bu süreden de uzun çalışırsa nadiren ikinci bir çağrı gidebilir. Bu çağrı veriyi bozmaz. Hedef aynı kimlik için aynı sonucu verir ve satır kilidi alır.

Servis zamanlanmış iş kurmaz. Denemeler biterse iş kuyrukta kalır. İnsan o zaman hedefi denetler. Sonra işi `--include-unknown` ile yeniden işletir.

Yayına alma sırası ve izleme kuralları şunlardır:

- Servis ve kiracı uygulaması ayrı yayına alınıyorsa önce bu servis, sonra kiracı uygulaması güncellenir. Eski servis 409 `AnonymizationPending` yanıtını tanımaz ve 5 deneme hakkını tüketir.
- Kiracıdaki güncelleme yavaşsa iş `unknown` durumunda ve `AnonymizationPending` hatasıyla kuyrukta bekler. Yeni bir olay ya da yeni silme isteği gelince iş kendiliğinden sürer.
- Kuyrukta bekleyen `AnonymizationPending` işleri `GET /metrics` (`identity_sync_dead_letters{state="unknown"}`, `IdentitySyncDeadLetterBacklog`, `IdentitySyncDeadLetterStale`) ve `GET /v1/dead-letters` üzerinden izlenir.

## Hesap silme yolları

Bu tablo silme akışının bütün yollarını gösterir. Her satırı `tests/test_deletion_paths.py` dosyasındaki bir test sınar. Testin adı `test_row_` ile ve satır numarasıyla başlar. Her test gerçek HTTP girişini kullanır.

Hiçbir satırda yanıt hesabın ham Keycloak kimliğini göstermez. Yanıt yalnız iş kimliğini gösterir. Her test bunu da denetler.

| Satır | Giriş | Keycloak okuması | Yazma isteği | Kayıt durumu |
| --- | --- | --- | --- | --- |
| 1 | Press isteği | Okuma yok | Beş adım | İş bitti |
| 2 | Press isteği, 4. adım hata verir | Okuma yok | 1., 2. ve 3. adım | İş kuyrukta |
| 3 | İkinci Press isteği | Okuma yok | Yok | İş bitti |
| 4 | Silme olayı, iş bitmiş | Kullanıcı yok | Yok | İş bitti |
| 5 | Silme olayı, iş yok | Kullanıcı yok | 2., 3. ve 4. adım | İş bitti |
| 6 | Silme olayı, iş yarım | Kullanıcı yok | Yalnız kalan adım | İş bitti |
| 7 | Silme olayı | Okuma hatası | Yok | Olay kuyrukta |
| 8 | Silme olayı | Kullanıcı var | Yalnız kapatma | Olay bitti, iş açılmadı |
| 9 | Kuyruktaki olayın önizlemesi | Kullanıcı yok | Yok | Olay kuyrukta |
| 10 | Kuyruktaki olayın önizlemesi | Kullanıcı kapalı | Yok | Olay kuyrukta |
| 11 | Kuyruktaki olayın önizlemesi | Okuma hatası | Yok | Olay kuyrukta |
| 12 | Kuyruk listesi | Okuma yok | Yok | Olay kuyrukta |
| 13 | Onaylı yeniden deneme | Önce kapalı, yürütmeden sonra yok | Yalnız kapatma | Olay bitti, iş açık |
| 14 | Onaylı yeniden deneme | Önce yok, yürütmeden sonra var | 2., 3. ve 4. adım | İş bitti |
| 15 | Onaylı yeniden deneme | Onaydan sonra değişti | Yok, yanıt 409 | Olay kuyrukta |
| 16 | Silme olayı, iş bitmiş | Okuma hatası | Yok | İş bitti, olay kuyruğa girmez |
| 17 | Mutabakat, olay hiç gelmedi | Kullanıcı listede yok | 2., 3. ve 4. adım | İş bitti |
| 18 | İş biter, eski kayıtlar var | Okuma yok | Beş adım | Hiçbir kayıt kimliği tutmaz |
| 19 | İş biter, kayıt yazması hata verir | Okuma yok | Yeniden denemede yok | İş bitti, hiçbir kayıt kimliği tutmaz |
| 20 | Onaylı yeniden deneme, kuyrukta iş ve aynı kullanıcının eski olayı var | Okuma yok | Yalnız işin kalan adımları | İş bitti, eski olay yeniden kaydedilmez |
| 21 | İş bittikten sonra aynı hesabın başka olayı gelir | Okuma yok | Yok | Olay kaydedilmez, hiçbir kayıt kimliği tutmaz |

Adımlar şunlardır:

1. Keycloak kullanıcısını kapatma.
2. Press kullanıcısını kapatma.
3. Kiracıda kapatma ve telefon kurulumlarını iptal.
4. Press'te ve kiracıda anonim yapma.
5. Keycloak kullanıcısını silme.

- 8. satırda servis hiçbir şeyi anonim yapmaz. Çünkü Keycloak kullanıcının durduğunu söyler.
- 13. ve 14. satırda plan, onaylandığı kaydın altında kalır. Yürütme Keycloak'ı yeniden okumaz.
- 17. satırda fark listesi kullanıcıyı Keycloak kimliğiyle anar. Sözleşme bu alanı mutabakat okuru için tanımlar. Önizleme ve sonuç iş kimliğini gösterir.
- 19. satırda bitiş kaydı ve kimlik temizliği tek kayıt işlemidir. Yazma başarısız olursa iş bitmiş sayılmaz.
- 20. satırda servis her olaydan önce kaydın hâlâ kuyrukta olduğunu veritabanından doğrular. Bellekteki kopyayı çalıştırmaz.
- 16. ve 21. satırda servis hesabın silindiğini yalnız işin anahtarlı özetinden bilir. Geç gelen olayı çalıştırmaz ve kaydetmez.
- Silme işi kuyrukta ya da bitmişse o hesabın öteki olayları da yanıtta hesap kimliğini göstermez.

## Olay dinleyici eklentisi

Keycloak olayları kimlik-realm işinin kurduğu eklentiden gelir. Eklenti olayı imzalar ve `POST /v1/events` ucuna gönderir.

- Eklentinin imza kodu bu servisin alıcısıyla denendi. `tests/test_server.py` içindeki `ForkedListenerTest` sınıfı eklentinin ürettiği bir imzayı sabit veri olarak taşır.
- İmza anahtarı en az 16 karakter olmalıdır. Eklenti de daha kısa anahtarı reddeder.

## Oturum kapatma

Kullanıcı bir telefon kurulumunu iptal edince kiracı sitesi `POST /v1/sessions/revoke` ucunu çağırır. Gövde `sid` ve `subject` alanlarını taşır.

- Servis kiracıyı belirtecin `azp` değerinden bulur. Örneğin `site-tenant1-service` istemcisi `kiraci1` kiracısıdır.
- Her kiracının iki istemcisi vardır. `site-kiraci1` yalnız tarayıcı girişi içindir ve servis hesabı yoktur. `site-tenant1-service` yalnız servis hesabıdır.
- Tarayıcı istemcisi hiçbir listeye yazılamaz. Yazılırsa servis açılmaz ve nedeni söyler.
- Tarayıcı istemcisinin `azp` değeriyle gelen belirteç her uçta 401 alır.
- Kullanıcı o kiracının kuruluşuna üye değilse servis 403 döner.
- Servis yalnız o kullanıcının oturum listesindeki oturumu siler. Yenileme belirteci de geçersiz olur.
- Uç tekrar edilebilir. Oturum zaten kapalıysa servis yine 200 döner.
- Ucu yalnız `IDENTITY_SYNC_SESSION_AZP` listesindeki istemci çağırabilir. Bu liste kiracı sitelerinin servis istemcilerini taşır.
- Yeni kiracı eklerken istemcisini bu listeye de yazın. Yazmazsanız o kiracı oturum kapatamaz.
- Bu istemciler öteki uçları çağıramaz.

## Giriş ürünü okumaları (`atonota_login`)

Kiracı sitesi bu iki ucu giriş ekranı ve hesap sayfası için çağırır (AJA-459).

1. `GET /v1/login-providers` giriş platformlarını listeler. İstek kişi adlandırmaz.
2. `POST /v1/linked-accounts` bir üyenin bağlı platformlarını listeler. Gövde `{"subject": "..."}` biçimindedir.

Kurallar şunlardır:

- Yalnız kiracı sitesinin servis istemcisi çağırabilir. Liste `IDENTITY_SYNC_SESSION_AZP` ayarıdır.
- Servis kiracıyı belirtecin `azp` değerinden bulur. Gövde kiracıyı seçemez.
- Liste genel platformları ve kiracının kendi kurumsal platformunu taşır.
- Sırrı olmayan, kapalı ya da gizli genel platform listeye girmez.
- Yanıt yalnız `alias`, `display_name`, `linked` ve yerel giriş sayısını taşır.
- Servis platform listesini 30 saniye tutar. Bağlı hesap listesini hiç tutmaz.
- Kayıt yalnız uç adını, `azp` değerini ve sonucu yazar.

Servis bu iş için Keycloak'ta `view-identity-providers` rolünü taşır.

## Giriş ürününde bağ kaldırma

Kiracı sitesi bu ucu hesap sayfası için çağırır (AJA-473).

`POST /v1/linked-accounts/unlink` bir üyenin tek platform bağını kaldırır. Gövde `{"subject": "...", "provider": "google"}` biçimindedir.

Kurallar şunlardır:

- Çağıran istemci ve kiracı kuralları okuma uçlarıyla aynıdır.
- Platform kiracının listesinde olmalıdır. Liste dışındaki platform 400 alır.
- Bağ son giriş yoluysa servis bağı silmez. Yanıt 409 olur. Hata kodu `last_sign_in_method` olur.
- Parola ve geçiş anahtarı giriş yolu sayılır. Tek kullanımlık kod sayılmaz.
- Bağlı olmayan platform hiçbir şeyi değiştirmez. Yanıt 200 olur.
- Yanıt `POST /v1/linked-accounts` yanıtıyla aynı biçimdedir.
- Kayıt platform adını ve kişiyi yazmaz.

Servis bu iş için Keycloak'ta `manage-users` rolünü kullanır. Bu rol zaten vardır.

## Yetki tablosu

Bu tablo her ucu her çağıran türüyle gösterir. Tabloyu `tests/test_access_matrix.py` dosyası gerçek HTTP girişinden sınar. Reddedilen hiçbir çağıran hedefe yazmaz. Test bunu da denetler.

| Uç | Belirteçsiz | Listede olmayan istemci | Yanlış `azp` | Yanlış `aud` | Süresi dolmuş | Başka kiracının istemcisi | Doğru istemci |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `POST /v1/reconcile`, önizleme | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/reconcile`, yürütme | 401 | 401 | 403 | 401 | 401 | 403 | Kabul |
| `GET /metrics` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `GET /v1/dead-letters` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/dead-letters/replay`, önizleme | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/dead-letters/replay`, yürütme | 401 | 401 | 403 | 401 | 401 | 403 | Kabul |
| `POST /v1/deletions/replay`, önizleme | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/deletions/replay`, yürütme | 401 | 401 | 403 | 401 | 401 | 403 | Kabul |
| `GET /v1/operations` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/operations/{kimlik}/resolve` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/invitations`, önizleme | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/invitations`, yürütme | 401 | 401 | 403 | 401 | 401 | 403 | Kabul |
| `POST /v1/sessions/revoke` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `GET /v1/login-providers` | 401 | 401 | 403 | 401 | 401 | 200, kendi listesi | 200 |
| `POST /v1/linked-accounts` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/linked-accounts/unlink` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/recovery-key-removals` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/trial-signups` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `GET /v1/deletion-outcomes` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/account-deletions` | 401 | 401 | 403 | 401 | 401 | 403 | 200 |
| `POST /v1/events` | 401 | 401 | 401 | 401 | 401 | 401 | 202, imzayla |
| `GET /healthz` | 200 | 200 | 200 | 200 | 200 | 200 | 200 |

- “Kabul” şu demektir: istek yetki denetimini geçer ve işleyiciye ulaşır. Testte bu satırlar eski bir özet gönderir ve 409 alır. Sonuçlandırma testi kendi kuruluşuna ait kayıt için 200 alır. Olmayan kayıt ayrıca 404 alır.
- Tarayıcı istemcisi (`site-kiraci1`) hiçbir listede değildir. Bu yüzden “Listede olmayan istemci” sütunundaki gibi her belirteçli uçta 401 alır. Test bunu ayrı bir sütun olarak sınar.
- “Yanlış `azp`” listede olan ama bu uç için yetkisi olmayan istemcidir. Örneğin önizleme istemcisi yürütme isterse 403 alır.
- Yanlış `aud` ve süresi dolmuş belirteç sütunları gerçek `oidc_verify` kitaplığını ister. Kitaplık yoksa bu iki sütunun testi atlanır.
- Olay ucu belirteç kabul etmez. Yalnız imzayı kabul eder. Bozuk imza, eski zaman damgası ve ikinci kez kullanılan imza 401 alır.
- Sağlık ucu kimlik istemez. Yanıt yalnız servisin ayakta olduğunu söyler.
- Platform listesi ucunda her kiracı kendi listesini alır. Başka kiracının istemcisi de 200 alır. Ama yanıtta yalnız o kiracının platformları olur. Başka kiracının kurumsal platformu yanıta girmez.
- Bağlı hesap ucunda kişi çağıran kiracının üyesi olmalıdır. Üye değilse ya da kişi yoksa yanıt 403 olur.
- Mutabakat, kuyruk yeniden işletme ve işlem listesi bütün platformu kapsar. Bu yüzden tek kiracıya bağlı değildir. Bu uçlar yalnız operatör listesindeki istemciye açıktır. Kiracı ve önizleme istemcileri 403 alır.

## İstek sınırı

Bir istemci adresi bir dakikada en çok 600 istek gönderebilir. Sınırı `IDENTITY_SYNC_RATE_LIMIT` ayarı değiştirir.

- Sınır aşılınca servis 429 ve `rate_limited` döner. Servis o isteğin gövdesini okumaz.
- Sınır belirteç istemeyen uçları da kapsar. Bunlar `/healthz` ve `/v1/events` uçlarıdır.
- Sayaç bellekte durur ve dakika bitince sıfırlanır.

## Kimlik denetimi

- Olay ucu imza ister. İmza HMAC-SHA256 ile üretilir.
- İmza üç parçayı kapsar: zaman damgasını, kipi ve gövdeyi. Kip `execute` ya da `preview` olur.
- Zaman damgası `X-Identity-Sync-Timestamp` başlığında gelir. Servis en çok 300 saniyelik farkı kabul eder.
- Aynı imza yalnız bir kez geçer. Önizleme imzası yürütmede geçmez.
- Öteki uçlar Keycloak servis belirteci ister. Servis belirteci ortak `oidc_verify` kitaplığıyla doğrular.
- `oidc_verify` kurulu değilse servis bu uçlardaki her isteği reddeder.
- İki istemci listesi de boşsa servis yine her isteği reddeder.
- Servis bir isteğin başlığını ve gövdesini en çok 10 saniye bekler. Yavaş istemci sunucuyu tutamaz.

Keycloak kendi olay biçiminde realm'in iç kimliğini gönderir. Realm adını göndermez. Servis bu kimliği `IDENTITY_SYNC_REALM_ID` ayarıyla karşılaştırır.

## Kişisel veri

Proje kaydı Keycloak kullanıcı kimliğini kişisel veri sayar. Servisin kayıt dosyası bu kimliği tutar. E-posta ve ad tutmaz.

| Kayıt | Tutulan alan | Saklama süresi | Silme yolu |
| --- | --- | --- | --- |
| Bekleme kuyruğu | Olaydaki kullanıcı kimliği | Olay işlenene kadar | Olay işlenince servis satırı siler |
| İşlem günlüğü | Davet edilen kullanıcının kimliği | İşlem bitene ya da çözülene kadar | Servis alanı boşaltır |
| Bütün kayıtlar | Hesabı silinen kullanıcının kimliği | Silme işi bitene kadar | Silme işi bitince servis kalan alanları boşaltır |
| İşlenen olaylar ve onaylar | Yalnız olay, iş ve onay kimliği | Süresiz | Kullanıcı kimliği taşımaz |

- Silme işinin kimliği hesabın anahtarlı özetidir. Kimlikten kullanıcı bulunamaz.
- Hata kaydı yanıt gövdesini taşımaz. Yalnız adımı ve durum kodunu taşır.
- Günlük e-posta, belirteç ve oturum kimliği yazmaz.
- Mutabakat raporu e-posta taşımaz. Kullanıcıyı Keycloak kimliğiyle anar.

## Eksik işlerin kanıtları

### Olay alıcısının canlı denemesi

22 Kasım 2026 Pazar günü gerçek Keycloak olay eklentisiyle deneme yapıldı.
Geçerli olay 202 aldı. Bozuk imza ve eski zaman damgası 401 aldı.
Deneme `48974c6` kaydında belgelendi. Press ve kiracı hedefleri bu denemede sahtedir.
Güncel otomatik kontroller `tests/test_server.py` dosyasındadır:

- `test_signature_made_by_the_fork_is_accepted`
- `test_broken_fork_signature_is_rejected`
- `test_old_fork_timestamp_is_rejected`

Bu testler canlı ortam denemesinin yerine geçmez. Canlı ortam bu çalışma sırasında yeniden açılmadı.

### Oturum kapatma

`POST /v1/sessions/revoke` ucu uygulanmıştır. Sözleşme `contracts/identity_sync.openapi.yaml` dosyasındadır.
`tests.test_server_accounts.SessionRevokeTest` sınıfı kendi üyeliğini, başka kiracıyı ve başka kullanıcının oturumunu sınar.
Kapalı oturum için tekrar istek 200 alır. Başka kiracıya ait kullanıcı için istek 403 alır.

### Hesap silme

`POST /v1/account-deletions` ucu uygulanmıştır. Yalnız Press bu uca erişir.
Servis yeni giriş zamanını doğrular. İşi ilk yazmadan önce kaydeder.
`tests.test_server_accounts.AccountDeletionEndpointTest` sınıfı bu kuralları sınar.
`tests.test_deletion_paths.DeletionPathsTest` sınıfı hata sonrası devam etmeyi ve tekrarlanan isteği sınar.

### Telefon kurulumlarını iptal etme

Servis, kullanıcı kapatılınca `platform_core.api.mobile.revoke_user_installations` ucunu çağırır.
Çağrı `identity_sync/sites.py` dosyasındaki `revoke_user_installations` işlevindedir.
`tests/test_pipeline.py` dosyasındaki `test_disabled_user_loses_the_phone_installations` testi iki kurulumun kaldırıldığını doğrular.
Bu test sahte kiracı kullanır. Telefon sunucusunun iç uygulaması bu paketin kapsamı dışındadır.

## Testler

Testleri `identity/identity_sync` klasöründe çalıştırın:

```bash
python3 -I -W error -m unittest discover -s tests -t .
```

Testler ağa çıkmaz. Sahte sunucular Keycloak, Press ve kiracı sitesi yerine geçer. Örnek kullanıcılar uydurmadır ve `example.test` alan adını kullanır.

Bu komut 16 testi atlar. Atlanan testler gerçek belirteç doğrulamasını sınar ve `oidc_verify` kitaplığını ister. Kitaplık `libs/oidc_verify` klasörüne gelince şu komutu çalıştırın:

```bash
PYTHONPATH=../../libs/oidc_verify/src uv run --no-project --with 'pyjwt>=2.13,<3' --with 'cryptography>=50,<51' python -m unittest discover -s tests -t .
```

Bu komutta hiçbir test atlanmamalıdır. Testler RSA anahtarını kendisi üretir.

## Container

Servisin container dosyası bu klasördeki `Dockerfile` dosyasıdır. İmaj servisi `oidc_verify` kitaplığıyla kurar.

Kitaplık `libs/oidc_verify` klasöründedir. Bu yüzden derlemeyi `backend` klasöründen başlatın:

```bash
docker --context colima-factory build -f identity/identity_sync/Dockerfile -t fs-identity-sync .
```

- Temel imaj özetiyle sabitlidir. Sürüm Python 3.14'tür.
- Derleme `oidc_verify` kitaplığını içe aktaramazsa durur.
- Servis container içinde `identity` kullanıcısıyla çalışır. Bu kullanıcı yönetici değildir.
- Kayıt dosyası `/data` biriminde durur.
- İmaj hiçbir ayar ve sır taşımaz. Ayarları çalıştırırken ortam değişkeniyle verin. Adlar `.env.example` dosyasındadır.
- Container bütün ağ arayüzlerini dinler. Portu ana bilgisayarda yalnız `127.0.0.1` adresine bağlayın.

`oidc_verify` kitaplığı anahtar adresi için düz `http` kabul etmez. Tek istisna `localhost` ve geri döngü adresidir.

- `IDENTITY_SYNC_KEYCLOAK_INTERNAL_URL` ayarı `https` ile başlamalıdır ya da `localhost` adresini göstermelidir.
- Adres bu kurala uymazsa servis açılmaz. Servis nedeni tek satırla yazar ve 2 koduyla çıkar.
- Örneğin `http://keycloak:8080` adresi reddedilir.

Bu imaj 22 Kasım 2026 Pazar günü `colima-factory` profilinde derlendi ve ağsız denendi. Deneme imajı ve container'ı sonra silindi.

## Performans ölçümü
### Aynı anda gelen istekler

Sunucu her isteği ayrı bir iş parçacığında çalıştırır. İş parçacığı, aynı anda yürüyen ayrı bir iş koludur.

- Okuma uçları birbirini ve yazmaları beklemez. Okuma uçları şunlardır: `/healthz`, `GET /v1/login-providers`, `POST /v1/linked-accounts`, `GET /v1/dead-letters`, `GET /v1/operations` ve `GET /v1/deletion-outcomes`.
- Öteki bütün uçlar yazma ucudur. Yazma uçları ortak bir kilitle sırayla çalışır.
- Örneğin Keycloak bir oturum silmeyi 3 saniye geciktirebilir. Bu sırada giriş yolları okuması yine hemen döner.
- Aynı anda en çok 16 iş parçacığı çalışır. Sınırı `server.py` içindeki `MAX_REQUEST_THREADS` değeri belirler.
- Sınırdan fazla istek gelirse fazla istekler bağlantı kuyruğunda bekler. Bir iş parçacığı boşalınca sıradaki istek çalışır.
- Kilidi bekleyen yazma isteği iş parçacığı sınırına sayılmaz. Bu yüzden bekleyen yazmalar okumaları durdurmaz.
- Aynı anda en çok 64 yazma isteği kilidi bekler. Fazladan gelen yazma isteği 503 `busy` yanıtı alır. İstemci isteği sonra yeniden gönderir.
- Sunucu kapanırken kilidi bekleyen yazma başlamaz. Bu istek de 503 `busy` yanıtı alır.
- Her iş parçacığı kendi SQLite bağlantısını açar. İstek bitince sunucu bu bağlantıyı kapatır.
- `:memory:` veritabanı yalnız testte kullanılır. Bu veritabanında bütün iş parçacıkları tek bağlantıyı sırayla kullanır.
- `tests.test_cc_p191` testi bu üç davranışı sahte Keycloak ile sınar. Test ağa çıkmaz.

Bağlantı kuyruğunun sınırı 128 olarak ayarlanır.
Bu kuyruk, aynı anda gelen 20 bağlantıya yer bırakır.
Python sunucusunun varsayılan sınırı 5 olduğunda bağlantılar yanıt gelmeden kopabilir.
`tests.test_connection_queue` testi, sunucu beklerken 20 bağlantı açar. Sonra her bağlantıda 200 yanıtını doğrular.
Bu test, performans testinin hata ve süre sınırlarını değiştirmez.

Proje kaydının O-31 kararı iki sınır koyar. Okuma ucunda p95 en çok 500 milisaniyedir. Yazma ucunda p95 en çok 1 saniyedir. p95, çağrıların yüzde 95'inin altında kaldığı süredir.

Ölçümü elle başlatın. Şu sırayı izleyin:

1. Bu klasöre geçin.
2. Komutu çalıştırın. Komut sonucu bir dosyaya yazar:

   ```bash
   python3 -m tests.measure > olcum-sonucu.json
   ```

3. Komutun çıkış kodunu denetleyin. 0 kodu, bütün uçların sınırın altında kaldığını gösterir. 1 kodu, bir sınırın aşıldığını ya da bir isteğin hata verdiğini gösterir.
4. `olcum-sonucu.json` dosyasını açın. `endpoints` listesindeki her satır bir ucun sonucudur.
5. Her uç için şu değerleri durum dosyasına tablo olarak yazın: `endpoint`, `kind`, `calls`, `p95_ms`, `limit_ms`, `errors`, `concurrent_errors` ve `concurrent_requests`.
6. Tablonun altına ölçüm gününü, Python sürümünü ve `passed` değerini yazın.
7. `olcum-sonucu.json` dosyasını silin. Bu dosya depoya girmez.

Proje kaydının O-31 kararı sonucun durum dosyasına yazılmasını ister. Durum dosyası `.pane/prompts/durum.md` yolundadır.

- Komut zamanlanmaz. Yalnız siz başlatınca çalışır.
- Bu servis bir Frappe sitesi değildir. Geliştirme kurulumu, gerçek HTTP sunucusu ile sahte Keycloak, Press ve kiracıdır. Komut bu kurulumu açar. Ağa çıkmaz.
- Örnek veri 200 uydurma kullanıcıdır. Liste uçları için kuyrukta 50 olay ve günlükte 50 açık işlem vardır.
- Komut sözleşmedeki her ucu ölçer. Her ucu 50 kez sırayla, sonra 20 kez aynı anda çağırır.
- Önizleme ve yürütme biçimi olan uç iki biçimde de ölçülür. Önizleme okuma, yürütme yazma sayılır.
- Komut sonucu JSON olarak yazar. Bir sınır aşılırsa ya da bir istek hata verirse 1 koduyla çıkar.
- Sayıları `--samples`, `--concurrency` ve `--users` seçenekleri değiştirir.
- Tam ölçüm dakikada 600 istekten fazlasını gönderir. Komut bu yüzden istek sınırını ölçüm süresince yükseltir. Rapor bunu `rate_limit_raised` alanında yazar.

Bir test, komutun sözleşmedeki bütün uçları ölçtüğünü denetler. Yeni bir uç eklenip ölçüme eklenmezse test başarısız olur.

Sonucu okurken şunları bilin:

- Süre istemcide ölçülür. Yani sunucu süresine yerel ağ gidiş dönüşü eklenir.
- Sahte hedefler hemen yanıt verir. Sayılar bu servisin maliyetini gösterir. Keycloak, Press ve kiracı sitesinin süresini göstermez.
- Mutabakat ve yeniden işletme uçları aynı anda tek onaylı planı yürütür. Aynı önizleme için verilen 20 onaydan biri çalışır. Ötekiler 409 alır ve hiçbir şey yazmaz. Rapor bunları hata saymaz, `concurrent_conflicts` alanında verir.
- Rapor, 20 istek aynı anda gelince bir isteğin bekleme süresini `concurrent_wait_p95_ms` alanında verir. Bu alan sınırla karşılaştırılmaz.
- Okuma uçları aynı anda çalışır. Okumada bu süre çoğunlukla tek isteğin süresine yakındır.
- Yazma uçları sırayla çalışır. Yazmada bu süre önceki yazmaların bekleme süresini de içerir.
- İş parçacığı sınırını aşan istek, boş bir iş parçacığını da bekler.

## Container doğrulaması

22 Kasım 2026 Pazar günü mevcut `Dockerfile` yeniden derlendi.
Çalışma dizini `backend` oldu. Komut şuydu:

```bash
docker --context colima-factory build -f identity/identity_sync/Dockerfile -t fs-identity-sync:handoff .
```

İmaj Python 3.14.10 ve `oidc_verify` 0.1.0 ile açıldı.
İmajda PyJWT 2.15.1 ve cryptography 50.0.2 vardı.
Ağ erişimi kapalı deneme container'ında `/healthz` isteği 200 döndü.
Deneme container'ı, geçici birimi ve imaj etiketi iş bitince silindi.
Bu kontrol, canlı Press ve kiracı uyumunu doğrulamaz.

## Canlı olay alıcısı doğrulaması

22 Kasım 2026 Pazar günü ayrı bir Keycloak örneği açıldı.
Deneme, `fs-keycloak-atonota:dev-5070` imajındaki gerçek olay eklentisini kullandı.
Keycloak, deneme kullanıcısının oluşturulma olayını çalışan identity-sync sunucusuna gönderdi.
Sunucu gerçek imzayı ve realm kimliğini kabul etti. Yanıt 202 oldu.

Aynı gerçek olayla iki ret denemesi yapıldı:

1. İmza bozulunca sunucu 401 döndü.
2. Sunucu saati 601 saniye ilerletilince sunucu 401 döndü.

Deneme ayrı, dış erişimi kapalı bir ağda çalıştı. Bilgisayara port açılmadı.
Deneme bitince iki container, geçici birimler ve deneme ağı silindi.
Press ve kiracı hedefleri bu denemede sahtedir.
Bu sonuç bütün servislerin birlikte canlı çalıştığını göstermez.

## Bilinen eksikler

Bu maddeler bilerek bırakılan eksiklerdir. Her biri bir teknik borçtur. `BORC(mvp)` işareti, eksiğin MVP seviyesini tamamlamayı engellediğini gösterir.

- `BORC(mvp)`: Servis canlı Keycloak, Press ve kiracıyla birlikte denenmedi. Gerçek Keycloak eklentisinin olay gönderimi ayrıca doğrulandı. Etki: Sahte hedeflerin kaçırdığı bir uyumsuzluk üretimde ortaya çıkabilir. Sorumlu: integration-e2e işi. Kapanma koşulu: Uçtan uca test gerçek servislerle geçer.
- `BORC(mvp)`: Bu servisin testleri ve biçim denetimi CI'da koşmaz. Etki: Bozulma yalnız elle çalıştırılan testte görülür. Sorumlu: DevOps sorumlusu. Kapanma koşulu: CI bu klasörün testlerini her değişiklikte koşar.
