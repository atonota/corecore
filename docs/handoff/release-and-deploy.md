# Yayın onayı ve üretime dağıtım

Bu not yayın onayını, üretime dağıtımı ve geri almayı anlatır. Not 23 Kasım 2026 Pazartesi günü yazıldı. Not 28 Kasım 2026 Cumartesi günü bu depoya taşındı. Bilgiler aynı gün `main` dalıyla karşılaştırıldı.

## Kapsam

- Bu not denetim raporunun 5. bölümündeki 21. ve 22. işi kapsar.
- 21. iş yayın onayıdır. 22. iş üretime dağıtımdır.
- Yayın onayı G-50, G-113, G-142 ve G-151 kanıtlarına bakar.
- Dağıtım tasarımı [ortamlar belgesindedir](../dagitim/ortamlar.md). Kod `deploy/` klasöründedir.

## Görev sahibi

- 21. iş bir insan kararıdır. Karar sahibi proje sahibidir.
- Gerçek kişi verisi için hukuk sorumlusunun onayı da gerekir. Ayrıntı [data-assurance-gate.md](data-assurance-gate.md) dosyasındadır.
- 22. işin görev sahibi DevOps sorumlusudur.
- DNS kayıtlarını alan adı sorumlusu GoDaddy'de uygular.

## Yayın onayı adımları

1. DevOps sorumlusu açık borçların listesini proje kaydından çıkarır.
2. DevOps sorumlusu dört kanıtı listeye ekler. Kanıtlar kapasite, izleme, güvenlik ve uçtan uca sınamadır.
3. Proje sahibi listeyi okur.
4. Proje sahibi bütün borçlar kapandıysa yayına onay verir.
5. Proje sahibi onayı yazılı verir. Onay proje kaydına yazılır.

## Dağıtım adımları

1. DevOps sorumlusu sunucudaki sır dosyalarını hazırlar. Sırlar `/etc/atonota/prod/` klasöründe durur.
2. DevOps sorumlusu anahtar listesinin tam olduğunu denetler. Liste `deploy/settings/` klasöründedir.
3. DevOps sorumlusu prod için sunucu dışı yedek ayarını hazırlar. Ayar yoksa dağıtım betiği durur.
4. DevOps sorumlusu paketin rc ortamında sağlıklı olduğunu görür.
5. DevOps sorumlusu Jenkins'te yükseltme işini açar. İşin tanımı `deploy/jenkins/promote.Jenkinsfile` dosyasındadır.
6. DevOps sorumlusu `ACTION` değerini `promote`, `ENVIRONMENT` değerini `prod` seçer.
7. DevOps sorumlusu önce `KIND` değerini `backend` seçer ve işi çalıştırır.
8. prod işinde onayı `atonota-release-managers` grubundan biri verir.
9. Jenkins prod'da yedek alır, veritabanını taşır ve servisleri başlatır.
10. Jenkins sağlık denetimini çalıştırır.
11. Arka uç sağlıklıysa DevOps sorumlusu `KIND` değerini `web` seçer ve işi yeniden çalıştırır.

İlk kurulumda çalışan sürüm yoktur. Bu durumda betik yalnız `ATONOTA_FIRST_INSTALL=1` ile çalışır. Ortamlar belgesi ilk kurulum adımları için bir devir notuna işaret eder. Bu not 28 Kasım 2026 Cumartesi günü de depoda yoktu. DevOps sorumlusu ilk kurulumdan önce bu notu yazdırmalıdır.

## Geri alma adımları

Sağlık denetimi başarısız olursa Jenkins yalnız başarısız paketi geri alır. Sağlıklı paket geri alınmaz. prod'da Jenkins yedeği kendiliğinden geri yüklemez.

Bir kişi geri almak isterse şu adımları izler:

1. DevOps sorumlusu paketin `phase` dosyasındaki aşamayı okur.
2. DevOps sorumlusu yedeğin gerekip gerekmediğine önce karar verir. Karar `rollback` ya da `rollback-restore` olur.
3. Karar ilk geri almadan sonra da verilebilir. İlk `rollback`, dönülen paketin adını başarısız paketin klasörüne yazar. Dosyanın adı `returned-to` olur. Sonra `rollback-restore` başarısız paketin yedeğini bu kayıtla bulur.
4. Veritabanı yeni pakete uymuyorsa yedek gerekir. Yedek geri yüklenirse yedekten sonra yazılan veri silinir.
5. Yedek gerekiyorsa DevOps sorumlusu bu kaybı önce proje sahibine onaylatır.
6. DevOps sorumlusu Jenkins'te yükseltme işini açar.
7. DevOps sorumlusu `ACTION` değerini seçer. Yedek gerekmiyorsa `rollback` seçer. Onaylı yedek kararında `rollback-restore` seçer.
8. DevOps sorumlusu `ENVIRONMENT` değerini `prod` seçer.
9. DevOps sorumlusu `KIND` değerini geri alınacak pakete göre seçer: `backend` ya da `web`.
10. Jenkins seçilen işlemi bir kez çalıştırır.
11. DevOps sorumlusu sağlık denetimini yeniden çalıştırır.

