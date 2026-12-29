# Kişisel veri ihlali runbook'u

Bu belge kişisel veri ihlalinde ne yapılacağını anlatır. Gereksinim G-116'dır.

## Amaç

Kişisel veri izinsiz kişilerin eline geçebilir. Bu durumda olay hemen kayda alınır. Kanıt korunur ve erişim kısıtlanır. Sonra etkilenen şirketler bulunur.

KVKK ihlal bildirimi için 72 saatlik süre koyar. Süre, ihlalin öğrenildiği andan başlar. Bu belgedeki bütün süreler bu andan sayılır.

Bu belge hukuki yorum yapmaz. Bildirim gerekip gerekmediğine hukuk sorumlusu karar verir. Kurula gidecek bildirim metnini de hukuk sorumlusu yazar.

## Görev sahibi

DevOps sorumlusu bu runbook'un sahibidir. Olayı DevOps sorumlusu yönetir.

Her adımda işi yapan rol yazılıdır. Bu belgede üç rol vardır:

- DevOps sorumlusu sunucu, log ve erişim işlerini yapar.
- Güvenlik sorumlusu kanıtı inceler ve etkilenen şirketleri bulur.
- Hukuk sorumlusu bildirim kararını verir ve bildirimi yapar.

Kişi adı bu belgeye yazılmaz. Rolü kimin taşıdığı depo dışındaki iletişim listesindedir.

## Ön koşullar

1. DevOps sorumlusu sunucuya bağlanabilir.
2. Güvenlik sorumlusu ve hukuk sorumlusu iletişim listesinde yazılıdır. Liste depo dışında durur.
3. Her şirketin ayrı Frappe sitesi ve ayrı veritabanı vardır. Bu yapı `docs/security-requirements.md` belgesinde yazılıdır.
4. Olay kaydı için depo dışında güvenli bir klasör vardır. Örnek: `/srv/atonota/<ortam>/incidents/<olay-no>/`.

Olay kaydı Git'e girmez. Olay kaydına kişisel verinin kendisi yazılmaz. Kayda yalnız site adı, kayıt türü ve kayıt sayısı yazılır.

## Adımlar

Bütün süreler ihlalin öğrenildiği andan sayılır. Bir adım süresinde bitmezse DevOps sorumlusu bunu olay kaydına yazar. Sonraki adıma yine geçilir.

### Olayı kaydetme

1. DevOps sorumlusu olay kaydını açar. Kayda ihlalin öğrenildiği zamanı ve haberi vereni yazar. Son süre, ihlal öğrenildikten sonraki 1. saattir.

### Kanıtı koruma

2. DevOps sorumlusu ilgili container'ları yeniden başlatmaz ve silmez. Önce Caddy, Frappe ve Keycloak loglarını olay klasörüne kopyalar. Son süre, ihlal öğrenildikten sonraki 2. saattir.
3. DevOps sorumlusu kopyalanan her dosyanın SHA-256 özetini `sha256sum` ile alır. Özetleri olay kaydına yazar. Son süre, ihlal öğrenildikten sonraki 2. saattir.
4. DevOps sorumlusu `deploy/remote/backup` betiğiyle ortamın yedeğini alır. Yedeği `deploy/runbooks/backup.md` belgesine göre saklar. Son süre, ihlal öğrenildikten sonraki 3. saattir.

### Erişimi kısıtlama

5. DevOps sorumlusu sızıntının geldiği hesabı Keycloak'ta kapatır. O hesabın açık oturumlarını da kapatır. Son süre, ihlal öğrenildikten sonraki 3. saattir.
6. DevOps sorumlusu sızan anahtarı, parolayı veya belirteci yeniler. Eski değeri geçersiz kılar. Son süre, ihlal öğrenildikten sonraki 4. saattir.
7. Sızıntı bir sitede sürüyorsa DevOps sorumlusu o siteyi bakım kipine alır. Komut: `bench --site <site> set-maintenance-mode on`. Son süre, ihlal öğrenildikten sonraki 4. saattir.

### Hukuk sorumlusuna haber verme

8. DevOps sorumlusu hukuk sorumlusuna olayı bildirir. Bildirime olay numarasını, öğrenme zamanını ve bilinen kapsamı yazar. Son süre, ihlal öğrenildikten sonraki 4. saattir.

### Etkilenen şirketleri bulma

9. Güvenlik sorumlusu korunan logları inceler. Sızıntının eriştiği site adlarını çıkarır. Her site bir şirkettir. Son süre, ihlal öğrenildikten sonraki 24. saattir.
10. Güvenlik sorumlusu her site için etkilenen kayıt türünü ve kayıt sayısını yazar. Örneğin "çalışan kaydı, 120 kayıt" yazar. Kişisel verinin kendisini yazmaz. Son süre, ihlal öğrenildikten sonraki 24. saattir.
11. Güvenlik sorumlusu etkilenen şirket listesini hukuk sorumlusuna gönderir. Son süre, ihlal öğrenildikten sonraki 24. saattir.

