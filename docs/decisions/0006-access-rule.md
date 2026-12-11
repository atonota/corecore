# Karar 0006: Erişim kuralı motoru

Bu not 22 Kasım 2026 Pazar günü yazıldı. Notu erisim-kurali işi yazdı. Karar verildi. Orkestratör kararı birleştirmede inceler. Karar, karar sitesinin K8 kararına dayanır. G-60, G-61, G-62, G-85, G-104 ve G-121 maddelerine de dayanır.

## 1. Kısa karar

Motoru `platform_core` içinde, `erisim` modülünde yazıyoruz. Yeni paket eklemiyoruz.

Yetki üç katmanda çözülür. Her katmanın tek görevi vardır.

| Katman | Görevi | Kimin kodu |
| --- | --- | --- |
| Rol izni (“DocPerm”) | İşlemi açar. Örneğin okuma ya da yazma izni verir. | Frappe |
| Erişim kuralı (“Access Rule”) | Kayıtları daraltır. Örneğin çalışan yalnız kendi kaydını görür. | Bu motor |
| İzin seviyesi (`permlevel`) | Alanı kapatır. Örneğin maaş alanı dönmez. | Frappe |

Motor izin veremez. Motor yalnız daraltır. Frappe'nin kancası da yalnız reddedebilir. Bu davranış 4. bölümde kaynakla gösterildi.

Bu notun en önemli kararı şudur: Kural tek bir SQL koşuluna çevrilir. Liste bu koşulu kullanır. Tek kayıt denetimi de aynı koşulu kullanır. Böylece liste ile tek kayıt farklı sonuç veremez.

## 2. Terimler

- Kanca, Frappe'nin uygulamaya bıraktığı bağlantı noktasıdır. Uygulama kancaya kendi işlevini bağlar.
- Kural, bir “Access Rule” kaydıdır.
- Kurallı kayıt türü, en az bir etkin kuralı olan DocType'tır.
- Özne, isteği yapan kullanıcıdır. Motor öznenin çalışan kaydını, bölümünü ve şirketini okur.
- Kapsam, kuralın özneye göre seçtiği kayıt kümesidir. Örneğin “team” kapsamı ekibin kayıtlarını seçer.

## 3. “Access Rule” kaydı hangi alanları taşır?

Kayıt türünün adı “Access Rule” olur. Modülü `Erisim` olur. Kaydı yalnız “System Manager” rolü yönetir.

| Alan | Tür | Zorunlu | Anlamı |
| --- | --- | --- | --- |
| `title` | Data | Evet | Kuralın kısa adı. Açıklama ucunda görünür. |
| `is_active` | Check | Hayır | Kural etkin mi? Varsayılan 1'dir. |
| `document_type` | Link, DocType | Evet | Kuralın daralttığı kayıt türü. |
| `role` | Link, Role | Evet | Kuralın uygulandığı rol. |
| `scope` | Select | Evet | Kapsam: `own`, `team`, `department`, `company` ya da `all`. |
| `match_field` | Data | Kapsam `all` değilse evet | Kaydı özneye bağlayan alanın adı. Örneğin `employee` ya da `owner`. |
| `filters` | Code, JSON | Hayır | Ek koşullar. Hepsi birden sağlanmalıdır. |
| `allow_read` | Check | Hayır | Kural okumayı kapsar. |
| `allow_write` | Check | Hayır | Kural değiştirmeyi kapsar. |
| `allow_create` | Check | Hayır | Kural yeni kaydı kapsar. |
| `allow_delete` | Check | Hayır | Kural silmeyi kapsar. |
| `allow_submit` | Check | Hayır | Kural onaya göndermeyi kapsar. |
| `allow_cancel` | Check | Hayır | Kural iptali kapsar. |
| `priority` | Int | Hayır | Açıklama ucundaki sıra. Sonucu değiştirmez. |
| `description` | Small Text | Hayır | Kuralın neden var olduğu. |

Her alan `description` taşır (D-9). Açıklamalar İngilizce yazılır.

### Kayıt türünün ilk izinleri

Kayıt türü tanımı elle yazıldı. Bu yöntem proje kaydında izinlidir (O-24). M-5 kuralı ilk izinlerin onaylanmasını ister.

| Rol | Düzey | Okuma | Yazma | Oluşturma | Silme | Rapor | Dışa aktarma | Yazdırma | E-posta | Paylaşma |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| “System Manager” | 0 | Evet | Evet | Evet | Evet | Evet | Evet | Evet | Evet | Evet |

Başka hiçbir rolün bu kayıt türünde izni yoktur. Kayıt türü onaya gönderilmez (`is_submittable` kapalı). Değişiklik izi açıktır (`track_changes`). Genel yapay zekâ yazma araçları bu türe kapalıdır (O-28).

Onay: Orkestratör, D-10, 22 Kasım 2026 Pazar.

### Karar sitesinden iki fark

- Karar sitesi bayrakları `read` ve `delete` gibi adlarla yazar. Bu notta adlar `allow_read` ve `allow_delete` olur. Nedeni şudur: `delete` Frappe'de kaydın bir yöntemidir. Aynı adlı alan yöntemle karışır.
- Karar sitesi `app` alanını da sayar. Bu alan kural şablonları içindir. Şablonlar sonraki turdadır. Alan o turda eklenir (A-5).

### Kapsam ve `match_field`

`match_field` alanının bağlandığı tür kapsamı belirler. Motor türü kayıt sırasında denetler. Uymayan kural kaydedilmez.

| Kapsam | `match_field` neyi gösterebilir | Seçilen kayıtlar |
| --- | --- | --- |
| `own` | Kullanıcı ya da çalışan | Öznenin kendi kayıtları |
| `team` | Kullanıcı ya da çalışan | Öznenin ve ona bağlı çalışanların kayıtları |
| `department` | Bölüm, çalışan ya da kullanıcı | Öznenin bölümündeki ve alt bölümlerindeki kayıtlar |
| `company` | Şirket, çalışan ya da kullanıcı | Öznenin şirketindeki kayıtlar |
| `all` | Boş kalır | Bütün kayıtlar |

- `owner` alanı kullanıcıyı gösterir.
- `name` alanı kaydın kendisini gösterir. Örneğin “Employee” türünde `name` çalışanı gösterir.
- Bağlantı alanı hedef türünü gösterir. Örneğin `employee` alanı “Employee” türünü gösterir.

### `filters` alanı

`filters` bir JSON listesidir. Her satır `[alan, işleç, değer]` biçimindedir. Örnek:

```json
[["status", "=", "Open"], ["company", "=", "$user.company"]]
```

- İzinli işleçler `=`, `!=`, `in` ve `not in` olur.
- Alan, kayıt türünün gerçek bir sütunu olmalıdır.
- Değer sabit olabilir. Değer şu dört değişkenden biri de olabilir: `$user`, `$user.employee`, `$user.department`, `$user.company`.
- Motor başka metni kod olarak çalıştırmaz (G-10). Değerler sorguya parametre olarak girer (G-5).

### Kurallar nasıl birleşir?

Birleşim kuralı G-60 maddesinden gelir.

1. Kayıt türünün etkin kuralı yoksa motor karışmaz. Rol izni geçerlidir.
2. Kayıt türü kurallıysa motor öznenin rollerine uyan kuralları bulur.
3. Motor yalnız istenen işlemi kapsayan kuralları alır. Örneğin yazma için `allow_write` açık olmalıdır.
4. Uyan kurallardan biri kaydı seçiyorsa motor izin verir. Kurallar “ya da” ile birleşir.
5. Hiçbir kural uymuyorsa erişim yoktur.
6. Ret kuralı yoktur.

“Administrator” kullanıcısı kuraldan muaftır. Frappe de bu kullanıcıyı denetlemez (`frappe/permissions.py:108`). Başka hiçbir rol muaf değildir. “System Manager” rolü de kurala uyar.

Bu yüzden bir uyarı gerekir. Bir kayıt türüne ilk kural yazılınca öteki roller erişimi kaybeder. Motor kural kaydedilirken bu rolleri bir uyarıyla sayar. Uyarı kaydı durdurmaz.

### İşlem adları kurala nasıl eşlenir?

Frappe kancaya işlem adını verir. Motor adı bir bayrağa eşler.

| Frappe'nin işlem adı | Kuralda aranan bayrak |
| --- | --- |
| `read`, `select`, `print`, `email`, `export`, `report`, `share` | `allow_read` |
| `write` | `allow_write` |
| `create`, `amend` | `allow_create` |
| `delete` | `allow_delete` |
| `submit` | `allow_submit` |
| `cancel` | `allow_cancel` |
| Tanınmayan ad | `allow_write` |

Tanınmayan ad için en dar seçim yapıldı. Rol izni yine ayrıca gerekir.

### Kural yazılamayan kayıt türleri

Motor şu türlere kural kabul etmez:

- alt tablo türleri,
- tek kayıtlı türler (“Single”),
- sanal türler,
- “Access Rule” türünün kendisi,
- izin sistemini tutan türler. Örneğin “DocType”, “Role”, “Custom DocPerm” ve “User Permission” böyledir.

Nedeni şudur: Yönetici bu türlere kural yazarsa kendi yönetim yolunu kapatabilir.

## 4. Frappe 16'nın kanca davranışı

İnceleme `frappe/erpnext:v16.55.0` imajında yapıldı. İmaj `colima-factory` bağlamındadır. İmajdaki Frappe sürümü 16.56.0'dır (`frappe/__init__.py:58`). Yollar `apps/frappe/frappe/` klasörüne göredir.

### Tek kayıt: `has_permission` kancası

| Bulgu | Kaynak |
| --- | --- |
| Kanca `"*"` anahtarıyla bütün kayıt türlerine bağlanır. | `permissions.py:491`, `permissions.py:492` |
| Kanca `doc`, `ptype`, `user` ve `debug` girdilerini alır. | `permissions.py:495` |
| Kanca `None` dönerse Frappe erişimi reddeder. Boş her değer rettir. | `permissions.py:497`, `permissions.py:498` |
| Kanca izin veremez. Kanca `True` dönse bile rol izni ayrıca aranır. | `permissions.py:484`, `permissions.py:243` |
| Kanca reddederse o işlemin izni 0 olur. | `permissions.py:239`, `permissions.py:241` |
| Kanca yalnız kayıt verilince çalışır. Kayıtsız tür denetiminde çalışmaz. | `permissions.py:138`, `permissions.py:163` |
| “Administrator” için kanca hiç çalışmaz. | `permissions.py:108` |
| Kayıt adla verilirse Frappe kaydı veritabanından yükler. | `permissions.py:141` |
| Kaydın `check_permission` yöntemi aynı işlevi çağırır. | `model/document.py:635`, `model/document.py:652` |
| Yeni kayıt `create` işlemiyle denetlenir. | `model/document.py:715` |
| Kayıt değişince `write` işlemi denetlenir. Denetim yeni değerlerle yapılır. | `model/document.py:822` |

Sonuç şudur: Kanca her zaman açıkça `True` ya da `False` dönmelidir. Kuralsız kayıt türünde kanca `True` döner.

### Liste: `permission_query_conditions` kancası

| Bulgu | Kaynak |
| --- | --- |
| `frappe.get_list` yeni sorgu sınıfını kullanır. | `__init__.py:1378` |
| `frappe.get_all` izni hiç uygulamaz. | `__init__.py:1400` |
| Kanca `"*"` anahtarıyla bütün türlere bağlanır. | `database/query.py:1706`, `database/query.py:1707` |
| Kanca kullanıcıyı ve `doctype` girdisini alır. | `database/query.py:1710` |
| Kanca SQL metni ya da sorgu terimi dönebilir. Boş değer koşul eklemez. | `database/query.py:1710`, `database/query.py:1713` |
| Kanca koşulu öteki koşullarla “ve” ile birleşir. | `database/query.py:1672`, `database/query.py:1678` |
| Rol izni yoksa kanca hiç çağrılmaz. | `database/query.py:1654`, `database/query.py:1661` |
| Tablo takma adla sorgulanırsa Frappe koşulu alt sorguya sarar. | `database/query.py:1731`, `database/query.py:1736` |
| Eski sorgu sınıfı da aynı kancayı okur. | `model/db_query.py:1175` |

