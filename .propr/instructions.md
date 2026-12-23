# ProPR ürün teslimi

ProPR bu dosyayı başlattığı her işe ekler. Bu kurallar `AGENTS.md` dosyasındaki kurallarla birlikte geçerlidir.

## İşin kaynağı

- Her iş tek bir gereksinim kalemidir. Kalemin kimliği işin başlığında yazar. Örneğin başlıkta "CC-107" yazar.
- Yalnız o kalemi yapın. Başka kalemin işini bu işe katmayın.
- Kalemin metni ve kabul ölçütü işin açıklamasındadır. Açıklamada olmayan bir özellik eklemeyin.

## Tek PR

PR, `main` dalına açılan birleştirme isteğidir.

- Bir kalem tek PR ile biter.
- Önce düşen testi yazın. Sonra kodu yazın.
- İnceleme düzeltmesini ve güvenlik düzeltmesini aynı PR'da yapın.
- PR açıklamasına kalemin kimliğini yazın. Yazdığınız testi ve çalıştırdığınız komutları da yazın.
- Her komutun sonucunu `pass`, `fail`, `not_run` ya da `not_applicable` olarak yazın.

## Yeni iş açmayın

- GitHub'da yeni iş kaydı açmayın. Alt görev açmayın. İkinci bir PR açmayın.
- Kapsam dışı bir sorun görürseniz sorunu düzeltmeyin. Sorunu PR açıklamasında "Kapsam dışı bulgular" başlığına yazın.
- İnceleme, test ya da kayıt için ayrı iş istemeyin. Bu adımlar aynı PR'ın parçasıdır.

## Geliştirme ve doğrulama

1. Görevi bu ürün deposunda uygulayın. Takip sistemi, plan veya belge tek başına teslim değildir.
2. Olağan teknik kararları geçerli kod ve kabul ölçütleriyle çözün. Riskli veya yetkisiz işlemi ayırın. Kalan kodu ve testleri bitirin.
3. Sınıf, çağrı noktası, sözleşme ve test aynı işin parçalarıdır. Ortak dosyalarda yalnız ilgili satırları değiştirin.
4. Gerçek bağlantı kullanılamıyorsa ürün kodunu koruyun, testte dış sınırı temsil edin. Canlı doğrulama yapılmış sayılmaz.
5. Yazma yetkisi, dış onay ya da ana dal denetimi eksikse yerel kaydı veya açılan isteği koruyun. İsteğin bağlantısını ve doğrulanamayan adımı bildirin. Aynı işi tekrar açmayın.
6. Yalnız hiçbir güvenli kodlama adımı kalmadıysa son satırda \`PROPR_BLOCKED:\` ile somut kanıtı ve devam koşulunu bildirin. Çalışmayı silmeyin.

## Birleştirme ve kimlik

- PR'ı kendiniz birleştirmeyin. `main` dalına doğrudan yazmayın.
- Commit mesajına yapay zekâ imzası ve ortak yazar satırı eklemeyin.
