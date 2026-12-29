# Karar notu 0050: Türkiye'deki müşterinin faturasında KDV, döviz ve kredi

Karar tarihi 29 Aralık 2026 Salı günüdür. Proje sahibi dört vergi sorusunu mali müşavire gönderdi. Bu not gelen yazılı yanıta dayanır.

Yanıt bir ön değerlendirmedir. Şirketin mali müşaviri kesin onayı vermelidir. Canlıya alma kararı proje sahibinindir.

## Sorun

Kod iki durumda KDV hesaplamıyordu.

- Türkiye'deki müşterinin faturası dövizli olunca KDV sıfır çıkıyordu.
- Müşteri faturayı krediyle ödeyince KDV sıfır çıkıyordu.

Kredi faturanın bir kısmını ödeyince de KDV eksik çıkıyordu. Kod KDV'yi yalnız kalan tutardan hesaplıyordu.

## Kararlar

### Döviz

- Para birimi KDV'yi kaldırmaz.
- Türkiye'deki takımın yeni aboneliği Türk lirasıyla fiyatlanır.
- Dövizli faturada TL karşılığı ve TCMB (Merkez Bankası) döviz alış kuru yazar.
- Vergi günü, faturanın hizmet döneminin son günüdür.
- Resmî Gazete bir önceki iş gününün kurunu yayımlar. Bu yüzden kod vergi gününden önceki son bülteni kullanır.
- Kod kuru okuyamazsa fatura kesilmez. Taslak olarak kalır.
- TL faturanın tutarı dolar kuruyla çarpılmaz.

### Kredi

- Kredi yüklemesi avanstır. Yüklemede KDV yoktur.
- Kod KDV'yi krediyi düşmeden önce hesaplar.
- Kredi, KDV dahil tutarı öder. Örneğin 1.000 TL hizmetin KDV'si 200 TL'dir. Krediden 1.200 TL düşer.
- Kredi yetmezse kalan tutar borç olur. KDV ertelenmez.
- `amount_due` alanı KDV dahil borcu taşır. Ödeme ekranları bu alanı okur.
- Fatura e-postası KDV dahil tutarı yazar.

### Hediye kredi

- Satıcının verdiği hediye kredi “Free Credits” ve “Discount” kaynaklarıdır.
- Fatura kesilirken kullanılan hediye kredi indirimdir. KDV indirimden sonra kalan tutardan hesaplanır.
- Gelir çizelgesi indirimden sonraki net tutarı kullanır.
- Hediye kredinin tutarına KDV dahildir. Örneğin 120 TL hediye, net fiyatı 100 TL düşürür.
- Fatura kesildikten sonra gelen hediye kredi yalnız borcu öder. Kesilen faturanın KDV'si değişmez.
- Hizmetin tamamını hediye kredi öderse KDV tam kalır. Yanıt, otomatik yüzde 100 indirim yapılmamasını istiyor.
- Diğer kredi kaynakları KDV'yi düşürmez.

### Muhasebe dışa aktarımı

- Hediye kredi avans değildir. Dışa aktarım onu `gift_credit` türüyle gösterir.
- Hesap adı “Press Settings” kaydındaki “Gift Credit Accounting Class” alanından gelir. Alan boşsa “Gift Credit” yazılır.
- `discount_amount` sütunu faturadaki hediye kredi indirimini KDV dahil gösterir.
- Fatura iptal edilince iade satırları KDV'yi ve indirimi eksi yazar. Böylece takımın toplamında bu faturanın KDV'si ve indirimi sıfır olur.
- Press iade satırının `invoice` alanını boş bırakır. Fatura adı satırın açıklamasında yazar.
- Eski hediye kredi kaydı değişmez. Dışa aktarım türü kredinin kaynağından yeniden okur.
- Bu düzeltmeden önce iptal edilen faturaların iade satırları değişmez.

### Önceki faturalar

- Bu karardan önce kesilen fatura değişmez. Ödenmemiş eski fatura da eski tutarıyla kapanır.
- Kod eski faturayı `vat_base` alanının boş olmasından tanır.
- Taslak fatura kesilirken yeni kuralı kullanır.

### Öteki ülkeler

`vat_rules.py` ve öteki ülkelerin kredi kuralı değişmedi.

## Mali müşavirin onaylayacağı konular

1. Hediye kredinin tutarına KDV'nin dahil sayılması.
2. Hizmetin tamamını hediye kredi ödeyince KDV'nin tam hesaplanması.
3. Vergi günü olarak hizmet döneminin son gününün alınması.
4. “Referral Bonus” ve “Transferred Credits” kredilerinin ödeme sayılması.
5. Hediye kredi sınıfının hesap adı.
6. İptalde dönen kredinin yeni giriş sayılması. Satın alınmış kredi avans, hediye kredi hediye görünür.
7. Hediye kredi indirim değil ödeme olduğunda kaydın nasıl tutulacağı. Dışa aktarım bu payı ayrı göstermez.
8. Görevlinin geri aldığı hediye kredinin sınıfı. Dışa aktarım bunu kredi iadesi olarak gösterir.

## Kapsam dışı

- Dövizli fatura için e-Fatura gönderimi yoktur. Gönderim yalnız TL faturada çalışır.
- Bu düzeltmeden önce yazılan kredi hareketinde indirim payı yoktur. Dışa aktarım orada 0.00 yazar.
- TL fiyat yalnız Site Plan kaydında vardır. Press öteki planlarda dolar sayısını TL olarak yazar. Bu hata daha önce de vardı.
- Kod kuru faturayı keserken indirir. Merkez Bankası yavaş yanıt verirse fatura kesimi bekler.
- Geçmişte KDV'siz kesilen faturalar taranmadı. Koddan bu bilgi çıkmaz.