Sonuç şudur: Motor koşulu kayıt türünün asıl tablo adına göre yazar. Kuralsız türde boş değer döner.

### Karar sitesindeki iki satır numarası

Karar sitesi `permissions.py:491` ve `db_query.py:1166` satırlarını gösterir. İlki doğrudur. İkincisi eski sorgu sınıfındadır. Güncel yol `database/query.py:1706` satırıdır. Fark raporda orkestratöre bildirildi.

## 5. Kural listeye nasıl girer?

`hooks.py` dosyasına tek satır eklenir:

```python
permission_query_conditions = {"*": "platform_core.access.hooks.query_conditions"}
```

İşlev şu adımları izler:

1. Kullanıcı “Administrator” ise boş değer döner.
2. Kayıt türü kurallı değilse boş değer döner.
3. Öznenin rollerine uyan ve `allow_read` taşıyan kuralları alır.
4. Kural yoksa her zaman yanlış olan bir koşul döner. Liste boş gelir.
5. Her kuralı bir koşula çevirir. Koşulları “ya da” ile birleştirir.

Bir örnek verelim. Çalışan rolünün `own` kuralı ve yönetici rolünün `team` kuralı var. Kullanıcı iki rolü de taşıyor. Koşul “kayıt benim ya da kayıt ekibimin” olur.

Motor koşulu Frappe'nin sorgu kurucusuyla yazar. Değerler sorguya kaçışlı girer. Kullanıcı metni sorgu metnine eklenmez (G-5).

## 6. Kural tek kayda nasıl girer?

`hooks.py` dosyasına tek satır eklenir:

```python
has_permission = {"*": "platform_core.access.hooks.has_permission"}
```

İşlev şu adımları izler:

1. Kayıt türü kurallı değilse `True` döner.
2. İşlem adını bayrağa eşler. Uyan kuralları alır. Kural yoksa `False` döner.
3. Kayıt veritabanında varsa saklı değerleri sınar.
4. İşlem `create`, `write` ya da `submit` ise yeni değerleri de sınar.
5. Bütün sınamalar geçerse `True` döner. Aksi halde `False` döner.

### Saklı değer neden ayrıca sınanır?

Frappe yazma iznini yeni değerlerle denetler (`model/document.py:822`). Yalnız yeni değerlere bakan kural şu saldırıyı kaçırır:

1. Çalışan başkasının kaydını açar.
2. Çalışan `employee` alanına kendi adını yazar.
3. Yeni değerler kurala uyar. Kayıt artık çalışanın olur.

Bu yüzden motor önce saklı kaydı sınar. Saklı kayıt kurala uymuyorsa işlem reddedilir. Kaydı kapsam dışına taşıyan değişiklik de reddedilir. Bu ikinci kural G-60 maddesindedir.

### Tek değerlendirici

Motor saklı kaydı tek sorguyla sınar. Sorgu şunu sorar: “Bu adda ve kurala uyan kayıt var mı?” Koşul, listenin kullandığı koşulla aynıdır.

Yeni değerler de veritabanında sınanır. Motor aynı koşulda sütun adlarının yerine yeni değerleri koyar.

Yeni değer istemciden gelir. Motor sayıyı metne çevirir. Nedeni şudur: MariaDB `0 = 'HR-EMP-1'` karşılaştırmasını doğru sayar. Liste ve sözlük değeri boş sayılır. Boş değer hiçbir koşulu sağlamaz.

Karar sitesi tek kayıt için Python yüklemi önerir. Bu not o yolu seçmedi. Nedeni şudur: MariaDB metni büyük küçük harf ayırmadan karşılaştırır. Python ayırır. Boş değer de iki yerde farklı davranır. İki ayrı değerlendirici zamanla farklı sonuç verir. Tek değerlendirici bu farkı baştan kapatır (G-121).

### Onay ve iptal

Frappe onaydan ve iptalden önce `write` iznini de arar (`model/document.py:822`, `:1403`, `:1417`). Bu yüzden onay için kuralda `allow_write` ve `allow_submit` birlikte açık olmalıdır. İptal için `allow_write` ve `allow_cancel` birlikte açık olmalıdır.

### Kayıt olmayan denetimler

Frappe bazı denetimleri kayıt vermeden yapar. Örneğin “bu türde kayıt açabilir miyim” sorusu böyledir. Kanca bu denetimde çalışmaz (`permissions.py:163`). Sonucu rol izni belirler. Kayıt gerçekten yazılırken kanca çalışır ve kuralı uygular.

## 7. Hiyerarşi nasıl çalışır?

### Kaynak

ERPNext'te “Employee” bir ağaç türüdür. Üst alanı `reports_to` alanıdır.

| Bulgu | Kaynak |
| --- | --- |
| “Employee” türünde `is_tree` açıktır. Üst alan `reports_to` olur. | `erpnext/setup/doctype/employee/employee.json` |
| Sınıf `NestedSet` sınıfından türer. | `erpnext/setup/doctype/employee/employee.py:25`, `:114` |
| “Department” de ağaçtır. Üst alanı `parent_department` olur. | `erpnext/setup/doctype/department/department.json` |
| Ağaç türleri `lft` ve `rgt` sayılarını taşır. Frappe bu sayıları kayıt değişince günceller. | `frappe/utils/nestedset.py:41` |

`lft` ve `rgt`, bir düğümün ağaçtaki aralığını gösteren iki sayıdır. Bir çalışanın aralığı yöneticisinin aralığının içindedir.

### Çözüm

Motor zinciri adım adım gezmez. Motor tek alt sorgu yazar:

```sql
`tabIzin`.`employee` in (
  select `name` from `tabEmployee` where `lft` >= 10 and `rgt` <= 25
)
```

Buradaki 10 ve 25 yöneticinin kendi aralığıdır.

- Yönetici kendi kaydını da görür. Aralık yöneticinin kendisini içerir.
- Yönetici dolaylı bağlı çalışanları da görür. Örneğin ekibindeki yöneticinin ekibini görür.
- Yönetici başka yöneticinin ekibini görmez. O ekip aralığın dışındadır.
- `reports_to` değişince Frappe aralıkları günceller. Sonuç sonraki istekte değişir.

`department` kapsamı aynı yolu “Department” ağacında izler. `company` kapsamı çalışanın şirketini kullanır.

### Özne nasıl bulunur?

Motor öznenin çalışan kaydını `user_id` alanından bulur. Motor şu değerleri tek sorguyla okur: ad, `lft`, `rgt`, bölüm ve şirket. Değerler yalnız o istek boyunca saklanır.

Öznenin çalışan kaydı yoksa çalışana bağlı kapsamlar hiçbir kaydı seçmez. Motor güvenli tarafta kalır.

### Sorgu sayısı (P-1)

- Listede kural yüzünden kayıt başına sorgu açılmaz. Koşul listenin kendi sorgusuna girer.
- Özne için istek başına en çok 2 sorgu açılır. Biri çalışan, biri bölüm içindir.
- Kural listesi için istek başına 1 sorgu açılır.
- Tek kayıt denetimi kayıt başına 1 sorgu açar. Yazmada 1 sorgu daha açılır.

### Ölçüm

Ölçüm 22 Kasım 2026 Pazar günü test sitesinde yapıldı. Sitede 60 kayıt ve 3 kural vardı. Kullanıcı yönetici rolündeydi.

| İşlem | Kuralsız | Kurallı | Fark nereden gelir |
| --- | --- | --- | --- |
| Liste | 2 sorgu | 4 sorgu | Özne için 1 sorgu. Frappe'nin paylaşım sorgusu için 1 sorgu. |
| Tek kayıt denetimi | 2 sorgu | 4 sorgu | Özne için 1 sorgu. Saklı kayıt sınaması için 1 sorgu. |
| 10 kayıt denetimi | 11 sorgu | 22 sorgu | Kayıt başına 1 sorgu. Özne için toplam 1 sorgu. |

Her sütundaki sorgulardan biri kural listesinin okunmasıdır. Motor bu okumayı istek başına bir kez yapar. Kuralsız kayıt türünde de yapar.

- Listenin sorgu sayısı kayıt sayısıyla artmaz. Test 40 kayıt ekler ve sayının aynı kaldığını görür.
- Paylaşım sorgusunu Frappe açar. Frappe bu sorguyu her koşullu listede açar (`database/query.py:1681`).
- Tek kayıt denetimi kayıt başına 1 sorgu ekler. Bu yüzden kendi kodumuzda kayıtları döngüde tek tek denetlemeyin. Listeyi `frappe.get_list` ile okuyun.

## 8. Alan düzeyi nasıl çalışır?

Motor alan düzeyi için yeni kod yazmaz. Frappe'nin izin seviyesi bu işi yapar (A-1).

İzin seviyesi alanın `permlevel` sayısıdır. Seviye 0 herkese açık alandır. Seviye 1 ve üstü ayrı rol izni ister.

Bir örnek verelim. Maaş alanının seviyesi 1 olur. Çalışan rolünün seviye 1 izni yoktur. İnsan kaynakları rolünün seviye 1 okuma izni vardır. Çalışan kaydı okur ama maaş alanı dönmez.

| Bulgu | Kaynak |
| --- | --- |
| Rolün eriştiği seviyeler rol izinlerinden toplanır. | `model/meta.py:745` |
| Tek kayıt okunurken izinsiz alan kayıttan silinir. | `model/document.py:1200`, `model/document.py:1216` |
| REST okuma ucu bu silmeyi çağırır. | `api/v2.py:66`, `api/v2.py:69` |
| REST güncelleme ucu yanıtta bu silmeyi çağırır. | `api/v2.py:204` |
| Listede izinsiz alan istenirse Frappe izin hatası verir. | `database/query.py:1020`, `database/query.py:1050` |
| Listede izinsiz alanla süzme de aynı denetimden geçer. | `database/query.py:1018` |
| Yazmada izinsiz alanın değeri eski değere döner. | `model/document.py:1288`, `model/document.py:1300` |
| Sorgu raporunda alan seviyesi uygulanmaz. Yalnız maskeli alanlar maskelenir. | `desk/query_report.py:980` |

Frappe izinsiz alanı yanıttan her zaman çıkarmaz. Bazı yanıtlarda alan adı kalır ama değeri boş gelir. Örneğin para alanı 0 döner. Gerçek değer hiçbir durumda dönmez. Testler bunu sınar.

### Motorun eklediği iki uç

Alan seviyesini yönetmek için iki ince uç yazılır. Uçlar Frappe'nin hazır işlevlerini çağırır.

- `set_field_level` bir alanın seviyesini değiştirir. Değişiklik “Property Setter” kaydıyla tutulur.
- `set_level_access` bir role bir seviye için okuma ve yazma izni verir. Değişiklik “Custom DocPerm” kaydıyla tutulur.

İki uç da yalnız “System Manager” rolüne açıktır. İki uç da izin sistemini tutan türleri reddeder. Örneğin “Access Rule” türünde alan kapatılamaz. İkinci uç seviye 0'a dokunmaz. Böylece yönetici temel erişimi bu uçla bozamaz.

## 9. Liste, kayıt, rapor ve dışa aktarma aynı sonucu nasıl verir?

Aynı sonuç iki şeye dayanır. Birincisi tek değerlendiricidir (6. bölüm). İkincisi her yüzeyin Frappe'de hangi yoldan geçtiğidir.

