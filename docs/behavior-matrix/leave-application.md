# G-123 davranış uyum matrisi: Leave Application

Bu belge 2 Aralık 2026 Çarşamba günü yazıldı. Kaynak iş AJA-6428 kaydıdır.

Matris bir tablodur. Tablo her alanın panelde nasıl davrandığını gösterir. Panel, kiracının kullandığı ön yüzdür. Frappe Desk ise Frappe'nin kendi yönetim ekranıdır.

## Kaynak ve test

- Alanlar hrms `v16.54.1` sürümünden alındı. Dosya `hrms/hr/doctype/leave_application/leave_application.json` dosyasıdır.
- Matrisin makine okur hâli `contracts/condition-golden.json` dosyasındadır. Dosyadaki `leave_application` bölümü matristir.
- Backend testi `dev/tests/test_condition_golden.py` dosyasıdır. Test, iki rol için alan izdüşümünü denetler. İzdüşüm, sunucunun panele gönderdiği alan özetidir.
- Panel testi frontend deposundaki `src/views/record/__tests__/condition-golden.node.test.ts` dosyasıdır. Test aynı dosyanın kopyasını okur. Test her senaryoda alan durumunu denetler.
- İki kopya aynı `sha256` değerini taşır. Bir taraf dosyayı değiştirirse o tarafın testi düşer. Dosyayı her zaman iki depoda birlikte güncelleyin.

## Roller

- hrms, `employee` rolüne 1. izin düzeyinde yalnız okuma verir. Bu yüzden `status` alanı bu rol için salt okunurdur.
- hrms, `leave_approver` rolüne 1. izin düzeyinde yazma verir. Bu rol `status` alanını değiştirir.

## Alan matrisi

Sütunların anlamı şöyledir:

- "Zorunlu": Alan boş kalırsa kayıt kaydedilmez.
- "Çalışan için salt okunur": `employee` rolü alanı değiştiremez.
- "Koşul": Alanın görünmesini belirleyen kural.
- "Panel davranışı": Kuralın panelde nasıl uygulandığı.

| Alan | Tür | Zorunlu | Çalışan için salt okunur | Koşul | Panel davranışı |
| --- | --- | --- | --- | --- | --- |
| `naming_series` | Select | Evet | Hayır | Yok | Kayıt kaydedildikten sonra salt okunur olur (`set_only_once`). |
| `employee` | Link | Evet | Hayır | Yok | Desk ile aynı. |
| `employee_name` | Data | Hayır | Evet | Yok | Desk ile aynı. |
| `leave_type` | Link | Evet | Hayır | Yok | Desk ile aynı. |
| `department` | Link | Hayır | Evet | Yok | Desk ile aynı. |
| `leave_balance` | Float | Hayır | Evet | Yok | Desk ile aynı. |
| `from_date` | Date | Evet | Hayır | Yok | Desk ile aynı. |
| `to_date` | Date | Evet | Hayır | Yok | Desk ile aynı. |
| `half_day` | Check | Hayır | Hayır | Yok | Desk ile aynı. |
| `half_day_date` | Date | Hayır | Hayır | Bileşik `eval:` kuralı | Kural desteklenmez. Alan her zaman görünür. Doğrulamayı sunucu yapar. |
| `total_leave_days` | Float | Hayır | Evet | Yok | Desk ile aynı. |
| `description` | Small Text | Hayır | Hayır | Yok | Desk ile aynı. |
| `leave_approver` | Link | Hayır | Hayır | Yok | Desk ile aynı. |
| `leave_approver_name` | Data | Hayır | Evet | Yok | Desk ile aynı. |
| `status` | Select | Evet | Evet | Yok | Yalnız `leave_approver` değiştirir. |
| `posting_date` | Date | Evet | Hayır | Yok | Desk ile aynı. |
| `company` | Link | Evet | Evet | Yok | Desk ile aynı. |
| `follow_via_email` | Check | Hayır | Hayır | Yok | Desk ile aynı. |
| `salary_slip` | Link | Hayır | Hayır | Yok | Desk ile aynı. |
| `letter_head` | Link | Hayır | Hayır | Yok | Desk ile aynı. |
| `color` | Color | Hayır | Hayır | Yok | Desk ile aynı. |
| `amended_from` | Link | Hayır | Evet | Yok | Desk ile aynı. |
| `sb_other_details` | Section Break | Hayır | Hayır | Yok | Bölüm katlanabilir. |

Gönderilmiş kayıtta bütün alanlar salt okunurdur. Bu durumu matristeki son senaryo denetler.

## Bilinen farklar

Bu farklar bilerek kabul edildi. Her farkı sunucu doğrulaması karşılar.

1. `half_day_date` kuralı bileşiktir. Kural `&&` ve `!=` kullanır. Güvenli alt küme bu işaretleri desteklemez. Panel alanı her zaman gösterir. Desk alanı koşula göre gösterir. Yarım gün seçiliyse ve iki tarih dolu ve farklıysa Desk alanı gösterir. Öteki durumlarda Desk alanı gizler. Fark yalnız bu öteki durumlarda görünür.
2. hrms formu `leave_application.js` dosyasında başka kurallar da çalıştırır. Örneğin yarım gün tarihini zorunlu yapar. Bu kurallar alan meta verisinde yoktur. Panel bu kuralları uygulamaz.
3. Desk, `eval:` kuralını JavaScript olarak çalıştırır. JavaScript boş tabloyu doğru sayar. Panel boş tabloyu yanlış sayar. Leave Application'da tabloya bağlı kural yoktur.
4. JavaScript farklı türleri karşılaştırırken türü çevirir. Örneğin `null >= 0` doğrudur. Panel farklı türleri karşılaştırmaz ve yanlış döner. Altın listede yalnız aynı türden değerler vardır.

## Kapsam dışı

Sales Invoice ve CRM Lead matrisi bu işte yoktur. Bu iki ekran PM kararını bekler.
