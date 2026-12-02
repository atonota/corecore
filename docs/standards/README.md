# Kod standartları ve kararlar

Bu klasör platformun kod standartlarını toplar. Klasörde 20 Kasım 2026 Cuma ve 21 Kasım 2026 Cumartesi günlerinin kararları da var.

Kod yazan yapay zekâ araçları bu kurallara uyar. Bu araçlara ajan denir. Kurallar insan geliştiriciler için de geçerlidir.

## Kural dosyaları

1. [frappe-python-standartlari.md](frappe-python-standartlari.md) Frappe'deki Python kodu içindir.
2. [frappe-python-disi-standartlari.md](frappe-python-disi-standartlari.md) Frappe'deki öteki dosyalar içindir. Örneğin JSON ve YAML dosyaları bu kapsamdadır.
3. [headless-frontend-standartlari.md](headless-frontend-standartlari.md) Frappe'nin dışında çalışan ekran uygulaması içindir.
4. [mobile.md](mobile.md) telefon uygulaması içindir. Uygulama PWA ya da Capacitor paketidir.
5. [radius.md](radius.md) köşe yuvarlaklığı içindir. Dosya müşterinin yönergesidir. Dosyanın başında bir odak istisnası notu var.
6. [frappe-guvenlik-onlemleri.md](frappe-guvenlik-onlemleri.md) müşterinin güvenlik önerilerini içerir. Belge her gece güvenlik testi önerir. Bu depoda zamanlanmış iş kurulmaz. Taramayı bir kişi elle başlatır. Kural kök klasördeki `AGENTS.md` dosyasının "Zamanlanmış iş yasağı" bölümündedir.

## Karar dosyaları

1. [KARARLAR.md](KARARLAR.md) proje sahibinin kararlarını toplar.
2. [SURECLER-VE-SONUCLAR.md](SURECLER-VE-SONUCLAR.md) dosyaların nasıl yazıldığını ve denetlendiğini anlatır.
3. [ACIK-ISLER.md](ACIK-ISLER.md) bekleyen kararları ve bitmemiş işleri toplar.

## Araştırma belgeleri

Bu belgeler kural değildir. Belgeler karar için öneri sunar.

1. [gilt-kapsami.md](gilt-kapsami.md) GILT kapsamını, MVP altyapısını ve üst yapıyı anlatır.

## Bilmeniz gerekenler

- Bu klasör sitenin bir parçası değildir. Site sayfaları bu dosyalardan üretilmez.
- Yeni kararlar sitenin karar sayfalarına henüz işlenmedi. Liste `ACIK-ISLER.md` dosyasındadır.
- Kural dosyaları aynı klasörde durmalıdır. Dosyalar birbirine bağlantı verir.
- Asıl kopya ajanların ortak kural klasöründedir. Buradaki kopya 21 Kasım 2026 Cumartesi günkü sürümdür.
- SaaS henüz kurulmadı. Kurallar gereksinimdir. Kurallar uygulanmış güvenlik gibi okunmamalıdır.
- Hukuki notlar hukuki görüş değildir. Son metni bir avukat onaylamalıdır.