| Yüzey | Frappe yolu | Kural nasıl girer | Kaynak |
| --- | --- | --- | --- |
| REST listesi | `frappe.get_list` | Liste kancası | `__init__.py:1378` |
| REST tek kayıt | `check_permission("read")` | Kayıt kancası | `api/v2.py:68` |
| REST güncelleme | `check_permission("write")` ve `save` | Kayıt kancası, iki kez | `api/v2.py:200`, `api/v2.py:203` |
| Liste raporu (“Report Builder”) | Yeni sorgu sınıfı | Liste kancası | `desk/reportview.py:19` |
| Liste dışa aktarması | Yeni sorgu sınıfı ve dışa aktarma izni | Liste kancası | `desk/reportview.py:540`, `:546` |
| Bağlantı araması | `frappe.get_list` | Liste kancası | `desk/search.py:263` |
| Yazdırma ve PDF | Kayıtla izin denetimi | Kayıt kancası | `www/printview.py:544`, `:549` |
| Paylaşma | `share` izni kayıtla denetlenir | Kayıt kancası | `share.py:143` |
| Bağlantı araması, özel işlevle | Uygulamanın arama işlevi | Kurallı türde reddedilir | `desk/search.py:133` |
| Sorgu raporu | Raporun kendi SQL'i | Kanca çalışmaz. Rapor kapısı karar verir. | `desk/query_report.py:968` |
| Hazır rapor dosyası | Özel dosya indirme | Kurallı veride kapalıdır | `core/doctype/file/file.py:976` |
| Sistem kodu | `frappe.get_all`, ham SQL | **Kanca çalışmaz** | `__init__.py:1400` |

### Sorgu raporu açığı

İki rapor türü veriyi kendi yoluyla okur. Sorgu raporu (“Query Report”) kendi SQL'ini çalıştırır. Betik raporu (“Script Report”) kendi kodunu çalıştırır. Frappe sonucu yalnız “User Permission” kayıtlarına göre süzer (`desk/query_report.py:971`, `:1199`). Liste kancası bu yolda çağrılmaz. Frappe bu yolda alanı izin seviyesine göre de çıkarmaz. Bu yüzden kural bu raporlara kendiliğinden girmez.

Karar şudur: Motor bu raporlara bir kapı koyar. Kapı güvenli tarafta kalır. MVP'de kurallar bilerek basit ve kesindir. Orkestratör bu kuralları üçüncü incelemeden sonra koydu.

#### Kapı nerede durur?

Rapor verisine giden her yol “Report” kaydının iki yönteminde biter. Yöntemler `execute_query_report` ve `execute_script_report` olur (`desk/query_report.py:93`). Kapı bu iki yöntemin başındadır.

Motor “Report” kayıt türünü Frappe'nin `extend_doctype_class` kancasıyla genişletir (`model/document.py:218`). Frappe'nin kodu değişmez (M-4). Böylece şu yolların hepsi aynı kapıdan geçer:

- HTTP ucundan rapor çalıştırma ve dışa aktarma,
- arka planda dışa aktarma işi,
- raporu Python'dan çağıran kod.

Arka plan işi veriyi okurken kapıdan yeniden geçer. Yetki sıraya alma ile çalışma arasında düşerse iş reddedilir.

Kapı Frappe'nin gerçekten çalıştırdığı rapora bakar. Frappe başvuru alanını (`reference_report`) yalnız “Custom Report” türünde izler (`desk/query_report.py:240`). Motor da öyle yapar. Türü değişmiş bir raporda eski başvuru kalabilir. Frappe o raporun kendisini çalıştırır ve kapı da onun türüne bakar.

Başvuru bulunamazsa ya da başvurular döngü kurarsa kapı raporu reddeder. Hazır rapor ve e-posta raporu kapıları da aynı çözümlemeyi kullanır.

Frappe başvuruları kapıya sormadan önce izler (`desk/query_report.py:37`). Bu yüzden iki durumun HTTP yanıtı farklıdır:

| Durum | Çalıştırma ve dışa aktarma yanıtı | Yanıtı kim verir |
| --- | --- | --- |
| Başvurulan rapor yok | 404 | Frappe. Olmayan raporu arar ve bulamaz. Veri okunmaz. |
| Başvurular döngü kuruyor | 403 | Motor. |

Döngüde Frappe aynı kayıtları Python çağrı sınırına kadar yükler ve sunucu hatası verir. Birleşme öncesi inceleme bunu buldu ve bir test doğruladı.

Motor bu yüzden zinciri Frappe'den önce kendisi izler. İşleyiş şöyledir:

1. Frappe bir özel raporu yükler. Motor raporun adını ve başvurusunu istek boyunca saklar.
2. Frappe hemen ardından o raporun başvurduğu özel raporu yükler. Bu, Frappe'nin zinciri izlemeye başladığını gösterir.
3. Motor o anda bütün zinciri kendi sorgularıyla okur. Gördüğü adları bir kümede tutar.
4. Bir ad ikinci kez görülürse zincir döngüdür. Motor isteği hemen reddeder.

Döngünün uzunluğu sonucu değiştirmez. İki raporluk döngü de 200 raporluk döngü de ikinci yüklemede reddedilir. Bir test 200 raporluk döngüyü çalıştırma, dışa aktarma ve betik okuma yollarında sınar.

İlk çözüm yükleme sayısına bakıyordu ve 10 yüklemeden sonra reddediyordu. İkinci inceleme bunun uzun döngüde yetmediğini gösterdi: Python çağrı sınırı daha önce doluyor. Sayım bugün yalnız kendine başvuran rapor için kullanılır. O durumda formu açmak ile zinciri izlemek aynı görünür.

Çözülen bir rapor burada hiç reddedilmez. Bozuk bir rapor da açılabilir ve kaydedilebilir. Böylece yönetici bozuk başvuruyu düzeltebilir. Bir test bunu sınar.

Başka modüller kapıyı `platform_core.access.api.report_guard` işleviyle de sorabilir. Yapay zekâ katmanı raporu çalıştırmadan önce bu işlevi çağırır. Bu erken bir cevaptır. Asıl denetim rapor çalışırken yine yapılır.

#### Kurallar

Aşağıdaki kurallar sitede en az bir kurallı kayıt türü varken geçerlidir.

| Rapor türü | Kural |
| --- | --- |
| Liste raporu (“Report Builder”) | Çalışır. Veriyi `frappe.get_list` okur. Liste kancası ve alan seviyesi uygulanır. |
| Sorgu raporu (“Query Report”) | Yalnız “System Manager” rolüne çalışır. |
| Betik raporu (“Script Report”) | Yalnız “System Manager” rolüne çalışır. |

Sitede hiç kurallı tür yoksa kapı tek şeye bakar. Öznenin raporun ana türündeki bütün izin seviyelerinde okuma izni olmalıdır.

#### Kimler muaftır?

| Kural | “System Manager” rolü | “Administrator” kullanıcısı |
| --- | --- | --- |
| Kayıt kuralı | Muaf değil | Muaf |
| Sorgu ve betik raporu | Muaf | Muaf |
| Hazır rapor kapatması | Muaf değil | Muaf değil |
| Zamanlanmış e-posta raporu kapatması | Muaf değil | Muaf değil |
| Özel bağlantı araması | Muaf değil | Muaf değil |

- “System Manager” rolü sorgu ve betik raporu kuralından bilerek muaftır. Sitede bu raporları çalıştırabilen biri gerekir. Bu rol kuralları zaten yönetir.
- “Administrator” kayıt kuralından muaftır. Frappe bu kullanıcı için izin kancasını hiç çağırmaz (`permissions.py:108`).
- Özel aramada muafiyet yoktur. Frappe özel arama işlevini “Administrator” için de çalıştırırdı. Bu yüzden motor bu kullanıcıyı da reddeder.

#### Sorgu ve betik raporu neden kapalı?

Sorgu raporu yöneticinin yazdığı SQL'i çalıştırır. Betik raporu uygulamanın kodunu çalıştırır. Motor ikisinin de neyi okuduğunu doğrulayamaz. Raporun ana kayıt türü bir şey kanıtlamaz.

Sonucu şudur: Sitede bir kural varsa bütün sorgu ve betik raporları kapanır. Yalnız “System Manager” rolü çalıştırabilir. Raporun ana türü kuralsız olsa da kapanır. Bu, standart ERPNext raporlarını da kapsar.

#### Bildirim ve kod denetimi yoktur

Bir uygulama raporunu bildirerek ya da kodunu denetleterek bu kuralı açamaz. Motor rapor kodunu okuyup güvenli saymaz. Kodu okuyarak güvenli saymak eksiksiz yapılamaz. Yetki kodunda “büyük olasılıkla güvenli” yetmez.

`access_rule_report_scopes` ve `access_rule_aware_reports` kancalarının etkisi yoktur. Testler bu kancaları yazılmış gibi gösterir ve raporun yine reddedildiğini sınar.

Bedeli şudur: Daraltılmış kullanıcı için tek rapor yolu liste raporudur. Uygulamaya özel bir rapor gerekebilir. O rapor liste raporu ya da ayrı bir uç olarak yazılmalıdır. Uç veriyi `frappe.get_list` ile okur.

Bu kararın geçmişi 15. bölümdedir.

#### Hazır rapor kapalıdır

Hazır rapor (“Prepared Report”) sonucu dosyada saklar. Saklı sonuç başka bir zamanda, başka bir kullanıcı için alınmış veri kopyasıdır. Motor o kopyayı sonradan daraltamaz.

Bu yüzden karar özelliği kapatmaktır. Kurallı veriye dokunan raporda hazır rapor herkes için kapalıdır. “Administrator” için de kapalıdır.

| Yol | Sonuç | Nasıl kapanır |
| --- | --- | --- |
| Hazır rapor oluşturma | Reddedilir | “Prepared Report” kaydı genişletildi |
| Saklı sonucu indirme | Reddedilir | Kayıt okuma izni ve içerik okuma kapalı |
| Rapor ucundan saklı sonucu okuma | Reddedilir | İçerik okuma kapalı (`desk/query_report.py:425`) |
| Dosyayı doğrudan indirme | Reddedilir | “File” kaydı genişletildi |
| Dosyayı ZIP içinde indirme | Reddedilir | Dosya içeriği okuma kapalı (`core/api/file.py:138`) |
| CSV'ye dönüştürme | Reddedilir | Kayıt okuma izni ve içerik okuma kapalı |

Var olan saklı sonuçlar ve dosyaları silinmez. Yalnız okunamaz. Dosyanın sahibi ve dosyanın paylaşıldığı kişi de okuyamaz. Frappe bu ikisine bağlı kayda bakmadan izin verir (`core/doctype/file/file.py:1097`). Motorun denetimi bu karardan önce çalışır.

Sırada bekleyen hazır rapor da kapalıdır. Bir kayıt kural yazılmadan önce sıraya alınmış olabilir. Arka plan işi kayıt oluşturma denetiminden geçmez (`core/doctype/prepared_report/prepared_report.py:107`).

Motor bu yüzden iş başında denetler. Frappe işçisi her işten önce `before_job` kancasını çağırır (`utils/background_jobs.py:269`). Motor bu kancaya bağlanır. İş hazır rapor işiyse ve rapor kurallı veriye dokunuyorsa motor işi reddeder. Frappe'nin iş işlevi hiç başlamaz. Kayıt “Error” durumuna geçer ve dosya yazılmaz.

Denetim bütün rapor türleri içindir. Liste raporu “Report” kaydındaki kapıya hiç uğramaz (`desk/query_report.py:93`). İş başı denetimi rapor türüne bakmaz.

İki ek güvence vardır. Rapor kapısı işin adına yine bakar. Kapalı hazır rapora dosya da eklenemez.

Bir rapor ne zaman kurallı veriye dokunur?

- Liste raporu, ana türü kurallıysa dokunur.
- Sorgu raporu ve betik raporu, sitede kurallı tür varsa dokunuyor sayılır.

#### Zamanlanmış e-posta raporu kapalıdır

“Auto Email Report” raporu sonradan çalıştırır ve sonucu e-postayla gönderir. Kullanıcı o sırada başında değildir.

Karar şudur: Kurallı veriye dokunan “Auto Email Report” hiç kimse için çalışmaz. “System Manager” rolü ve “Administrator” kullanıcısı da buna dahildir.

