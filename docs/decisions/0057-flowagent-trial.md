# Karar notu 0057: FlowAgent örnekleri ve HUF'ta kurulum

Karar tarihi 2 Ocak 2027 Cumartesi günüdür. Bu not CC-P397 işi içindir.

## Soru

Hangi hazır FlowAgent akış örneği işimize yarar? Bu örnek HUF'ta nasıl kurulur?

FlowAgent, Frappe için görsel akış kurma uygulamasıdır. HUF, CC-P396 ile bağlanan ayrı akış hizmetidir.
Bu not FlowAgent'ı ürüne eklemez. Yalnız örnekleri inceler.

## Sürüm ve kaynak

| Uygulama | Sürüm | Git kaydı | Kaynak | Lisans |
| --- | --- | --- | --- | --- |
| FlowAgent | 0.5.8 | `ba6d09a0304a515195b22ecc6b1b3ad0598efade` | https://github.com/MirzaAreebBaig/Frappe-FlowAgent | MIT |
| HUF | 1.0.0-beta.13 | `f579de2d310fe98c945c16c6fa8d15686001621e` | https://github.com/tridz-dev/huf | AGPL-3.0 |

- Hazır örnekler `flowagent/public/js/flowagent.js` dosyasındadır. Dosyada 24 örnek vardır.
- FlowAgent 0.5.8, Frappe için `>=15.0.0,<16.0.0` ister. Corecore Frappe 16 kullanır. Uygulama bu yüzden sitemize kurulmaz.
- Lisans MIT olduğu için örnek fikri serbestçe kullanılabilir. Kod kopyalanmaz. Akış HUF'ta yeniden kurulur.

## Deneme sitesi

“cc-p397” deneme sitesi gerçek veri taşımaz. Canlı veriye bağlanmaz.
Bu ortamda Frappe kurulumu yoktur. Site, CC-P363 deneme sitesi taklidiyle temsil edildi.
Gerçek FlowAgent kurulumu `not_run` durumundadır.

## Yönetici yetkisi bulgusu

FlowAgent webhook ve zamanlı işleri yönetici hesabıyla çalıştırır:

- `flowagent/api/webhook.py` işi `user="Administrator"` ile kuyruğa atar.
- `flowagent/triggers/schedule_dispatcher.py` zamanlı işi de `user="Administrator"` ile kuyruğa atar.
- `flowagent/engine/__init__.py` bu kullanıcıya `frappe.set_user` ile geçer.

Corecore'da uzman, oturum açan kullanıcı olarak çalışır (CC-P368).
Bu yüzden yönetici kimliği bildiren uzman kaydı artık reddedilir.
Kural `platform_core/ai/specialist_access.py` içindeki `refuse_admin_identity` işlevindedir. Kayıt defteri onu her uzman bildiriminde çağırır.
Ret nedeni hata günlüğüne “administrator rights” olarak yazılır.

## İncelenen örnekler

### AI Support Ticket Triage

- Kaynak: https://github.com/MirzaAreebBaig/Frappe-FlowAgent/blob/ba6d09a0304a515195b22ecc6b1b3ad0598efade/flowagent/public/js/flowagent.js
- Akış: Yeni Issue kaydında öncelik, ekip ve duygu çıkarılır. Sonuç kayda yazılır.
- Karar: Kullanılır.
- Gerekçe: Sınıflandırma okuma işidir. Sonuç öneri olarak döner ve kullanıcı onaylar. Kayda doğrudan yazma adımı alınmaz.

### AI Review Responder

- Kaynak: https://github.com/MirzaAreebBaig/Frappe-FlowAgent/blob/ba6d09a0304a515195b22ecc6b1b3ad0598efade/flowagent/public/js/flowagent.js
- Akış: Olumsuz müşteri yorumu için yanıt taslağı yazılır. İnsan incelemesi için ToDo açılır.
- Karar: Kullanılır.
- Gerekçe: Örnek zaten insan onayıyla biter. Yapay zekâ yalnız taslak yazar. Taslak kullanıcıya öneri olarak gelir.

### AI Lead Qualifier

- Kaynak: https://github.com/MirzaAreebBaig/Frappe-FlowAgent/blob/ba6d09a0304a515195b22ecc6b1b3ad0598efade/flowagent/public/js/flowagent.js
- Akış: Yeni Lead sıcak, ılık ya da soğuk diye sınıflanır. Slack kanalına ileti gider.
- Karar: Kullanılır.
- Gerekçe: Sınıflandırma faydalıdır. Slack iletisi ve doğrudan alan yazımı alınmaz. Dış hizmete veri gitmez.

### Daily Overdue Digest

- Kaynak: https://github.com/MirzaAreebBaig/Frappe-FlowAgent/blob/ba6d09a0304a515195b22ecc6b1b3ad0598efade/flowagent/public/js/flowagent.js
- Akış: Her sabah gecikmiş faturalar özetlenir ve e-postayla gönderilir.
- Karar: Kullanılmaz.
- Gerekçe: Zamanlı iş kurulmaz. FlowAgent bu işi yönetici hesabıyla çalıştırır. Bütün şirketlerin faturası görünür olur.

### AI Candidate Screener

- Kaynak: https://github.com/MirzaAreebBaig/Frappe-FlowAgent/blob/ba6d09a0304a515195b22ecc6b1b3ad0598efade/flowagent/public/js/flowagent.js
- Akış: Başvuran kişi puanlanır ve adaya otomatik e-posta gider.
- Karar: Kullanılmaz.
- Gerekçe: Aday verisi kişisel veridir. İnsan kaynakları uygulaması çekirdek kapsamı dışındadır. Onaysız e-posta gönderilmez.

## HUF'ta kurulum

En yararlı örnek “AI Support Ticket Triage” akışıdır. Kurulum adımları şunlardır:

1. HUF deneme hizmetinde bir Agent kaydı açın. Adı `support-triage` olsun.
2. Agent yönergesine örnekteki çıkarma isteğini yazın. Çıktı öncelik, ekip ve duygu alanlarını taşısın.
3. Agent'a kayıt yazan araç vermeyin. HUF Agent Trigger kaydı açmayın. Zamanlı ve webhook tetikleyici kullanılmaz.
4. Corecore sitesinin `huf_trial` ayarındaki `workflows` listesine `support-triage` değerini ekleyin.
5. Kullanıcı Şef'e sorar. Şef `plt_huf_workflow` uzmanını kullanıcının kendi belirteciyle çağırır.
6. HUF yanıtı öneri olarak döner. Kullanıcı önceliği ve ekibi kendisi onaylar.

Diğer iki yararlı örnek aynı yolla kurulur. Agent adları `review-responder` ve `lead-qualifier` olur.

## Geri dönüş

HUF'taki Agent kaydı kapatılır. Değer `huf_trial.workflows` listesinden çıkarılır. Corecore kodunda başka iz kalmaz.
