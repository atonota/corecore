# Karar notu 0033. Sunucuda görsel karaktere göre metin ölçümü ve kısaltma (T-2)

Karar tarihi 26 Aralık 2026 Cumartesi günüdür. Bu not bir T-2 karar notudur. T-2, yeni paket eklemeden önce yapılan değerlendirmedir. Kaynak iş CC-P257 kalemidir.

Proje sahibi kararları ajana bıraktı (D-10). Ajan en güvenli ve en yalın seçeneği seçti. Proje sahibi bu kararı değiştirebilir.

## 1. İhtiyaç ve boşluk analizi (A-1, T-1)

Görsel karakter (grapheme cluster), ekranda tek harf ya da tek simge görünen metin birimidir. Unicode UAX #29 kuralı görsel karakter sınırlarını tanımlar.

Arayüz metin uzunluğunu `Intl.Segmenter` ile görsel karaktere göre sayar. Sunucu ise Python'un `len()` işlevini kullanıyordu. `len()` işlevi kod noktası (code point, tekil Unicode sayı değeri) sayar. Bu fark üç soruna yol açıyordu:

1. `👩‍👩‍👧` emojisi arayüzde 1 karakter, sunucuda 5 kod noktası sayılıyordu.
2. Ayrık vurgu taşıyan `é` harfi arayüzde 1 karakter, sunucuda 2 kod noktası sayılıyordu.
3. Kod noktasına göre kesilen metinde birleşik emoji ortadan bölünüyordu.

Sunucuda UAX #29 kuralına uyan `grapheme_length` ve `grapheme_truncate` işlevleri gerekir.

## 2. Kurulu ortam doğrulaması

Sabitlenmiş Frappe 16 imajı (`frappe/erpnext:v16.55.0@sha256:15a1270f7d8d674de5facd16c3390665a12bd632f5abb846bdd67b61d7461d84`) içinde Python paketleri denetlendi:

- İmajda Python 3.14.10 ve standart `unicodedata` (Unicode 16.0.0) modülü kuruludur.
- İmajda `regex` paketi kurulu değildir (`python -m pip show regex` paket bulmadı).
- Kurulu `wcwidth 0.9.4` yalnız uçbirim genişliğini ölçer. Bu paket UAX #29 sınırlarını bulmaz.
- Kurulu `babel 2.18.0` yerel biçimleme yapar. Bu paket görsel karakter ayırmaz.

## 3. Seçeneklerin değerlendirilmesi (T-2)

| Seçenek | Lisans | Uyum ve güvenlik | Değerlendirme |
| --- | --- | --- | --- |
| `regex` paketi (`PyPI regex 2026.11.19`) | Apache-2.0 | CPython 3.14 uyumlu C eklentisidir. MIT çekirdekle uyumludur (D-10, O-12). Bilinen açık kaydı yoktur. | `\X` deseni ile UAX #29 görsel karakterlerini bulur. Temel Frappe 16 imajında kurulu değildir. Kiracı imajı paketleri `--no-deps` ile çevrim dışı kurar. Paketi eklemek imaj derlemesine C paketi kurulumu ve korunan kilit güncellemesi getirir. |
| Saf Python UAX #29 uygulaması (`platform_core.sdk.grapheme`) | MIT (ürün kodu) | Yalnız Python 3.14 standart kitaplığını kullanır. Ek paket ve C derlemesi istemez. | UAX #29 sınır kurallarını (GB1-GB999) salt okunur aralık tablolarıyla uygular. Birleşik emojileri, bayrakları, ayrık vurguları ve Hint hece bağlarını destekler. ASCII metinde hızlı yol kullanır. Kiracı imajında ve yerel testte ek kurulum istemez. |

## 4. Karar ve gerekçe

T-1 ve D-10 kurallarına göre saf Python UAX #29 uygulaması seçildi.

1. Temel imaja yeni C eklentisi eklenmez. Çevrim dışı `--no-deps` kurulumu korunur.
2. `GraphemeSegmenter`, `grapheme_length` ve `grapheme_truncate` `platform_core.sdk` içinde açılır.
3. Kayıt kaydetme yolu (`record_edit` ve `error_response`) alan sınırını görsel karakterle ölçer. Veritabanı sütun uzunlukları değişmez.
4. Bildirim teslimi (`notification_email`) konuyu ve önizleme metnini `grapheme_truncate` ile kısaltır.

İleride düzenli ifade içinde `\X` araması gerekirse aday paket Apache-2.0 lisanslı `regex` paketidir.

## 5. Bakım ve geri dönüş

- **Bakım.** Python ve Unicode sürümü yükseldiğinde `platform_core/sdk/grapheme.py` tabloları `Intl.Segmenter` çıktısıyla doğrulanır.
- **Geri dönüş.** `regex` paketine geçmek ya da geri dönmek yalnız `platform_core/sdk/grapheme.py` iç kodunu etkiler. `grapheme_length` ve `grapheme_truncate` çağrı imzaları değişmez.