| İş | Sonuç |
| --- | --- |
| Böyle bir kayıt oluşturma | Reddedilir |
| Var olan kaydı etkin yapma | Reddedilir |
| Raporu indirme | Reddedilir |
| Raporu elle gönderme | Reddedilir |
| Zamanlayıcının raporu göndermesi | Reddedilir |
| Var olan kaydı kapalı tutarak kaydetme | Yapılır |
| Var olan kaydı silme | Yapılır |

Son iki satırın nedeni şudur: Kural bir kaydı etkin durumda kilitlememelidir. Yönetici kaydı kapatabilmeli ve silebilmelidir.

Motor kurulumdan ve her migrate işleminden sonra bir temizlik yapar. Kurallı veriye dokunan bütün etkin kayıtları kapatır (`enabled = 0`). Kayıt silinmez.

Kuralsız veriye dokunan kayıt Frappe'nin olağan davranışıyla çalışır.

##### Gerekçe

İki neden vardır:

1. Proje zamanlanmış iş kurmaz (D-6). Bu özellik zamanlanmış bir iştir.
2. İlk sürümün e-posta raporuna ihtiyacı yoktur.

Daha ince kurallar denendi ve her biri yeni bir açık verdi. Onay kaydı ve kullanıcı değiştirme bunlardandır. Hiçbiri geçerli değildir. Geçmişi 15. bölümdedir.

##### Zamanlayıcı hangi oturumla çalışır?

Frappe zamanlayıcısı işi “Administrator” oturumuyla çalıştırır (`utils/scheduler.py:117`). Bu oturum rol denetimlerini geçer. Motorun reddi role bakmaz. Bu yüzden zamanlayıcı da reddedilir.

Motor oturumdaki kullanıcıyı hiçbir yerde değiştirmez. Frappe'nin `set_user` işlevi oturum verisini ve istek girdilerini siler (`frappe/__init__.py:381`).

Kuralsız veride Frappe'nin kendi davranışı geçerlidir. Frappe liste raporunu kayıttaki kullanıcı adına okur. Sorgu ve betik raporunu ise oturumdaki kullanıcı adına çalıştırır. Zamanlanmış çalışmada bu kullanıcı “Administrator” olur. Elle indirmede işlemi yapan kullanıcı olur.

#### Sınıf genişletme ve `super()`

Motor dört kayıt türünü genişletir: “Report”, “Prepared Report”, “Auto Email Report” ve “File”. Frappe genişletme sınıflarını asıl sınıfın önüne koyar (`model/document.py:207`). Başka uygulama da aynı türü genişletebilir.

Bu yüzden motorun her yöntemi denetimden sonra `super()` çağırır. Böylece sıradaki sınıfın yöntemi de çalışır. Bu yol yalnız Frappe 16'da vardır (D-15).

### Bağlantı araması

Bağlantı araması olağan yolda `frappe.get_list` kullanır. Liste kancası çalışır.

Bir bağlantı alanı ya da uygulama kendi arama işlevini verebilir. Frappe o işlevin sonucunu olduğu gibi döner (`desk/search.py:133`). Uygulama türün aramasını `standard_queries` kancasıyla da değiştirebilir (`desk/search.py:125`). Böyle bir işlev kuralı ve alan seviyesini atlayabilir. İşlev kayıtları gizli bir alana göre de seçebilir. Sonucu sonradan süzmek bunu düzeltmez.

Bu yüzden kural şudur. Kurallı kayıt türünde yalnız Frappe'nin standart araması çalışır.

Bütün özel arama işlevleri kurallı türde reddedilir. Ret bütün kullanıcılar içindir. “Administrator” için de geçerlidir. Kullanıcının bütün kayıtları görmesi sonucu değiştirmez. Kuralsız türde özel arama Frappe'nin olağan davranışıyla çalışır.

İzin listesi yoktur. `access_rule_allowed_queries` kancasının etkisi yoktur. Bir test bunu sınar.

Sonucu şudur: Bir kayıt türüne kural yazılınca o türün ERPNext'teki özel araması kapanır. Arama alanı standart aramaya dönmelidir.

Motor Frappe'nin iki arama ucunu ve bağlantı doğrulama ucunu `override_whitelisted_methods` kancasıyla sarar (`__init__.py:1577`). İki sarmalayıcı aramadan önce `select` iznini arar. Güvenlik kapısı her uçta açık izin denetimi ister. Bunun bir yan etkisi vardır. “DocType” türünde okuma izni olmayan kullanıcı kayıt türü adı arayamaz.

#### Bağlantı doğrulama ucu

Frappe'nin bir ucu daha istemciden arama işlevi alır. Uç `frappe.client.validate_link_and_fetch` ucudur. Form bir bağlantı alanının değerini bu uçla doğrular. Uç aramayı Python'dan çağırır (`client.py:459`). Bu çağrı iki arama ucundaki kapıdan geçmez.

Kural öz denetimi bu açığı buldu. Bir test açığı gerçek istekle gösterdi. Özel arama işlevi kaydı bulunca uç kaydın adını döndü. Kullanıcı göremediği bir kaydın var olduğunu öğrendi. Alan değerleri sızmadı, çünkü Frappe onları okuma izniyle getirir (`client.py:514`).

Motor bu ucu da aynı kancayla sarar. Sarmalayıcı önce aynı kapıyı çağırır, sonra Frappe'nin işlevine devreder. Standart doğrulama değişmez.

Bir test üç sarmalayıcının girdilerini Frappe'nin işlevleriyle karşılaştırır. Frappe yeni bir girdi eklerse test başarısız olur.

Kapanmayan bir yol vardır. `address_query` işlevi “Address” türü için aramayı Python'dan çağırır (`contacts/doctype/address/address.py:331`). Bu yol yalnız iki koşul birlikte olursa açılır. “Address” türüne kural yazılmış olmalı. Bir uygulama da bu tür için `standard_queries` işlevi tanımlamış olmalı. Bugün ikisi de yoktur. Madde 18. bölümdeki ertelenen işlerdedir.

#### Python'dan çağrı

Kural HTTP ucunda kendiliğinden çalışır. Python kodu Frappe'nin arama işlevini doğrudan çağırırsa sarmalayıcıdan geçmez. Motor bunu Frappe'yi değiştirmeden engelleyemez (M-4).

Bu yüzden iki önlem vardır:

- Python kodu aramayı `platform_core.access.api.search_link` ile yapar. Bu işlev aynı kurala uyar. Yalnız denetim isteyen kod `link_search_guard` işlevini çağırır.
- Bir test `platform_core` paketini tarar. Frappe'nin arama işlevini doğrudan çağıran dosya bulursa test başarısız olur.

Bu tarama yalnız `platform_core` paketini kapsar. Başka uygulamaların kodu taranmaz.

### Kapsanmayan yüzeyler

Şu yüzeyler bu turda sınanmaz. Hepsi durum dosyasında `not_run` olarak yazılır.

- Dosya ve ekler,
- arka plan işleri,
- anlık bildirimler (“realtime”),
- genel arama.

## 10. Paylaşılmış kayıt kuralı nasıl etkiler?

Frappe'de paylaşım kancadan sonra gelir. Paylaşılan kayıt kuralı aşar.

| Bulgu | Kaynak |
| --- | --- |
| Tek kayıtta izin yoksa Frappe paylaşıma bakar. Kanca reddi de bu yola düşer. | `permissions.py:209`, `permissions.py:211` |
| Listede paylaşılan kayıtlar öteki koşullara “ya da” ile eklenir. | `database/query.py:1681`, `database/query.py:1684` |
| Frappe bu davranışı açıkça yazar: Paylaşılan kayıt bütün kısıtları aşar. | `database/query.py:1604` |
| Paylaşmak için kayıtta `share` izni gerekir. Bu denetim kayıtla yapılır. | `share.py:143` |
| Paylaşılabilen işlemler `read`, `write`, `share`, `submit`, `email` ve `print` olur. | `permissions.py:180` |

Karar şudur: Motor paylaşımı engellemez. Paylaşım bilinçli bir izin vermedir. Motor şunları sağlar:

1. Liste ve tek kayıt aynı sonucu verir. Paylaşılan kayıt ikisinde de görünür.
2. Kuralın dışındaki kullanıcı kaydı paylaşamaz. `share` işlemi kayıt kancasından geçer ve `allow_read` kuralını arar.
3. Açıklama ucu paylaşımı ayrı bir neden olarak gösterir.
4. Testler paylaşılmış kayıtla da çalışır (G-12).

Silme ve iptal paylaşılamaz. Paylaşılan kayıtta bu işlemler kurala takılır.

Sahipliğin zorunlu olduğu bir kayıt türü olabilir. Bu durumda uygulama sahipliği kendi ucunda ayrıca doğrular (G-12). Site yöneticisi paylaşımı “System Settings” içinden tümüyle de kapatabilir (`permissions.py:112`).

Karar sitesi paylaşım ilişkilerini G-122 maddesine bırakır. O madde P5 fazındadır. Bu not o maddeyi kapsamaz.

### ERPNext'in çalışan izni

ERPNext çalışana kullanıcı bağlanınca bir “User Permission” kaydı açabilir. Bunu “Employee” türündeki `create_user_permission` alanı belirler (`erpnext/setup/doctype/employee/employee.py:232`). Bu kayıt da kayıtları daraltır. Kullanıcı yalnız kendi çalışan kaydına bağlı kayıtları görür.

Bu katman motordan bağımsızdır. İki katman birlikte uygulanır. Bir kayıt ikisinden de geçmelidir.

Bunun bir sonucu vardır. Yöneticiye `all` kuralı yazılsa bile “User Permission” kaydı yöneticiyi daraltır. Kiracı yöneticisi iki katmandan birini seçmelidir. Bu motoru kullanan uygulama çalışanı `create_user_permission` kapalı açmalıdır. Testler de çalışanları böyle açar.

Açıklama ucu bu durumu `user_permission` nedeniyle gösterir.

## 11. Yapay zekâ katmanı aynı sonucu nasıl alır?

Yapay zekâ katmanı ayrı bir yetki yolu kurmaz. Katman kullanıcının kimliğiyle Frappe'nin aynı işlevlerini çağırır. Kancalar o işlevlerin içindedir.

`platform-core-yz` dalındaki kod okundu:

| Araç | Çağırdığı yol | Sonuç |
| --- | --- | --- |
| `list_documents` | `frappe.get_list` | Liste kancası çalışır. |
| `get_document` | `check_permission("read")` ve alan silme | Kayıt kancası ve izin seviyesi çalışır. |
| Yazma araçları | Onaydan sonra kaydın `save` yolu | Kayıt kancası çalışır. |
| `run_report` | `frappe.desk.query_report.run`, Python'dan | Rapor kapısı çalışır. Kapı “Report” kaydının içindedir. Katman önce `access.api.report_guard` işlevini de çağırır. |

- `erisim` modülü `yapay_zeka` modülünü içe aktarmaz. `yapay_zeka` modülü yalnız `platform_core.access.api` yolunu çağırır. Öteki bağ Frappe'nin kancalarıdır.
- Yapay zekâ kuralları yalnız motorun kendi araçlarıyla değiştirir. Araçlar aşağıdaki tablodadır. Genel yazma araçları “Access Rule” türüne kapalıdır (O-28). Yazma yine öneri ve insan onayı ister.
- Yapay zekâ alan seviyesini `yapay_zeka` modülünün yönetim araçlarıyla değiştirir. O dalda `set_field_property` ve `set_role_permission` araçları vardır.
### Motorun kendi araçları

Motor dört aracı `ai_tools` kancasıyla bildirir (D-9). Kod `access/ai_tools.py` dosyasındadır. Bildirim biçimi yapay zekâ sözleşmesinin `x-ai-tools-hook` bölümünden alındı.

