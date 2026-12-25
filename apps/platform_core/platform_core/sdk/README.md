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

## Dosyadan alan değeri önerisi

`suggest_from_file(doc, "end_date", file_name)` kullanıcının okuyabildiği bir dosyadan tek alan değeri önerir. Alan düzenlenebilir olmalı ve `sdk_ai_fields` listesinde bulunmalıdır. Alan türü metin, sayı ya da tarih olmalıdır.

Sunucu kullanıcının dosyayı okuma iznini Frappe'ye sorar. Frappe izni dosya sahibine, paylaşıma ve dosyanın ekli olduğu kayda göre verir. Paylaşımı kaldırılmış dosyada izin yoktur. Bu durumda dosya okunmaz ve çıkarıcı çalışmaz.

Çıkarıcıyı kurulu bir uygulama sağlar. Uygulama, çıkarıcının yolunu `ai_file_extractors` kancasına yazar. Site bu yollardan birini `ai_file_extractor` ayarıyla seçer. Listede olmayan çıkarıcı çalışmaz.

Sunucu çıkarıcının yanıtından yalnız `value` ve `page` değerlerini alır. Yanıttaki öteki bilgiler atılır. Değer alanın türüne uymazsa öneri boş döner. Örneğin tarih `2026-11-13` biçiminde olmalıdır.

Yanıt `{"type": "file-suggestion", "field": "end_date", "suggestions": [{"value": "2026-11-13", "source": {"file": "...", "page": 2}}]}` biçimindedir. Sunucu yanıtı vermeden önce izinleri yeniden denetler. Bu kod kaydı değiştirmez ve dosya içeriğini günlüğe yazmaz. Kullanıcı öneriyi onaylarsa mevcut öneri akışı kaydı yazar.
