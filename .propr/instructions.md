# ProPR hat kuralları

ProPR bu dosyayı başlattığı her işe ekler. Bu kurallar `AGENTS.md` dosyasındaki kurallarla birlikte geçerlidir.

## İşin kaynağı

- Her iş tek bir gereksinim kalemidir. Kalemin kimliği işin başlığında yazar. Örneğin başlıkta "G-73" yazar.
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

## Öncelik sırası

1. Önce belirsizliği giderin.
2. Sonra engeli kaldırın.
3. Sonra işin kalanını yapın.

## Belirsizlik

Belirsizlik, cevabı bilinmeyen sorudur. Örneğin iş metni iki biçimde anlaşılabilir.

- Belirsizliği tahminle kapatmayın.
- Cevabı önce iş metninde ve kodda arayın.
- Cevabı bulamazsanız soruyu PR'a yazın. O parçayı yapmayın.

## Engel

Engel, işin istenen biçimde bitmesini durduran şeydir. Örneğin gereken sunucu anahtarı ortamda yoktur.

1. Küçültülmüş ya da sahte bir çözüm teslim etmeyin.
2. Yaptığınız yarım değişikliği geri alın.
3. Son mesajınızın son satırını `PROPR_BLOCKED:` ile başlatın.
4. Bu satıra engeli ve gereken şeyi yazın.

Örnek satır şudur:

```text
PROPR_BLOCKED: Deneme sunucusunun adresi ortamda yok. İş için bu adres gerekir.
```

## Hatlar

İşler dört hatta yürür. Her hat aynı anda tek PR yürütür.

| Hat | Konu | Klasörler |
| --- | --- | --- |
| Hat 1 | Altyapı ve yayın | `deploy/`, `dev/press/`, `apps/press_tr/` |
| Hat 2 | Kimlik ve güvenlik | `identity/`, `libs/oidc_verify/`, `dev/security/`, `platform_core/identity/`, `platform_core/access/` |
| Hat 3 | Panel | `corecore-web` deposu, bu depoda `platform_core/shell/` |
| Hat 4 | Yapay zekâ ve uygulama çerçevesi | `platform_core/ai/`, `platform_core/model_gateway/`, `tools/press-ai/`, `apps/hrms_tr/`, `dev/hrms/`, `dev/ai_readiness/` |

- Başka hattın klasörünü değiştirmeyin.
- Başka hattın klasöründe değişiklik zorunluysa bunu engel olarak bildirin.
- Ortak dosyada yalnız kendi satırlarınızı ekleyin. Örneğin `hooks.py` ortak bir dosyadır.

## Birleştirme ve kimlik

- PR'ı kendiniz birleştirmeyin. `main` dalına doğrudan yazmayın.
- Commit mesajına yapay zekâ imzası ve ortak yazar satırı eklemeyin.