| Araç | Türü | İşi |
| --- | --- | --- |
| `list_access_rules` | Okuma | Kuralları listeler. Yalnız “System Manager” görür. |
| `explain_access` | Okuma | Bir kullanıcının bir kayda neden eriştiğini ya da erişemediğini açıklar. |
| `propose_access_rule` | Yazma | Yeni kural önerir. |
| `propose_access_rule_change` | Yazma | Kayıtlı kuralda değişiklik önerir. Kuralı kapatmak da buradadır. |

- Yazan iki araç önizleme döner. Kaydı ancak insan onayından sonra katman yazar.
- Yazan iki araç `destructive` bayrağını taşır. Kural eklemek ve daraltmak erişimi kaldırabilir.
- Önizleme erişimi kaybedecek rolleri sayar.
- Değişiklik aracı `versioned` bayrağını taşır. Sürüm kaydın `modified` değeridir.
- Yeni kural önerisinin sürümü o kayıt türünün bütün kurallarının özetidir. Araya başka kural girerse onay reddedilir.
- Araçlar yalnız yapılandırılmış alan alır. SQL metni ya da ham koşul alan girdi yoktur. Girdi modeli bilinmeyen alanı reddeder.
- Süzgeç satırları elle yazılan kuralla aynı doğrulamadan geçer.
- Her araç iznini kendisi denetler. Araç `ignore_permissions` kullanmaz.
- “PLT Access Rule” türü genel yazma araçlarına kapalıdır (O-28). Motor türü `ai_write_closed_doctypes` kancasına yazar. Kural yalnız yukarıdaki iki yazma aracıyla değişir. O araçlar kuralı doğrular ve erişimi kaybedecek rolleri sayar.

`access/tests/test_ai_tools.py` içindeki `TestGenericWriteToolsAreClosed` bu kancayı doğrular. Test ayrıca motorun kendi yazma araçlarının açık kaldığını denetler. Kanca sözleşmesi `backend/contracts/platform_core-access.openapi.yaml` dosyasının `x-hooks` bölümündedir.

Yapay zekâ katmanı `backend` dalındadır. `ai/policy.py` içindeki `is_closed_by_app` kancayı okur. `ai/tests/test_gap_analysis.py` içindeki `test_access_rule_changes_only_through_admin_tools` genel yazma araçlarının reddini sınar. Araçlar gerçek MCP ucundan sınanmadı.

## 12. Önbellek

Kanca her izin denetiminde çalışır. Motor kural listesini istek başına bir kez okur. Liste yalnız o istek boyunca saklanır.

İstekler arasında ortak önbellek yoktur. Ortak önbellek şu yarışa açıktır ve bir test bunu doğrular:

1. Birinci istek eski, geniş kuralı okur.
2. Yönetici ikinci istekte kuralı daraltır. Değişiklik kesinleşir ve önbellek silinir.
3. Birinci istek eski kuralı ortak önbelleğe geri yazar.
4. Sonraki istekler kaldırılmış yetkiyle çalışır.

Ortak önbellek olmadığı için bu yol kapalıdır. Bedeli istek başına 1 sorgudur. Ölçüm 7. bölümdedir.

- Kural değişince sonuç sonraki istekte değişir. Bu davranış testle sınanır.
- Kuralı değiştiren istek kendi sakladığı listeyi de siler.
- Özne değerleri de yalnız istek boyunca saklanır. Böylece `reports_to` değişikliği sonraki istekte etki eder.
- Süren bir istek kendi veritabanı görüntüsünü kullanır. O istek bitene kadar eski kuralı görebilir. Bu, veritabanı işlemlerinin olağan davranışıdır.

### Kural değişen istekte liste saklanmaz

Bir istek kuralı değiştirirse motor o isteğin kalanında kural listesini saklamaz. Her denetim listeyi veritabanından okur.

Nedeni kısmi geri almadır. Kod bir geri dönüş noktası açabilir ve yalnız oraya dönebilir. Frappe bu durumda geri alma olayını çalıştırmaz (`database/database.py:1212`). Motor geri almayı öğrenemez. Saklanan liste geri alınmış geniş kuralı taşımaya devam ederdi.

İki test bunu sınar. Biri kısmi geri almayı, öteki tam geri almayı sınar. İkisinde de dar kural geri gelir.

Bedeli şudur: Kural değiştiren istek her izin denetiminde 1 sorgu daha açar. Kural değiştirmeyen istek etkilenmez.

## 13. Uçlar

Sözleşme `contracts/platform_core-access.openapi.yaml` dosyasındadır. Uç dosyası `api/access.py` olur. İş kuralı `erisim` klasöründe durur. Klasörün bugünkü adı `access` olur.

| Yol | Yöntem | Kimlik | İşi |
| --- | --- | --- | --- |
| `platform_core.api.access.explain_permission` | GET | Oturum | Bir kayıtta iznin nedenini açıklar. |
| `platform_core.api.access.get_access_summary` | GET | Oturum | Öznenin bir kayıt türündeki kapsamlarını döner. |
| `platform_core.api.access.set_field_level` | POST | “System Manager” | Alanın izin seviyesini değiştirir. |
| `platform_core.api.access.set_level_access` | POST | “System Manager” | Role bir seviye için okuma ve yazma izni verir. |

Kural ekleme, değiştirme ve silme için ayrı uç yazılmadı. Frappe'nin hazır REST ucu yeter: `/api/v2/document/Access Rule`. Bu uç rol iznini ve kayıt doğrulamasını zaten uygular (A-1).

### Açıklama ucu bilgi sızdırmaz

Açıklama ucu kayıt varlığını ele verebilir. Bu yüzden yanıt çağırana göre değişir.

- Çağıranın kayıt türünde okuma izni olmalıdır. İzin yoksa uç 403 döner. Kayıt türü yoksa da 403 döner.
- Olağan kullanıcı yalnız kendi iznini sorabilir. Ret nedeni tek değerdir: `not_permitted_or_missing`. Kayıt yoksa da aynı değer döner. Rolün izni yoksa da aynı değer döner.
- “System Manager” başka kullanıcıyı da sorabilir. Yanıt kuralları tek tek sayar.

## 14. Testler

Testler `access/tests/` klasöründedir. Testler isteği Frappe'nin WSGI uygulamasından geçirir (D-6). Bu yol `yapay_zeka` testlerinin yoluyla aynıdır (A-2).

Beklenen sonuçlar bu nottan, sözleşmeden ve karar sitesinden gelir (D-1).

| Dosya | Sınadığı davranış | Kaynak |
| --- | --- | --- |
| `test_kayit_kurali.py` | Çalışan yalnız kendi kaydını görür. Ret durumu da sınanır. | G-60, yol haritası P1 satır 4 |
| `test_hiyerarsi.py` | Yönetici ekibini görür. Başka ekibi görmez. | G-60, G-104 |
| `test_alan_duzeyi.py` | Kısıtlı alan dönmez ve yazılamaz. | G-61 |
| `test_yuzeyler.py` | Liste, kayıt, liste raporu ve dışa aktarma aynı kümeyi verir. | G-121 |
| `tests/test_surface_matrix.py`, `test_realtime.py` | Anlık olay odası, yazdırma, genel arama, dosya ve ekler, içe aktarma ekranından dışa aktarma, yapay zekâ araçları ve izin seviyeli alan. Matris `docs/access-surface-matrix.md` belgesindedir. | G-121 |
| `tests/test_pdf_surface.py`, `tests/test_background_job_surface.py` | PDF indirme ve arka plan işi kural dışı kaydı reddeder. | G-121 |
| `test_paylasim.py` | Paylaşılan kayıt iki yüzeyde de görünür. | G-12 |
| `test_kural_degisimi.py` | Kural değişince sonuç sonraki istekte değişir. | Görev belgesi |
| `test_uclar.py` | Dört ucun izni, girdisi ve çıktısı. | Sözleşme |
| `test_sorgu_sayisi.py` | Liste sorgu sayısı kayıt sayısıyla artmaz. | P-1 |
| `test_inceleme.py` | Bağımsız incelemenin bulguları, bölüm ve şirket kapsamları, işleçler. | R-9 |
| `test_second_review.py` | İkinci incelemenin üç bulgusu. | R-9 |
| `test_ai_tools.py` | Dört yapay zekâ aracının bildirimi, izni, önizlemesi ve sürümü. | D-9, yapay zekâ sözleşmesi |
| `test_report_rules.py` | Rapor kuralları: hazır rapor, sorgu raporu, betik raporu, zamanlanmış e-posta raporu. | R-9, kararlar A, B, C, E |
| `test_rule_cache.py` | Kural değişen istekte kısmi ve tam geri alma. | R-9 |
| `test_auto_email_report.py` | Zamanlanmış e-posta raporu: herkese kapalı olması, zamanlayıcı ve migrate temizliği. | R-9, D-6 |

Güvenlik kapısı uç testlerini modülün yanında ister. Bu yüzden iki dosya daha vardır:

- `api/test_access.py` dört ucun misafir ve yabancı veri reddini sınar.
- `access/test_reports.py` sorgu raporu kapısını sınar.
- `access/test_link_search.py` bağlantı araması süzgecini sınar.

Testler önce kancalar kapalıyken çalıştırıldı. 83 testten 80'i beklenen nedenle başarısız oldu (D-2). Örneğin çalışan bütün kayıtları gördü ve başkasının kaydı 200 döndü. Kancalar açılınca testler geçti.

### Test siteleri atılabilir sitelerdir

Adı `test-` ile başlayan siteler normal test siteleridir. Bu siteler atılabilir. İçlerinde korunacak veri yoktur.

Erişim testlerinin ortak test sınıfı bu sitelerde her sınıfın sonunda bütün “Access Rule” kayıtlarını siler. Bu temizlik kabul edilmiştir. Karar orkestratörün kararıdır ve 22 Kasım 2026 Pazar günü verildi.

Sonuçları şunlardır:

- Erişim testleri yalnız test sitesinde çalıştırılır. Korunacak kuralı olan bir sitede çalıştırılmaz.
- Başka bir uygulama test sitesine kural kurarsa erişim testleri o kuralları da siler. O uygulamanın testi kuralını kendi hazırlığında yeniden kurmalıdır.
- Ortak test sınıfı test kullanıcılarının “User Permission” kayıtlarını da siler. Bu da aynı karara girer.
- Ölçüm komutu bu kuralın dışındadır. Komut yalnız O-35'teki `perf-` sitesinde çalışır ve yalnız kendi kayıtlarını siler (20. bölüm).

## 15. Bağımsız inceleme

Motor yetki kodudur. Bu yüzden kod art arda bağımsız incelemelerden geçti (R-9). İnceleyenler yalnız okudu. Her bulgu için önce başarısız test yazıldı, sonra kod düzeltildi.

Bu bölüm kural anlatmaz. Geçerli kurallar 3. ile 13. bölümler arasındadır. Burada yalnız incelemelerin neyi değiştirdiği yazılıdır.

### İncelemelerin kapattığı açıklar

| Açık | Bugünkü durum | Kural nerede |
| --- | --- | --- |
| Hazır rapor yolu kapıyı atlıyordu. | Kurallı veride hazır rapor herkese kapalı. | 9. bölüm |
| Sıradaki hazır rapor işi çalışabiliyordu. | İş başında reddediliyor. | 9. bölüm |
| Süzgeçsiz `all` kuralı gizli alanı raporda açıyordu. | Sorgu ve betik raporu yalnız “System Manager” rolüne açık. | 9. bölüm |
| Rapor kapısı çalışan raporu yanlış belirliyordu. | Kapı başvuruyu yalnız “Custom Report” türünde izliyor. | 9. bölüm |
| E-posta raporu başkasının yetkisiyle çalışabiliyordu. | Kurallı veride e-posta raporu herkese kapalı. | 9. bölüm |
| Özel arama işlevi kuralı atlayabiliyordu. | Kurallı türde yalnız standart arama çalışıyor. | 9. bölüm |
| Test yardımcısı uç olarak açıktı. | Yardımcılar uç değil. Bir test bunu denetliyor. | 14. bölüm |
| Eski kural istekler arası önbellekte kalabiliyordu. | İstekler arası önbellek yok. | 12. bölüm |
| Kısmi geri alma istek içindeki listeyi temizlemiyordu. | Kural değişen istekte liste saklanmıyor. | 12. bölüm |
| Sayı değeri kuralı geçiyordu. Liste değeri sunucu hatası veriyordu. | Yeni değer metne çevriliyor. Liste boş sayılıyor. | 6. bölüm |
| Sonsuz sayı süzgeç değeri olarak kabul ediliyordu. | Kural kaydedilirken reddediliyor. | 3. bölüm |
| Açıklama ucu olağan kullanıcıya iki ret nedeni dönüyordu. | Tek neden dönüyor. | 13. bölüm |
| Alan düzeyi uçları korumalı türleri ayırmıyordu. | Korumalı türler reddediliyor. | 8. bölüm |

