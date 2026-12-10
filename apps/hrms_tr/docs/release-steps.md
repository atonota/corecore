# HRMS TR yayın adımları

Bu belge HRMS TR uygulamasının yeni sürümünün nasıl yayımlandığını anlatır.
Belge G-102 gereksinimine aittir. İş kaydı AJA-7178 numaralıdır.

## Durum

Yayın hattı henüz gerçek sunucuda çalışmadı.
Bu adımların sunucu parçası `not_run` durumundadır.
Deneme sunucusu kurulumu [devir notundadır](../../../docs/handoff/hrms-tr-staging-install.md).

## Yayın hattı nasıl çalışır

HRMS TR tek başına yayımlanmaz.
Uygulama, kiracı imajının içinde yayımlanır.
Kiracı imajı, kiracı sitesini çalıştıran kap görüntüsüdür.

- İmajı `deploy/images/tenant.Dockerfile` dosyası tarif eder.
- İmaj derlenirken `bench build` çalışır. Bu komut `tr.po` dosyasını derler.
- Hattın aşamaları `deploy/jenkins/backend.Jenkinsfile` dosyasındadır.
- Sürüm kaydını `deploy/release.py` yazar. Sürüm kaydı, imajların özetini tutan dosyadır.
- Ortam sırası alpha, beta, rc ve prod biçimindedir.
- Tasarımın tamamı `docs/dagitim/ortamlar.md` dosyasındadır.

Press üzerindeki yayın akışı ayrı bir nottadır.
Bu not `docs/handoff/g14-app-release-flow.md` dosyasıdır.

## Geliştiricinin adımları

1. Sürüm numarasını `apps/hrms_tr/hrms_tr/__init__.py` dosyasında artırın. Numara üç parçalıdır. Örneğin `0.0.2` yazın.
2. Değişikliği `apps/hrms_tr/CHANGELOG.md` dosyasının başına yazın.
3. Görünen metin değiştiyse iki çeviri dosyasını birlikte güncelleyin. Dosyalar `apps/hrms_tr/hrms_tr/translations/tr.csv` ve `apps/hrms_tr/hrms_tr/locale/tr.po` dosyalarıdır.
4. Rol, erişim kuralı ya da alan ayarı değiştiyse süzgeci güncelleyin. Süzgeç `apps/hrms_tr/hrms_tr/hooks.py` dosyasındaki `fixtures` listesidir.
5. Kayıtları geliştirme sitesinden süzgeçle aktarın.

   ```sh
   bench --site <site> export-fixtures --app hrms_tr
   ```

6. Menü ya da bildirim değiştiyse kaydı geliştirici kipindeki sitede kaydedin. Frappe dosyayı `apps/hrms_tr/hrms_tr/hrms_tr` klasörüne yazar.
7. Dosya denetimini çalıştırın.

   ```sh
   python3.14 -B -m unittest dev/tests/test_hrms_tr_scaffold.py
   ```

8. Site testlerini çalıştırın.

   ```sh
   dev/bin/test hrms_tr
   ```

9. Dalı gönderin ve `main` dalına PR açın.

## Hattın adımları

Bu adımları Jenkins yürütür. Geliştirici bu adımları elle çalıştırmaz.

1. PR `main` dalına birleşince ana hat başlar.
2. Hat, kapı testlerini koşar. `dev/bin/test hrms_tr` bu kapılardan biridir.
3. Hat, kiracı imajını bir kez derler.
4. Hat, sürüm kaydını `deploy/release.py` ile yazar.
5. Hat, sürümü alpha ortamına kurar.
6. Sonraki ortama geçişi `deploy/jenkins/promote.Jenkinsfile` yürütür. Geçişi bir insan onaylar.
7. Sunucuda `deploy/remote/apply` betiği her sitede `bench migrate` çalıştırır.
8. `bench migrate`, uygulamanın kayıtlarını siteye işler. Menü, bildirim, rol ve erişim kuralı bu kayıtlardandır.
9. `.github/workflows/env-release.yml` akışı dağıtımı GitHub sürüm kaydına yazar. Kayıt, `hrms_tr` commit kodunu taşır.

## Yeni siteye kurulum

Yeni sitede uygulamayı şu komut kurar:

```sh
bench --site <site> install-app hrms_tr
```

Komut ikinci kez çalışırsa hiçbir şeyi değiştirmez.
Frappe “App hrms_tr already installed” yazar.
`bench migrate` komutunu yeniden çalıştırmak da kayıtların içeriğini değiştirmez.
Bu davranışı `hrms_tr/tests/test_scaffold.py` testi dener.

## Kiracının kendi kayıtları

Kiracının eklediği rol ve alan ayarı uygulamaya girmez.
Süzgeç yalnız uygulamanın kendi kayıtlarını seçer.
Örneğin “Tenant Field Officer” adlı kiracı rolü aktarım dosyasına girmez.
Kiracıya özel çeviri, sitedeki “Translation” kaydında kalır.

## Geri dönüş

Geri dönüşü hat yürütür. Geliştirici sunucuda komut çalıştırmaz.
Geri dönüş kuralları `docs/dagitim/ortamlar.md` dosyasındadır.
