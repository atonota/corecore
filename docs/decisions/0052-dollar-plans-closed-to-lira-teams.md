# Karar notu 0052: TL fiyatı olmayan plan TL ile ödeyen takıma kapalıdır

Karar tarihi 29 Aralık 2026 Salı günüdür.

## Sorun

Press v0.154.1, Hindistan rupisi dışındaki her para biriminde dolar fiyatını okur. TL fiyat yalnız `Site Plan` kaydındadır.

Bu yüzden Press dolar sayısını TL olarak yazar. Örneğin aylık 60 dolarlık sunucu, TL ile ödeyen takıma 60 TL olur.

Hatalı okuma şu yerlerdedir:

- `site_plan/plan.py`, 21. satır
- `static_ip_plan/static_ip_plan.py`, 25. satır
- `subscription/subscription.py`, 183, 188 ve 199. satırlar
- `auto_scale_record/auto_scale_record.py`, 806. satır

## Hangi planlar satışta?

Bu tablo yalnız koddan çıkarıldı. Canlı sitedeki kayıtlara bakılmadı.

| Plan türü | Press hazır kayıt yükler mi? | Aboneliği kim başlatır? |
| --- | --- | --- |
| Server Plan | Hayır. Yönetici ekler. | Kişi sunucu açar ya da planı değiştirir. |
| Marketplace App Plan | Hayır. Yönetici ekler. | Kişi ücretli uygulama seçer. |
| Server Storage Plan | Evet, açık gelir. GB başına 0,20 dolar. | Disk plandan büyük olunca Press açar. |
| Server Snapshot Plan | Evet, açık gelir. GB başına 0,08 dolar. | Sunucu kopyası bitince Press açar. |
| S3 Storage Plan | Evet, açık gelir. GB başına 0,025 dolar. | Veritabanı denetim kaydı açılınca Press açar. |
| Static IP Plan | Hayır. Yönetici ekler. | Sabit IP bağlanınca Press açar. |
| Cluster Plan | Hayır. | Press kodunda abonelik açan yer yoktur. |

Üç depolama planı her güncellemede yeniden yüklenebilir. Bu yüzden kaydı elle kapatmak kalıcı çözüm değildir.

## Seçenekler

| Seçenek | Sonuç |
| --- | --- |
| Bu planlara TL fiyat alanı eklemek | Seçilmedi. Proje sahibinin onayladığı bir TL fiyat yoktur. |
| Dolar fiyatını günlük kurla TL'ye çevirmek | Seçilmedi. Müşterinin fiyatı her gün değişir. Bu bir fiyat kararıdır. |
| Planı TL ile ödeyen takıma kapatmak | Seçildi. Yanlış tutar yazılmaz ve fiyat uydurulmaz. |

## Karar

### Kişinin seçtiği planlar

- TL ile ödeyen takım ücretli Server Plan ve Marketplace App Plan alamaz.
- Denetim, bulut sağlayıcısında makine açılmadan önce de çalışır. Tek istisna “Bilinen sınırlar” bölümündedir.
- Eski abonelik kaydedilebilir ve kapatılabilir.

### Press'in kendisinin açtığı abonelikler

- Depolama, sunucu kopyası, denetim kaydı ve sabit IP abonelikleri açılmaya devam eder.
- Bu adımda hata verilirse büyüyen disk ya da biten kopya yarım kalır.
- Sistem bu kullanımı sıfır tutarla kaydeder. Her gün için bir hata kaydı bırakır.
- Kayıt hiç yazılmazsa Press aynı işi 15 dakikada bir yeniden dener. Bu denemeler öteki faturaların sırasını doldurabilir.
- Otomatik ölçekleme kaydı da sıfır tutarla yazılır. Böylece ikinci sunucunun kapanışı tamamlanır.

### Kural kime uygulanmaz?

- `free_account` işaretli takımlara uygulanmaz. Press bu takımlara fatura kesmez.
- Dolar fiyatı sıfır olan planlara uygulanmaz. Bölge kurulumundaki temel sunucu planı buna dahildir.
- Dolar ya da rupi ile ödeyen takımlara uygulanmaz.

Faturayı başka takım ödüyorsa ödeyen takımın para birimi geçerlidir. Press de tutarı bu para birimiyle hesaplar.

## Sonuçlar

- Eski bir TL takımının sunucusu varsa o sunucunun kullanımı artık sıfır tutarla yazılır. Yönetici hata kayıtlarına bakmalıdır.
- Geçmiş faturalar ve yazılmış kullanım kayıtları değişmez.
- Yönetici TL tutarlı günlük kullanım kaydını elle yazabilir.
- Press ekranı bu planları listede göstermeye devam eder. Kişi planı seçince uyarı görür.

## Bilinen sınırlar

- Veritabanı planı ücretsiz, uygulama planı ücretli olabilir. O durumda Press önce veritabanı makinesini açar, sonra isteği reddeder. Yönetici bu iki planı birlikte satışa açmamalıdır.
- Ücretsiz sunucusu olan TL takımı ücretli ikinci sunucu isteyebilir. Press isteği reddeder. Ancak ana sunucudaki dosya paylaşımı kurulumu başlamış olabilir. Yeni makine açılmaz.

## TL fiyat gelirse

1. Proje sahibi her plan için TL fiyatı onaylar.
2. Geliştirici planlara TL fiyat alanı ekler.
3. `press_tr/lira_price.py` TL fiyatı olan planı açar ve tutarı TL fiyattan hesaplar.

## Geri dönüş

`hooks.py` dosyasında `press_tr.lira_price` geçen satırları kaldırın. Veritabanı değişikliği yoktur.