Bir bulgu doğrulanmadı. İstemci kaydın adını değiştirerek başkasının kaydına ulaşamıyor. Üç test bu yolu gerçek istekle sınar. Testler kalıcıdır.

### Denenen ve bırakılan çözümler

Aşağıdaki çözümler bir süre kodda kaldı ve sonra kaldırıldı. Hiçbiri geçerli kural değildir.

| Bırakılan çözüm | Neden bırakıldı |
| --- | --- |
| İstekler arası kural önbelleği | Eski görüntülü bir istek kaldırılmış yetkiyi geri yazabiliyordu. |
| Betik raporu için bildirim ve kod denetimi | Takma ad ve `user` girdisi denetimi atlatıyordu. Böyle bir denetim eksiksiz olamaz. |
| Özel arama için izin listesi | Aynı kod denetimine dayanıyordu. |
| Özel arama sonucunu süzme | İşlev kayıtları gizli bir alana göre seçebilir. Süzme bunu düzeltmez. |
| E-posta raporunu kayıttaki kullanıcının oturumuyla çalıştırma | Oturum değiştirmek oturum verisini siliyordu. |
| E-posta raporu için “System Manager” onayı ve ayar izi | Rapor tanımı değişince eski onay geçerli kalıyordu. |

### Özne alanlarını koruyun

Motor özneyi “Employee” kaydından okur. Bu kayıttaki `user_id`, `reports_to`, `department` ve `company` alanları kapsamı belirler. Çalışan bu alanları değiştirebilirse kendi kapsamını genişletir.

Bu yüzden bir koşul zorunludur. Uygulama çalışana kendi “Employee” kaydında yazma izni verebilir. O uygulama bu dört alanı izin seviyesiyle kapatır. Bu koşul kural şablonları turunda testle denetlenir (G-104).

### Frappe'nin bilinen iki davranışı

- Kanban panosu sütun sayısını izin uygulamadan sayar (`desk/doctype/kanban_board/kanban_board.py:531`). Kural dışı kayıtların sayısı görünebilir. Son kullanıcı yönetim ekranını görmez (D-5).
- `frappe.client.get` ucu süzgeçle çağrılınca iki ayrı hata döner. Kural dışı kayıt izin hatası verir. Olmayan kayıt bulunamadı hatası verir. Bu fark bir alanın değerini sınamaya yarayabilir.

İki davranış da inceleyenin kod okumasına dayanır. Bu tur ikisini de sınamadı. İkisi 18. bölümdeki tabloda kapanma koşuluyla yazılıdır.

## 16. Görünen metnin dili

Görünen metnin kaynağı İngilizcedir (D-12, O-21). Türkçesi `platform_core/translations/tr.csv` dosyasındadır. Dosyanın üç sütunu vardır: kaynak, çeviri ve bağlam (O-23).

- Kayıt türünün adı, alan etiketleri ve alan açıklamaları İngilizcedir. Çeviri satırlarının bağlamı “Access Rule” olur. Örneğin “Scope” başka yerde başka anlam taşıyabilir.
- Hata ve uyarı iletileri `frappe._` ile yazılır. Çeviri satırlarının bağlamı boştur.
- Yapay zekâ araçlarının açıklamaları da İngilizcedir ve çeviri dosyasında karşılığı vardır.
- Kullanıcının dili Türkçeyse etiket ve ileti Türkçe görünür. Dil İngilizceyse İngilizce görünür. Bir test bunu sınar.
- Bir test motorun her görünen metninin çeviri dosyasında karşılığı olduğunu sınar. Yeni ileti karşılıksız eklenirse test başarısız olur.

Kod adları bu işte değişmedi. Örneğin `erisim` klasörünün adı aynıdır. Adları naming-history-fix betiği değiştirir.

## 17. Bağımlılık ve sınırlar

- `erisim` modülü öteki `platform_core` modüllerini içe aktarmaz. Öteki modüller yalnız `platform_core.access.api` yolunu çağırır. Bu yön proje kaydındadır.
- Motor “Employee”, “Department” ve “Company” kayıt türlerini adla kullanır. Bu türler ERPNext'ten gelir. Kiracı sitesi ERPNext taşır (proje kaydı, sürümler tablosu).
- ERPNext kurulu değilse çalışana bağlı kapsam kaydedilemez. `own` kapsamı `owner` alanıyla yine çalışır.
- Motor Frappe'nin ve ERPNext'in kodunu değiştirmez (M-4).
- Motor zamanlanmış iş kurmaz (D-6).

### Motoru kullanan yerler

B-6 kuralı ortak işlev değişince kullanan yerlerin bulunmasını ister. Liste 22 Kasım 2026 Pazar günü depo aramasıyla çıkarıldı.

| Kullanan yer | Kullandığı yol | Tür |
| --- | --- | --- |
| `hooks.py` | Motorun kanca işlevleri ve sınıf ekleri | Bağlama |
| `api/access.py` | `explain` ve `field_level` modülleri | Motorun kendi uçları |
| `yapay_zeka` modülü | `platform_core.access.api.report_guard` | Açık yol |
| `shell/native_metadata.py` | `platform_core.access.link_search.search_link` adı, metin olarak | İç yol |
| `e2e/preview/site-seed.py` | `platform_core.access.tests.base` içindeki örnek veri | Test yardımcısı |

İç yolu kullanan tek yer kabuk modülüdür. Kabuk, Website User için izinli yöntem listesinde sarmalayıcının adını yazar. Modül sınırı denetimi metni görmez. Bu yüzden bir test paketi tarar. Açık yol dışında yeni bir kullanım çıkarsa test başarısız olur. Sarmalayıcının adı değişirse kabuk dosyası da değişmelidir.

`e2e` klasörü motorun test örnek verisini kullanır. `tests/base.py` içindeki adlar değişirse o betik de değişmelidir.

### Tasarım ilkeleri incelemesi

S-1 kuralı yeni sınıflarda ilkelerin incelenmesini ister. Motorun sınıfları şunlardır: “Access Rule” kaydının sınıfı ve dört sınıf eki.

| İlke | Durum | Not |
| --- | --- | --- |
| Tek görev | Uyar | Her modülün bir işi var. `rules` kuralı okur, `engine` koşulu kurar, `reports` rapor kapısıdır, `link_search` arama kapısıdır. |
| Genişlemeye açıklık | Uyar | Yeni kapsam `SCOPES` ve `engine.scope_criterion` içine eklenir. Var olan kapsamların kodu değişmez. |
| Yerine geçebilirlik | Uyar | Dört sınıf eki her yöntemde `super()` çağırır ve aynı değeri döner. Frappe'nin sınıfı beklenen gibi çalışır. Kanıt 9. bölümdedir. |
| Dar arayüz | Uyar | Öteki modüller yalnız `access.api` içindeki üç işlevi görür. |
| Bağımlılık yönü | Uyar | Motor öteki `platform_core` modüllerini içe aktarmaz. Modül sınırı denetimi bunu sınar. |

Bilinen bir taviz vardır. `reports.py` dört sınıf ekini ve kapı işlevlerini tek dosyada tutar. Dosya 360 satırı geçti. Hepsi aynı kuralı uygular, bu yüzden bölünmedi. Yeni bir yüzey eklenirse dosya bölünmelidir. Bu taviz veri ya da yetki ihlali değildir.

## 18. Ertelenen işler

Bu bölüm bilerek bırakılan eksikleri sayar (O-3). Orkestratör bu tabloyu proje kaydının ortak borç listesine taşır. Bu işlerin sorumlusu erişim motoru işidir.

| İş | Etki | Neden ertelendi | Kapanma koşulu |
| --- | --- | --- | --- |
| Erişim kuralı kaydındaki `app` alanı | Kural hangi uygulamadan geldiğini söylemez. | Alan bu motorun kayıt türündedir. HRMS TR kendi kurallarını kurulum dosyasındaki adlarıyla bulur. Bu yüzden G-104 işi alanı eklemedi (AJA-7177). | İkinci bir uygulama kural şablonu getirir ve alan testiyle eklenir. |
| Paylaşım, takım ve proje üyeliği ilişkileri | Kural yalnız sahip, ekip, bölüm ve şirket kapsamını bilir. | Karar sitesi P5 fazına koyar. | G-122 yapılır. |
| Rol ve rol izni yönetim uçları | Rol izni yönetim ekranından verilir. | Bu işin sahibi belli değil. | G-62 için sahip atanır ve uçlar yazılır. |
| Süzgeçte `>`, `<` ve `like` işleçleri | Kural aralık koşulu yazamaz. | Şimdilik ihtiyaç yok (A-5). | İlk gerçek ihtiyaç doğar ve işleç testiyle eklenir. |
| Kiracı yöneticisi rolü (“Tenant Admin”) | Yönetim uçları “System Manager” ister. | Rol henüz tanımlı değil. | G-62 rolü tanımlar ve uçlar o rolü kabul eder. |
| “Address” türünde `address_query` yolundaki arama | Özel arama işlevi kapıdan geçmeden çalışabilir. Yol yalnız türe kural ve `standard_queries` işlevi birlikte yazılırsa açılır. | Bugün ikisi de yok. Kodda `BORC(scale)` ile işaretli. | “Address” türüne ilk kural yazılmadan önce uç sarılır. |
| Seçenek değerlerinin Türkçesi (`own`, `team` gibi) | Yönetim ekranında beş seçenek İngilizce görünebilir. | Çeviri dosyası ortaktır. Bağlamsız `all` satırı bütün uygulamayı etkiler. | Çeviri sahibi bağlamlı satır yolunu belirler. |
| Kanban panosunun sütun sayısı | Kural dışı kayıtların sayısı görünebilir. | Frappe'nin davranışıdır ve bu tur sınamadı. | Bir test davranışı doğrular. Doğruysa pano kurallı türde kapatılır. |
| `frappe.client.get` ucunun iki ayrı hatası | Fark bir alanın değerini sınamaya yarayabilir. | Frappe'nin davranışıdır ve bu tur sınamadı. | Bir test davranışı doğrular. Doğruysa uç tek hata dönecek biçimde sarılır. |
| Semantik ad düzeltmesi: `erisim` klasörü ve test dosyalarının Türkçe adları | Kod adları İngilizce kuralına uymaz (H-10). | Var olan adları ortak betik değiştirir. | naming-history-fix betiği bu dalda çalıştırılır. |
| Eşzamanlı yük altında performans | Ölçüm tek istekle yapıldı (O-31). | Araç P1 işidir. | G-149 kurulur ve ölçüm yük altında yinelenir. |

Tablodaki eski “Uygulamaya özel kural şablonları” işinin bir parçası kapandı. HRMS TR kural şablonlarını `apps/hrms_tr/hrms_tr/fixtures/03_access_rule.json` dosyasıyla kurar. Yetki tablosu testi bu şablonları denetler (G-104, AJA-7177). Kalan parça tablodaki `app` alanıdır.

## 19. Geri dönüş

Motor `hooks.py` dosyasındaki kendi satırlarıyla bağlanır. Bu satırlar şunlardır:

