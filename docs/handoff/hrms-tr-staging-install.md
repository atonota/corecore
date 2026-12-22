# HRMS TR deneme sunucusu kurulumu, devir notu

Bu not G-102 ve G-107 gereksinimlerinin sunucu parçasını anlatır.
İş kaydı AJA-7178 numaralıdır. Dal adı `pc/hrms-app-scaffold` olur.

## Durum

Deneme sunucusu kurulumu yapılmadı. Durum `not_run` olur.
Ajanlar sunucuya dokunmaz. Bu adımları DevOps sorumlusu uygular.
Yerel testler sunucu kurulumunun kanıtı değildir.

## Yerelde denenenler

Testler yereldeki geçici bir test sitesinde koştu.
Sitede Frappe 16.56.0 ve HRMS 16.54.1 kuruluydu.

- Uygulamayı ikinci kez kurmak kayıtları değiştirmedi.
- Süzgeçli aktarım yalnız uygulamanın kayıtlarını verdi.
- Menü ve bildirim kayıtları siteye geldi.
- Bildirim, talep sahibine Türkçe konu ile ulaştı.
- `tr.po` dosyası derlendi ve Frappe çeviriyi bu dosyadan okudu.

## Sunucuda yapılacaklar

Bu adımları DevOps sorumlusu deneme sunucusunda uygular.

1. Bu dalı taşıyan sürümü deneme ortamına kurun. Kurulumu yayın hattı yapar.
2. Sitede uygulamanın kurulu olduğunu görün.

   ```sh
   bench --site <site> list-apps
   ```

3. Yeni bir sitede uygulamayı kurun.

   ```sh
   bench --site <site> install-app hrms_tr
   ```

4. Aynı komutu ikinci kez çalıştırın. Frappe “App hrms_tr already installed” yazmalıdır.
5. `bench --site <site> migrate` komutunu iki kez çalıştırın. İkinci çalışma hata vermemelidir.
6. Sitede “HRMS TR” menüsünü açın. Menüde dört bağlantı görünmelidir.
7. Bir izin talebini onaylayın. Talep sahibinin bildirim listesine bakın.
8. Onaylayan kullanıcının dili Türkçe ise konu “İzin talebiniz onaylandı.” olmalıdır.

## Kabul

DevOps sorumlusu her adımın sonucunu iş kaydına yazar.
Sonuç `pass` ya da `fail` olur.
Bir adım `fail` olursa DevOps sorumlusu ilk hata metnini kayda ekler.

## Bilinen sınırlar

- Bildirim, kaydı açan kullanıcıya gider. İK bir çalışan adına talep açarsa bildirim İK kullanıcısına gider.
- Frappe konuyu onaylayan kullanıcının diliyle yazar. Talep sahibinin dili konuyu değiştirmez.
- Bildirim yalnız sistem bildirimidir. Uygulama e-posta ve SMS göndermez.
- Bu Frappe sürümünde eski “Workspace Sidebar” kaydı arşivdir. Uygulama bu yüzden “Sidebar” kaydı taşır (O-81).
