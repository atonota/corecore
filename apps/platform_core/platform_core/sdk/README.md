# Modül ve alan sözleşmeleri

Corecore, Frappe içinde tek süreçte çalışabilen modüllerden oluşur. Her modül kendi verisinin ve işlemlerinin sahibidir. Modüller arası çağrılar açıkça tanımlanmış işlemler üzerinden geçer. Bir modül başka bir uygulamanın kayıtlarını doğrudan değiştirmez.

## Modülü açıp kapatma

Kurulu örnek uygulamanın hooks.py dosyası aşağıdaki bildirimi sağlayabilir.

```python
sdk_modules = [{"name": "notes", "version": "1.0.0", "actions": ["list"]}]
```

Site yapılandırmasındaki `sdk_enabled_apps` listesine uygulamanın teknik adı eklenir. Her istekte sunucu `Registry.current()` ile yalnız o site için kayıtları toplar. `catalog()` kurulu ve açık modülleri sıralar. Sürüm üç sayıyla yazılır. Sürümsüz ve tekrarlı kayıtlar reddedilir. `resolve("demo.notes", "list", permitted)` çağrısına kullanıcının yetkisini sınayan bir sunucu fonksiyonu verilir. Dönen değer yalnızca işlem tanımıdır. İşlemi uygulayan kod ayrıca belge izinlerini denetler. Uygulamayı listeden çıkarmak bir sonraki istekte kaydını kapatır, verisini silmez.

## Modülün açık işlemleri

Modül, işlemlerini bir sınıfta toplar. Sınıf `platform_core.sdk.Module` sınıfından türer. Dışarı açılan işlemler sınıfın `actions` listesinde yazılır. Örnek:

```python
class Notes(Module):
	actions = ("list_notes",)

	def permitted(self, action):
		return frappe.has_permission("Note", "read")

	def list_notes(self):
		return frappe.get_list("Note", fields=["name"])
```

Kanca kaydı sınıfın yolunu `module_class` anahtarında taşır. Örnek: `{"name": "notes", "version": "1.0.0", "actions": ["list_notes"], "module_class": "demo.notes.Notes"}`. Sınıf yolu uygulamanın kendi adıyla başlamalıdır.

Oturum açmış kullanıcı `platform_core.api.app_modules.call_action` ucunu POST ile çağırır. Gövde `{"module": "demo.notes", "action": "list_notes"}` biçimindedir. Sunucu işlemi yalnız iki koşulda çalıştırır. Birinci koşul: işlem hem kanca kaydında hem sınıfın `actions` listesinde olmalıdır. İkinci koşul: sınıfın `permitted` yöntemi izin vermelidir. Varsayılan `permitted` cevabı rettir.

Alt çizgiyle başlayan yöntemler hiç çağrılmaz. Listede olmayan yöntemler ve temel sınıfın yöntemleri de çağrılmaz. Örneğin `clear` yöntemi listede yoksa çağrı 403 hatası alır.

## Alan önerisi

`schema(doc)` sunucuda okunmuş belge için alanları sınıflandırır. Açıkça izin verilen alanlar site yapılandırmasında örneğin `"sdk_ai_fields": {"Example": ["title"]}` ile tanımlanır. Gizli, kişisel veya yasaklı alanlar şemaya girmez. Diğer alanların varsayılanı elle giriştir. Tanımda alan değerleri yoktur.

`preview(doc, {"field": "title", "text": "İstanbul"}, expected_version)` yalnızca metin önerir. Arayüz sonucu düz metin olarak gösterir. Kullanıcı değişikliği seçerse mevcut öneri ve onay akışı belgeyi tekrar okumalı, yetkiyi, sürümü ve alan kısıtlarını yeniden doğrulamalıdır. Bu kod model çağrısı yapmaz, kayıt yazmaz ve dışarıya yeni bir uç açmaz.

Test için apps/platform_core içinde `python3.14 -B -m unittest platform_core.sdk.test_sdk` çalıştırın.

## Alanlardan arayüz üretimi

`platform_core.sdk.genui.components(doc)` izin verilen alanları elle doldurmaya uygun bir liste döndürür. Model yanıtı varsa ikinci parametreye örneğin `[{"field":"title","type":"text"}]` verin. Model yalnızca öneriye açık alanları seçebilir. Tanımsız, tekrarlı veya yetkisiz tek bir alan tüm yanıtı geçersiz kılar. Kayıt değerleri bileşenlere eklenmez. Bu işlev model çağırmaz ve kaydı değiştirmez.

`platform_core.sdk.genui.generate(doc, provider)` model bağdaştırıcısına yalnız öneriye açık alan adlarını verir. Bağdaştırıcı süre sınırını uygular ve süre aşımında `TimeoutError` yükseltir. Bu durumda elle doldurulacak alanlar döner. Gönderilebilecek alan yoksa bağdaştırıcı çağrılmaz. Yanıt geldiğinde sunucu izinleri tekrar denetler.

## Birden çok alan için seçmeli onay

Model birden çok alan için değişiklik önerebilir. Kullanıcı bu değişiklikleri tek tek onaylar.

1. Sunucu `platform_core.ai.fields.offer_field_changes(doc, {"title": "Yeni ad", "priority": "Yüksek"})` çağrısını yapar.
2. Çağrı her değişikliği alan adıyla ayırır. Her değişiklik "pending" durumunda bekler.
3. Kullanıcı bazı alanları seçer. Sunucu `decide_field_changes(doc, offer, accepted=["priority"])` çağrısını yapar.
4. Sunucu yalnız seçilen alanı kayda yazar. Seçilmeyen alanlar "pending" durumunda kalır.

Kullanıcı bütün alanları reddedebilir. Bu durumda `rejected` listesine bütün alanlar girer. Sunucu kayda hiç güncelleme isteği göndermez.

Sunucu her kararda yetkiyi ve alan kuralını yeniden denetler. Kayıt öneriden sonra değiştiyse karar reddedilir. Öneri tek başına kaydı değiştirmez. Alan değerleri günlüğe yazılmaz.

## Zamanlanmış işi tek çalıştırıcıya verme

Frappe aynı zamanlanmış işi birden çok çalıştırıcıda başlatabilir. Bu durumda iş iki kez çalışır. `platform_core.sdk.scheduled.single_runner` bunu önler. Eklenti uygulaması işlevini şöyle sarar:

```python
from platform_core.sdk.scheduled import single_runner

@single_runner(period_seconds=86400, lease_seconds=900)
def update_rate():
	...
```

1. Çalıştırıcı işten önce o döneme özel kilidi Redis'te almaya çalışır.
2. Kilidi alan çalıştırıcı işi çalıştırır. Öteki çalıştırıcı işi atlar ve `None` döndürür.
3. İş başarıyla biterse dönem sonuna kadar "bitti" işareti kalır. Geç kalan çalıştırıcı işi yine atlar.
4. İş hata verirse kilit hemen bırakılır. Başka çalıştırıcı aynı dönemde yeniden deneyebilir.
5. Çalıştırıcı yarıda kalırsa kilit `lease_seconds` sonunda kendiliğinden düşer. Kilit dönem sonunu hiç aşmaz.

Dönemler UTC saatine göre başlar. Günlük dönem 00:00 UTC'de başlar. Kilit anahtarı site önekini taşır, böylece her şirketin sitesi ayrı kalır. Bu modül `scheduler_events` kaydı eklemez. Kaydı eklenti uygulaması kendi kurallarına göre yapar.

Test için apps/platform_core içinde `python3.14 -B -m unittest platform_core.tests.test_cc_186` çalıştırın.
