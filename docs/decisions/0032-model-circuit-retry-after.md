# Karar notu 0032. Durdurulan model ve yeniden deneme süresi

Karar tarihi 25 Aralık 2026 Cuma günüdür. Bu karar CC-147 ve CC-151 kalemleri içindir.

Proje sahibi kararları ajana bıraktı (D-10). Ajan en güvenli ve en yalın seçeneği seçti. Proje sahibi kararı değiştirebilir.

## Sorun

Sağlayıcı yanıt vermezse model geçidi 503 yanıtı döner. CC-147 bu yanıta `retry_after` alanını ekler. Bu alan kullanıcıya kaç saniye sonra yeniden deneyeceğini söyler.

CC-151 bir devre kesici ekler. Devre kesici, art arda hata veren modeli bir süre durdurur. Model 3 kez art arda hata verirse 60 saniye durur. Tek bir hata modeli durdurmaz.

İki kalem aynı alanı farklı biçimde bekliyordu. CC-147 tek hatadan sonra bekleme süresi bekliyordu. CC-151 ise tek hatadan sonra modeli hemen yeniden deniyordu.

## Kararlar

1. Model durdurulmuşsa `retry_after` değeri durdurmanın kalan saniyesidir.
   - Örneğin model 20 saniye önce durduysa değer 40 olur.
2. Model durdurulmamışsa CC-147 kuralı geçerlidir. Değer sağlayıcının istediği bekleme süresidir.
   - Örneğin sağlayıcı 429 yanıtı verirse değer 60 olur.
3. İki süre birlikte varsa büyük olan seçilir.
4. Bir hedef hemen denenebiliyorsa `retry_after` yazılmaz. Bu CC-147 kuralıdır.
   - Tek bir hata modeli durdurmaz. Bu yüzden ilk iki hatada değer yoktur.
5. Model durdurulmuşken de sağlayıcının hata metni gösterilmez. Yanıtta yalnız CC-147'nin ortak hata kodu bulunur.

## Uygulama

- `gateway._retry_after` iki süreyi okur ve büyük olanı alır.
- `ModelCircuit.stopped_until` durdurmanın bitiş zamanını verir.
- Model denenirken yeni istekler bekler. Bu sırada değer denemenin en uzun süresine kadar çıkabilir. Bu süre 135 saniyedir.
- Sözleşme dosyası `contracts/platform_core-model-gateway.openapi.yaml` bu kuralı anlatır.

## Testler

- `test_cc_151.py` dört durumu sınar. Bunlar açık devre, kapalı devre, iki süre birlikte ve hata metnidir.
- `test_cc_147.py` örnek kesintiyi artık 3 hatayla sınar.