- iki izin kancası (`permission_query_conditions`, `has_permission`),
- üç ucun yerine geçen `override_whitelisted_methods` satırları,
- dört sınıf eki (`extend_doctype_class`),
- “Role” ve “DocType” olaylarındaki `rules.clear_cache` satırları,
- `after_install`, `after_migrate` ve `before_job` satırları,
- `ai_tools` ve `ai_write_closed_doctypes` listelerindeki motor değerleri.

Geri dönüşün iki yolu vardır.

1. **Kuralları kapatmak.** Yönetici bütün “Access Rule” kayıtlarında `is_active` alanını kapatır. Hiçbir tür kurallı kalmaz. Frappe'nin olağan izinleri geçerli olur. Sorgu raporu, hazır rapor ve özel arama yeniden çalışır. Kod değişmez.
2. **Satırları silmek.** Geliştirici yukarıdaki satırların hepsini siler. Yalnız iki izin kancasını silmek yetmez. Öteki satırlar kaldıkça rapor ve arama kapıları etkin kurallara bakmayı sürdürür.

İki yolda da “Access Rule” kayıtları veritabanında kalır. Veri geçişi gerekmez.

Motorun kapattığı e-posta raporları kendiliğinden açılmaz. Yönetici onları elle açar. Motor `migrate` sırasında kaç kaydı kapattığını günlüğe yazar. Kayıt adını yazmaz, çünkü ad rapor başlığından gelir ve başlıkta kişi adı olabilir. Yönetici kapalı kayıtları e-posta raporu listesinde görür.

## 20. Performans sınırı (O-31)

Sınır sunucu süresinin p95 değeri içindir. p95, ölçümlerin yüzde 95'inin altında kaldığı değerdir. Bu değer okuma uçlarında 500 milisaniyeyi geçmez. Yazma uçlarında 1 saniyeyi geçmez.

Ölçümü elle başlatılan bir komut yapar:

```bash
bench --site <site> execute platform_core.access.tests.performance.measure
```

- Komut 200 çalışan ve 2.000 kayıt kurar. Sonra her ucu 50 kez çağırır. Sonunda örnek veriyi siler.
- İstekler Frappe'nin WSGI uygulamasından geçer. Süre isteğin tamamıdır. Ağ süresi sayılmaz.
- HRMS TR'nin izin kaydı türü başka işin klasöründedir. Bu yüzden ölçüm o türle yapılmadı.

Komut proje kaydının O-35 kuralına uyar:

1. Komut yalnız ayrı bir deneme sitesinde çalışır. Sitenin adı `perf-` ile başlar ve `.localhost` ile biter. Site ayarında `allow_performance_fixture` değeri 1 olmalıdır. Başka sitede komut veri oluşturmadan durur.
2. Komut başlamadan önce iş kuyruğuna bakar. Kuyrukta iş varsa komut veri oluşturmadan durur. Komut kuyruğu çalıştırmaz, çünkü bekleyen iş başka işe ait olabilir.
3. Komut yalnız kendi oluşturduğu kayıtları siler. Kayıtları tür ve ad çiftiyle seçer. Başka türde aynı adı taşıyan bir kaydın iz satırları yerinde kalır.
4. Komutun HTTP ucu yoktur.

Deneme sitesi şöyle kurulur. Yönetici `perf-access.localhost` gibi bir site açar ve ERPNext ile `platform_core` uygulamalarını yükler. Sonra `bench --site <site> set-config allow_performance_fixture 1` komutunu çalıştırır. Ölçüm bitince site silinebilir. Komutun kendi isteklerinin kuyruğa bıraktığı işler o sitenin kuyruğunda kalır.

Komut yalnız kendi geçici verisiyle çalışır. Her çalışma şunları kurar ve sonunda siler:

- bir kayıt türü,
- üç rol,
- dört kullanıcı,
- bir şirket,
- çalışanlar, kayıtlar ve kurallar.

Bunların adları çalışmanın işaretini taşır. Temizlik işarete göre siler. Bu yüzden ölçüm yarıda kalsa da temizlik hepsini bulur. İstekle açılan kayıt da buna dahildir.

Komut sitede önceden var olan hiçbir şeye dokunmaz. Kullanıcı, rol, izin satırı, kullanıcı izni (“User Permission”), kural ve kayıt aynı kalır. Komut testlerin ortak hazırlığını çağırmaz. O hazırlık kullanıcı izinlerini siler ve test türlerine izin satırı ekler.

Komutun testleri iki türdür.

| Tür | Ne yapar | Nerede koşar |
| --- | --- | --- |
| Mantık testleri (13 test) | Komutun kararlarını uydurma veriyle sınar. Veritabanına yazmaz. | Her sitede |
| Gerçek çalıştırma testleri (10 test) | Komutu gerçekten çalıştırır. Ölçümden önce ve sonra 22 tabloyu karşılaştırır. | Yalnız O-35'teki `perf-` sitesinde |

Gerçek çalıştırma testleri veritabanını değiştirir. Bu yüzden komutla aynı kurala uyar. Başka sitede bu testler atlanır ve atlama nedeni yazılır. Testler ortak kuyruğu çalıştırmaz ve boşaltmaz. Ölçüme yalnız testlere ayrılmış bir kuyruk gösterilir.

Mantık testleri şunları sınar: site adı ve ayarı, yanlış sitede durma, dolu kuyrukta durma, yarıda kalınca temizliğin çalışması, her ucun en az 50 kez çağrılması, sonucun `pass` ya da `fail` olması ve iz satırlarının tür ve ad çiftiyle seçilmesi.

Süre sınırı testi beklenen değeri ölçüm kodundan almaz. Değerler testte ayrıca yazılıdır ve proje kaydının O-31 kuralından gelir: okuma 500 milisaniye, yazma 1.000 milisaniye. Ölçüm kodundaki sınır değişirse test başarısız olur.

#### `perf-` sitesinde geri yükleme yoktur

Dokuzuncu inceleme gerçek çalıştırma testlerinde iki şey buldu. Testlerin dış hazırlığı `perf-` sitesindeki eski bir yazma iznini geri yüklemiyor. Ortak test sınıfının temizliği de `perf-` sitesindeki başka kuralları siliyor.

Karar: Bu iki bulgu için kod değişmez. Gerekçe O-35 kuralıdır. `perf-` sitesi yalnız ölçüm için kurulan atılabilir bir sitedir. Ölçüm bitince site silinebilir ve geri yükleme gerekmez. Bu sitede korunacak izin ya da kural yoktur. Karar orkestratörün kararıdır ve 22 Kasım 2026 Pazar günü verildi.

Sonucu şudur: Gerçek çalıştırma testleri yalnız bu iş için kurulan bir `perf-` sitesinde çalıştırılır. Başka amaçla kullanılan bir site `perf-` adıyla açılmaz.

Temizlik Frappe'nin yazdığı iz kayıtlarını da siler. İz kaydını tür ve ad çiftiyle seçer. Yalnız çalışmanın başından sonra yazılanları siler. Çalışan numarası gibi adlar silmeden sonra yeniden verilir. Eski bir iz kaydı aynı adı taşıyabilir.

Ölçüm 22 Kasım 2026 Pazar günü `perf-access.localhost` adlı ayrı deneme sitesinde yapıldı. Site ölçümden sonra silindi.

| Tür | Uç | Ortanca (ms) | p95 (ms) | Sınır (ms) | Sonuç |
| --- | --- | --- | --- | --- | --- |
| Okuma | Liste, `own` kapsamı | 5,2 | 6,4 | 500 | `pass` |
| Okuma | Liste, `team` kapsamı | 5,3 | 6,2 | 500 | `pass` |
| Okuma | Liste, `all` kapsamı | 3,3 | 5,0 | 500 | `pass` |
| Okuma | Tek kayıt | 3,4 | 3,9 | 500 | `pass` |
| Okuma | Sayım, `team` kapsamı | 4,4 | 6,0 | 500 | `pass` |
| Okuma | Rapor görünümü, `team` kapsamı | 4,3 | 5,5 | 500 | `pass` |
| Okuma | Bağlantı araması | 4,7 | 7,6 | 500 | `pass` |
| Okuma | Bağlantı doğrulama | 3,7 | 5,1 | 500 | `pass` |
| Okuma | `explain_permission` | 4,6 | 6,3 | 500 | `pass` |
| Okuma | `get_access_summary` | 2,9 | 3,5 | 500 | `pass` |
| Yazma | Kayıt oluşturma | 5,9 | 7,8 | 1.000 | `pass` |
| Yazma | Kayıt güncelleme | 7,2 | 9,4 | 1.000 | `pass` |
| Yazma | Kayıt silme | 24,7 | 28,1 | 1.000 | `pass` |
| Yazma | “Access Rule” değiştirme | 6,7 | 9,3 | 1.000 | `pass` |
| Yazma | `set_level_access` | 147,7 | 215,9 | 1.000 | `pass` |

### Kuralın liste sorgusuna eklediği süre

Komut aynı liste okumasını iki kez ölçer: kurallar açıkken ve kurallar kapalıyken. Fark kuralın eklediği süredir. Ölçüm istek yolunu değil yalnız `frappe.get_list` çağrısını sayar.

| Kapsam | Sayfa | Kurallı ortanca (ms) | Kuralsız ortanca (ms) | Eklenen (ms) | Kurallı p95 (ms) |
| --- | --- | --- | --- | --- | --- |
| `own` | 20 | 1,90 | 0,46 | 1,44 | 2,00 |
| `team` | 20 | 1,43 | 0,45 | 0,98 | 1,51 |
| `all` | 20 | 1,10 | 0,52 | 0,58 | 1,58 |
| `own` | 500 | 1,95 | 1,03 | 0,91 | 2,16 |
| `team` | 500 | 3,32 | 0,91 | 2,41 | 3,84 |
| `all` | 500 | 1,73 | 0,97 | 0,76 | 2,28 |

Kural bir liste okumasına birkaç milisaniye ekler. Beş ölçümde eklenen ortanca süre 4 milisaniyeyi geçmedi.

### Sınırı aşan uç ve düzeltmesi

İlk ölçümde `set_level_access` ucu sınırı aştı. p95 değeri 1.557 milisaniye idi. İki neden vardı.

1. Geliştirme sitemde arka plan işçisi yoktu ve kuyrukta 551 iş birikmişti. Bu ortamın sorunuydu. Kuyruk boşalınca p95 926 milisaniye oldu.
2. Uç izin satırını silerken Frappe o satıra bağlı kayıtları arıyordu. Bu arama isteğin 685 milisaniyesini alıyordu.

İzin satırına hiçbir kayıt bağlanmaz. Frappe'nin kendi izin yöneticisi de satırı bu aramayı atlayarak siler (`core/page/permission_manager/permission_manager.py:170`). Uç artık aynı yolu kullanır. Düzeltmeden sonraki beş ölçümde p95 değeri 226 ile 807 milisaniye arasında kaldı. Fark ortak geliştirme makinesinin yükünden gelir.

Bu ölçüm tek istekle ve küçük bir sitede yapıldı. Eşzamanlı yük ve gerçek kullanıcı ölçümü P1 işidir (G-149).

## 21. Modül arayüzü

Bu bölüm motorun öteki modüllere ve Frappe'ye açtığı bağları listeler (B-3). Orkestratör bu tabloyu proje kaydının ortak listesine taşır.

### Öteki modüllerin çağırdığı işlevler

Öteki modüller yalnız `platform_core.access.api` modülünü içe aktarır.

| İşlev | Ne yapar | Kim çağırır |
| --- | --- | --- |
| `report_guard(report_name, user=None)` | Rapor çalışamazsa izin hatası verir. | `ai/tools/read.py` içindeki `_report_guard`. |
| `link_search_guard(doctype, query=None)` | Özel arama işlevi kurallı türde izin hatası verir. | Üretim kodunda başka modülün çağrısı yok. |
| `search_link(doctype, txt, query=None, ...)` | Bağlantı aramasını kapıdan geçirerek yapar. | Üretim kodunda başka modülün çağrısı yok. |

