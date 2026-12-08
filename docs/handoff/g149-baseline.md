# G-149 temel ölçüm raporu

Bu rapor G-149'un ilk ölçümlerini toplar. G-149 şunu ister: Optimizasyon ölçülen darboğaza göre seçilir.
Her performans değişikliği önce ve sonra ölçülür. Bu rapor "önce" ölçümünün başlangıcıdır.

Bu sayılar bir deneyin sonucudur. Sayılar ölçülmüş kapasite değildir. Sayılar ürün sözü de değildir.
Kabul edilmiş tek ön yüz bütçesi G-66'dır.

## Ölçüm ortamı

- Tarih: 28 Kasım 2026 Cumartesi.
- Ortam: geliştirme Mac'indeki `fs-dev-ortam` yığını.
- Sitede ERPNext ve Platform Core kuruluydu.
- Araç: `dev/load/load_trial.py` betiği.
- Her yola 30 istek gitti. Aynı anda 4 istek koştu.

## Sonuç

| Yol | İstek | Hata | İstemci p95 | Sunucu p95 |
| --- | --- | --- | --- | --- |
| `/api/method/ping` | 30 | 0 | 10,7 ms | 3,9 ms |
| `/login` | 30 | 0 | 379,9 ms | 381,4 ms |

İstemci p95 değerini betik ölçer. Sunucu p95 değeri `Server-Timing` başlığından gelir.

Bu deneme AJA-5942 kararından önce yapıldı. O gün misafir yanıtı da başlığı taşıyordu.
Bugün misafir yanıtı başlığı almaz. Yeni denemede sunucu süresi için giriş yapmış bir kullanıcı gerekir.

## Ölçülmeyenler

Aşağıdaki ölçümler henüz yapılmadı. Durumları `not_run` olarak yazılır.

| Ölçüm | Durum | Neden |
| --- | --- | --- |
| Deneme sitesinde yük deneyi | `not_run` | Deneme sitesi ve onay gerekir. |
| Gerçek kullanıcı ölçümü (RUM) | `not_run` | Panel henüz ölçüm göndermiyor. |
| Grafana p75 ve p95 panelleri | `not_run` | Günlük toplayıcı henüz bağlı değil. |
| Yavaş sorgu günlüğü | `not_run` | Ayar henüz gerçek sunucuya yazılmadı. |
| Kuyruk bekleme süresi | `not_run` | `monitor.json.log` henüz Grafana'ya bağlı değil. |

## Rapor nasıl güncellenir

1. DevOps sorumlusu yeni ölçümü koşar.
2. DevOps sorumlusu sonucu yeni bir tabloya yazar. Eski tabloyu silmez.
3. Tablonun üstüne tarihi, ortamı ve aracı yazar.
4. Performans değişikliği varsa önce ve sonra tablosunu yan yana koyar.

Adımların ayrıntısı `docs/handoff/g149-measurement.md` dosyasındadır.