### Bildirim kararını kaydetme

12. Hukuk sorumlusu bildirim kararını verir. Karar Kurul bildirimini ve şirketlere bildirimi kapsar. Son süre, ihlal öğrenildikten sonraki 48. saattir.
13. Hukuk sorumlusu kararı olay kaydına yazar. Kayıtta karar, karar zamanı ve karar veren rol bulunur. Son süre, ihlal öğrenildikten sonraki 48. saattir.
14. Hukuk sorumlusu bildirim gerekiyorsa bildirimi yapar. Bildirimin zamanını olay kaydına yazar. Son süre, ihlal öğrenildikten sonraki 72. saattir.

### Tekrarı önleme

15. Güvenlik sorumlusu ihlalin kök nedenini olay kaydına yazar. Son süre, ihlal öğrenildikten sonraki 14. gündür.
16. Güvenlik sorumlusu kök neden için bir regresyon testi veya denetim ister. Bu kural `docs/security-requirements.md` belgesindeki "Bulunan her açık bir teste dönüşür." satırından gelir. Son süre, ihlal öğrenildikten sonraki 14. gündür.
17. DevOps sorumlusu gereken uyarıyı `deploy/runbooks/alerts.md` belgesine ekletir. Sonra olayı kapatır. Son süre, ihlal öğrenildikten sonraki 30. gündür.

## Doğrulama

1. Olay kaydında her adımın bitiş zamanı yazılıdır.
2. Kopyalanan her log dosyasının SHA-256 özeti kayıttaki özetle aynıdır. Örnek: `sha256sum -c SHA256SUMS`.
3. Kapatılan hesapla giriş yapılamaz. Yenilenen eski anahtar çalışmaz.
4. Etkilenen şirket listesi hukuk sorumlusuna ulaştı. Listede kişisel veri yoktur.
5. Bildirim kararı olay kaydındadır. Karar zamanı ihlal öğrenildikten sonraki 72. saatten öncedir.
6. Kök neden için bir test veya denetim vardır.

## Masa başı denemesi

Bu deneme uydurma veriyle yapılır. Gerçek bir şirket, kişi veya site kullanılmaz. Deneme elle başlar. Depoda zamanlanmış deneme kurulmaz.

Örnek olay şudur: Bir destek hesabının parolası sızdı. Hesap "a.ornek.test" ve "b.ornek.test" sitelerinde çalışan kayıtlarını okudu. İhlal 14 Aralık 2026 Pazartesi günü saat 09.00'da öğrenildi.

Tabloda her adımın sahibi, son süresi ve denemedeki bitişi vardır. Bitiş, ihlal öğrenildikten sonra geçen süredir.

| Adım | İşi yapan | Son süre | Denemedeki bitiş |
| --- | --- | --- | --- |
| 1 | DevOps sorumlusu | 1. saat | 1. saat |
| 2 | DevOps sorumlusu | 2. saat | 2. saat |
| 3 | DevOps sorumlusu | 2. saat | 2. saat |
| 4 | DevOps sorumlusu | 3. saat | 3. saat |
| 5 | DevOps sorumlusu | 3. saat | 2. saat |
| 6 | DevOps sorumlusu | 4. saat | 3. saat |
| 7 | DevOps sorumlusu | 4. saat | 3. saat |
| 8 | DevOps sorumlusu | 4. saat | 4. saat |
| 9 | Güvenlik sorumlusu | 24. saat | 20. saat |
| 10 | Güvenlik sorumlusu | 24. saat | 22. saat |
| 11 | Güvenlik sorumlusu | 24. saat | 23. saat |
| 12 | Hukuk sorumlusu | 48. saat | 40. saat |
| 13 | Hukuk sorumlusu | 48. saat | 40. saat |
| 14 | Hukuk sorumlusu | 72. saat | 60. saat |
| 15 | Güvenlik sorumlusu | 14. gün | 10. gün |
| 16 | Güvenlik sorumlusu | 14. gün | 12. gün |
| 17 | DevOps sorumlusu | 30. gün | 20. gün |

Denemenin sonucu şudur: Her adımın sahibi ve son süresi bellidir. Bütün adımlar süresinde bitti. Bildirim kararı 40. saatte kayda girdi. Bu zaman 72 saatlik sürenin içindedir.

Deneme ekiple yapılınca DevOps sorumlusu sonucu olay klasörüne yazar. Bulunan eksikler bu belgeye işlenir.