İşlevler `access/api.py` dosyasında tanımlıdır. Modül sınırı kapısı içe aktarma yolunu denetler. `access/tests/test_report_rules.py` rapor kapısını sınar. `access/test_link_search.py` iki arama işlevini sınar.

### HTTP uçları

| Uç | Yöntem | Kim çağırabilir |
| --- | --- | --- |
| `platform_core.api.access.explain_permission` | GET | Masa kullanıcısı. Website User yalnız “Tenant Admin” rolüyle çağırır (G-62). |
| `platform_core.api.access.get_access_summary` | GET | Masa kullanıcısı ve Website User. Herkes yalnız kendi özetini görür. |
| `platform_core.api.access.set_field_level` | POST | “System Manager” |
| `platform_core.api.access.set_level_access` | POST | “System Manager” |
| `platform_core.api.access.list_role_permissions` | GET | “System Manager” ve “Tenant Admin” (G-62) |
| `platform_core.api.access.set_role_permission` | POST | “System Manager” ve “Tenant Admin” (G-62) |
| `platform_core.api.access.remove_role_permission` | POST | “System Manager” ve “Tenant Admin” (G-62) |

### Website User için kapalı uçlar

Karar: Website User için `validate_link_and_fetch` ucu kapalı kalır. Portal formları bağlantı alanını kendi uçlarıyla doğrular. Karar orkestratörün kararıdır ve 22 Kasım 2026 Pazar günü verildi.

| Uç | Website User | Neden |
| --- | --- | --- |
| `get_access_summary` | Açık | Kullanıcı yalnız kendi kapsamlarını görür. |
| `frappe.desk.search.search_link` | Açık | Liste sahibi kabuk işidir. Arama kuraldan geçer. |
| `explain_permission` | Yalnız “Tenant Admin” | Uç rolü kendisi denetler. Kural ayrıntısı yalnız “System Manager” rolüne gider. |
| `frappe.desk.search.search_widget` | Kapalı | Portal bu ucu kullanmaz. |
| `frappe.client.validate_link_and_fetch` | Kapalı | Portal formları kendi uçlarını kullanır. |
| `set_field_level`, `set_level_access` | Kapalı | Yalnız “System Manager” çağırır. |

Giriş matrisi testi bu tabloyu gerçek istekle sınar (`access/tests/test_entry_matrix.py`).

### Frappe kancaları

| Kanca | Motorun değeri | Etkisi |
| --- | --- | --- |
| `permission_query_conditions` | `platform_core.access.hooks.query_conditions`, bütün türler için | Liste sorgusuna kural koşulunu ekler. |
| `has_permission` | `platform_core.access.hooks.has_permission`, bütün türler için | Tek kayıtta kuralı uygular. |
| `override_whitelisted_methods` | `frappe.desk.search.search_link`, `frappe.desk.search.search_widget`, `frappe.client.validate_link_and_fetch` | Üç Frappe ucunun yerine motorun sarmalayıcısı çalışır. |
| `extend_doctype_class` | `access.reports.GuardedReport`, `GuardedPreparedReport`, `GuardedAutoEmailReport`, `GuardedFile` | Sırasıyla “Report”, “Prepared Report”, “Auto Email Report”, “File” türlerini genişletir. |
| `doc_events` | `platform_core.access.rules.clear_cache` | “Role” ve “DocType” olaylarında kural listesini unutur. Olaylar `on_trash` ve `after_rename` olur. |
| `after_install`, `after_migrate` | `platform_core.access.reports.switch_off_governed_auto_email_reports` | Kurallı veriye dokunan e-posta raporlarını kapatır. |
| `before_job` | `platform_core.access.reports.refuse_prepared_report_job` | Sıradaki hazır rapor işini reddeder. |
| `website_user_allowed_methods` | `platform_core.api.access.get_access_summary`, `platform_core.api.access.explain_permission` | Website User özet ucunu çağırabilir. Açıklama ucunu yalnız “Tenant Admin” rolüyle çağırır. |

Tam bağlar `platform_core/hooks.py` dosyasındadır. Kısa sınıf adlarının modülü `platform_core.access.reports` olur. Sınıf eklerinin yöntemleri `super()` çağrısını korur. Üç uç sarmalayıcısı `platform_core.access.link_search` modülündedir. Sarmalayıcı adları Frappe uçlarının son adıyla aynıdır.

### Platform kancaları

| Kanca | Motorun değeri | Kim okur |
| --- | --- | --- |
| `ai_tools` | `platform_core.access.ai_tools.declare` | Yapay zekâ katmanı. Dört aracı bildirir. |
| `ai_write_closed_doctypes` | “PLT Access Rule” | Yapay zekâ katmanı. Genel yazma araçlarını bu türe kapatır. |

### Motorun olaylarını dinleyen modül

Shell modülü “PLT Access Rule” kaydının `on_update` ve `on_trash` olaylarını dinler. İki olay da `platform_core.shell.cache.invalidate_permissions` işlevini çağırır. Böylece kural değişince kabuğun izin sürümü yenilenir. Bu satırların sahibi shell işidir.

### Kayıt türü

Motorun tek kayıt türü “PLT Access Rule” türüdür. Alanları 3. bölümdedir. Türü “System Manager” ve “Tenant Admin” rolleri okur ve yazar. “Tenant Admin” rolünün sınırları aşağıdaki bölümdedir.

### Paket

Motor `pypika` paketini doğrudan içe aktarır. Paket `pyproject.toml` dosyasında bildirilir (T-3). Frappe paketi kendi çatalından sabit bir commit ile kurar. Bu yüzden sürüm yazılmadı.

## 22. Kiracı yöneticisi rolü (G-62)

Kiracı yöneticisinin rolü “Tenant Admin” rolüdür. Rolün kodu `platform_core/access/tenant_admin.py` dosyasındadır. Bu karar AJA-802 göreviyle 25 Kasım 2026 Çarşamba günü verildi.

### Rol nasıl kurulur

1. `platform_core` kurulunca rol kendiliğinden oluşur.
2. Her göçte (migrate) rol ve izin satırları yeniden denetlenir. Eksik satır eklenir.
3. Rolün masa erişimi yoktur. Rol sahibi panelde Website User olarak kalır.

### Rol neleri yönetir

| Kayıt türü | İzin |
| --- | --- |
| “Role” | Okur, yazar, ekler, siler. |
| “Role Profile” | Okur, yazar, ekler, siler. |
| “User Permission” | Okur, yazar, ekler, siler. |
| “PLT Access Rule” | Okur, yazar, ekler, siler. |
| “User” | Yalnız okur. |

Rol, rol profilindeki rol listesini de okur ve yazar. Bu liste 1. düzeydedir.

Frappe “Custom DocPerm” türüne ek izin satırı verdirmez. Bu yüzden rol izin satırlarını üç uçla yönetir:

| Uç | Yöntem | İş |
| --- | --- | --- |
| `platform_core.api.access.list_role_permissions` | GET | Bir türün izin satırlarını okur. |
| `platform_core.api.access.set_role_permission` | POST | Bir rolün izin satırını ekler ya da değiştirir. |
| `platform_core.api.access.remove_role_permission` | POST | Bir rolün izin satırını siler. |

Bu uçları yalnız “System Manager” ve “Tenant Admin” rolleri çağırır. Öteki herkes 403 alır.

Bir türün izin satırları saklanırken önce standart satırları kopyalanır. Böylece öteki roller iznini kaybetmez.

“Tenant Admin” rolü `explain_permission` ucunu da çağırır. Rol sahibi yalnız kendi iznini sorar. Kural ayrıntısını yalnız “System Manager” görür.

### Rol neleri yapamaz

Rol sahibi “System Manager” ve “Administrator” rollerini kimseye veremez. Rol sahibi bu iki rolü kimseden de alamaz. Rol sahibi bu iki rolün iznini de değiştiremez. Denemeler 403 yanıtı alır.

1. Bu iki rolün kaydını değiştiremez ve silemez.
2. Bu iki rolü bir rol profiline koyamaz.
3. Bu iki rolün izin satırını ekleyemez, değiştiremez ve silemez.
4. Bu iki role erişim kuralı yazamaz.
5. Bu iki rolden birini taşıyan kullanıcıya kullanıcı izni yazamaz.
6. Bir role masa erişimi veremez. Masa erişimi kullanıcıyı System User yapar. O zaman panelin uç listesi devreden çıkar.
7. Yalnız iş türlerine izin satırı yazabilir. Örneğin ERPNext ve HRMS türleri iş türüdür. System Manager'ın sitede açtığı özel türler de iş türüdür.
8. Frappe ve `platform_core` türlerine izin satırı yazamaz. Bu türlerde betik, giriş, belirteç ve ayar kayıtları vardır. Örneğin “Client Script” ve “OAuth Bearer Token” bu türlerdendir. Bu kayıtlar rol sahibini System Manager gücüne taşıyabilirdi.
9. Tek kayıtlı ayar türlerine ve parola alanı olan türlere de izin satırı yazamaz. Alt tablodaki parola alanı da sayılır.
10. Standart rollere izin satırı yazamaz. Standart roller “Administrator”, “System Manager”, “Script Manager”, “All” ve “Guest” rolleridir.
11. Kullanıcıya ve rol profiline yalnız sade rol verebilir. Masa rolü, standart rol ve “Tenant Admin” rolü sade rol değildir.
12. Yalnız sade rolü değiştirebilir ve silebilir. Kendi rolünü ve masa rollerini değiştiremez. Örneğin bir masa rolünü kapatamaz.
13. Kullanıcıdan standart rolü ve “Tenant Admin” rolünü alamaz.
14. Kapalı türlerin izin satırlarını listeleyemez.

Bu denetimler “System Manager” rolü olmayan herkes için çalışır. Kurulum ve göç bu denetimlere girmez.

### Rol profili değişince

Rol sahibi bir profili değiştirince profilin kullanıcıları da güncellenir. Frappe bu kayıtları rol sahibinin adıyla saklar. Rol sahibinin kullanıcı yazma izni yoktur. Bu yüzden `GuardedRoleProfile` sınıfı kullanıcıları izin denetimi olmadan saklar. Kullanıcı denetimi yine çalışır. Sade olmayan bir rolü taşıyan kullanıcı atlanır. Örneğin System Manager kullanıcısı atlanır. Yoksa profil eşitlemesi bu rolü silerdi. Atlanan kullanıcı sayısı günlüğe yazılır. Bu kullanıcıları System Manager kaydeder.

### Göç ve saklı izin satırları

Her göç rolün izin satırlarını yeniden tamamlar. System Manager bir hakkı kaldırırsa sonraki göç o hakkı geri verir.

Rol kurulurken beş türün standart izin satırları saklı satıra kopyalanır. Bu türler “Role”, “Role Profile”, “User”, “User Permission” ve “PLT Access Rule” türleridir. Frappe bu türlerin standart satırlarını sonraki sürümde değiştirirse saklı satırlar değişmez. Bu durumda satırları System Manager eşitler.

### Kiracı sınırı

Her kiracı ayrı bir Frappe sitesidir. Rol, oturum ve kayıtlar yalnız o sitede yaşar. Bu yüzden rol sahibi yalnız kendi kiracısında çalışır.

### Bilinen sınırlar

Website User kayıt yöntemlerini `run_method` yoluyla çağırabilir. Kabuğun uç listesi bu yolu denetlemez. Bu durum G-62 işinden önce de vardı. Rol sahibi yalnız iş türlerine izin verebildiği için açık küçülür. Bu yolun kapatılması ayrı bir iştir.

Bir erişim kuralı türün bütününü yönetir (3. bölüm). Kuralı olmayan roller o türde kayıt göremez. Rol sahibi sıradan bir role kural yazarsa “System Manager” rolü de etkilenebilir. Motor kaydı saklarken kuralsız rolleri uyarı olarak gösterir. Bu sınır motorun tasarımından gelir.