Aşama `preparing` ya da `pulling` ise eski paket hâlâ çalışır. Ama `backend-pending` kaydı yerinde kalır. Bu kayıt durdukça dağıtım betiği başka bir paketi reddeder. DevOps sorumlusu kaydı `--failed <paket kimliği>` ile geri alma komutuyla temizler. Bu komut veritabanına ve çalışan pakete dokunmaz.

Aşama `stopping` ya da `backing-up` ise veritabanı değişmemiştir. Bu aşamada yedek gerekmez. DevOps sorumlusu `rollback` seçer.

Aşama `migrating` ise yalın `rollback` çalışmaz. Ortam bakım kipinde kalır. DevOps sorumlusu iki seçenekten birini seçer:

- `rollback-restore` seçer. Yedek geri yüklenir.
- Taşımayı elle bitirir ve `resume` seçer.

`resume` aşama `migrating`, `migrated` ya da `starting` iken çalışır. Aşama `migrating` ise `resume` her site için `bench migrate` komutunu yeniden çalıştırır. Aşama `migrated` ya da `starting` ise taşıma yeniden çalışmaz. `resume` ve `rollback-restore` yalnız `backend` paketinde çalışır.

İlk `rollback` çalıştıktan sonra bekleyen paket kalmaz. Bu durumda `rollback-restore` şu sırayla çalışır:

1. Betik `backend-failed` bağlantısındaki paketi bulur.
2. Betik o paketin `returned-to` kaydını okur.
3. Çalışan paket bu kayıttaki paket değilse betik durur. Örneğin arada yeni bir paket kurulmuş olabilir. Betik hiçbir hizmeti durdurmaz. Bu durumda DevOps sorumlusu ne yapılacağına karar verir.
4. Yedek eksik ya da bozuksa betik de durur. Betik yine hiçbir hizmeti durdurmaz.
5. Kayıt uyarsa betik başarısız paketin yedeğini çalışan pakete geri yükler.
6. Betik yedeğin yerini `backup-restored` dosyasına yazar. Aynı yedek ikinci kez kendiliğinden geri yüklenmez.

prod'da bu adımı yine bir kişi başlatır. Jenkins yedeği kendiliğinden geri yüklemez.

Jenkins'in dışındaki komut biçimi şudur:

```sh
deploy/bin/rollback prod backend --failed <paket kimliği>
deploy/bin/rollback prod backend --restore-backup
```

## Bağımlılıklar

- Veri güvencesi kapanmış olmalı: [data-assurance-gate.md](data-assurance-gate.md).
- Uçtan uca sınama geçmiş olmalı: [staging-e2e.md](staging-e2e.md).
- Kapasite ve izleme kurulmuş olmalı: [capacity-monitoring.md](capacity-monitoring.md).
- Güvenlik kararları kayıtta olmalı: [security-advisories.md](security-advisories.md).
- CI güvenlik kapısı kurulmuş olmalı: [ci-security.md](ci-security.md).
- `atonota.net` DNS kayıtları uygulanmış ve doğrulanmış olmalı.
- Proje sahibinin yazılı yayın onayı alınmış olmalı.

## Doğrulama

1. Dağıtım testleri depo kökünde geçmeli: `python3 -I -m unittest discover -s deploy/tests`.
2. Sunucu betiği testleri yalnız Linux'ta koşar. macOS sonucu kanıt sayılmaz.
3. Sağlık denetimi prod paketini dışarıdan HTTPS ile sınar: `deploy/bin/health prod <paket klasörü>`.
4. Sağlık kaydı sunucuya yazılmış olmalı.
5. Geri alma bir kez rc ortamında denenmiş olmalı.

## Kabul ölçütü

- Proje sahibinin yayın onayı proje kaydında yazılı.
- prod'da arka uç ve arayüz paketi sağlık denetimini geçti.
- prod için sunucu dışı yedek alındı.
- Geri alma adımı rc ortamında denendi ve sonucu kayıtta.
- Notlarda ve kayıtlarda sır değeri yok.
