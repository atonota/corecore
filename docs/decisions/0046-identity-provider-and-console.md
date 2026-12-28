# Karar notu 0046: varsayılan giriş idpass'tir, panelde Kimlik bölümü vardır

Karar tarihi 27 Aralık 2026 Pazar günüdür. Proje sahibi iki şey istedi:

1. corecore'un varsayılan giriş yöntemi idpass olsun.
2. Panelde Kimlik bölümü olsun.

Bu not [0028 numaralı notu](0028-idp-pass-frappe-layer.md) tamamlar.

Kimlik bölümü idpass'in ticari kullanımıdır. Giriş kodu bu bölüme bağlanmaz. Ayrım [0047 numaralı not](0047-idpass-corecore-ownership.md) içindedir.

## 1. Giriş sağlayıcısı

### Ölçülen durum

- Varsayılan giriş zaten idpass'ti. Adresler `keycloak_*` ayarlarından üretiliyordu.
- Eksik olan başka sağlayıcıydı. Kod yalnız Keycloak'ın adres biçimini biliyordu.

### Karar

- `identity_oidc_issuer` ayarı boşsa site idpass ile çalışır. Varsayılan budur.
- Ayar doluysa site o OIDC sağlayıcısıyla çalışır. OIDC, uygulamaların girişi doğruladığı ortak kuraldır.
- Sunucu sağlayıcının adreslerini sağlayıcının kendi OIDC belgesinden okur.
- Belge okunamazsa ya da bir kurala uymazsa oturum açılmaz.
- Sunucu yalnız sağlayıcının kendi adresine gider. Başka adres gerekiyorsa yönetici onu `identity_oidc_extra_hosts` listesine yazar.

### Başka sağlayıcıda değişen kurallar

- Giriş yeni hesap açmaz. Hesap sitede zaten açık olmalıdır.
- Sağlayıcı e-postayı doğrulamış olmalıdır.
- Oturum en çok 1 saat sürer. Çünkü sunucu bu sağlayıcıya oturumu soramaz.
- Yönetici girişi yine `acr=admin` değerini ister. Sağlayıcı bu değeri vermezse yönetici giremez.
- Yalnız idpass'te olan işler kapalıdır. Örneğin Kimlik bölümü kapalıdır.

### idpass'e ulaşılamazsa

Yeni bir arka kapı eklenmedi. Eski acil yol geçerlidir. DevOps sorumlusu `identity_keycloak_only` ayarını kısa süre `0` yapar. Adımlar [kimlik modülünün belgesindeki](../../apps/platform_core/platform_core/identity/README.md) "Geri açma yolu" bölümündedir.

## 2. Panelin Kimlik bölümü

### Panel idpass'i hangi kimlikle çağırır?

Panel idpass'i doğrudan çağırmaz. Yol şöyledir:

1. Tarayıcı kendi corecore sitesini çağırır. Bu çağrı oturum çerezi ve CSRF belirteci taşır.
2. corecore sunucusu kişinin rolüne bakar. Kişi “Tenant Admin” ya da “System Manager” olmalıdır.
3. corecore sunucusu kişinin kısa ömürlü erişim belirtecini idpass'e gönderir.
4. idpass belirtecin imzasını, hedefini, istemcisini ve süresini denetler.
5. idpass kişinin kurumdaki üyeliğine kendisi bakar. Yanıtı bu üyeliğe göre verir.

Bu yolun sonuçları şunlardır:

- Belirteç ve gizli anahtar tarayıcıya gitmez.
- idpass'te CORS açılmaz. CORS, başka sitenin sayfasına izin veren tarayıcı kuralıdır.
- corecore sunucusunun idpass'te kendi yetkisi yoktur. Yalnız o anki kişi adına sorar.
- İstek yol, sunucu adresi ya da kişi adı seçemez. İzinli dokuz işlem kodda yazılıdır.

### Hangi işlem yeniden giriş ister?

Dönüş adresi ekleme ve ekip daveti yeni giriş ister. Giriş 300 saniyeden eskiyse kişi yeniden giriş yapar. Böylece çalınan eski bir oturum, girişleri başka siteye yönlendiremez.

Bu iki işlem için parola ya da e-posta bağlantısı yeter. Kiracı yöneticisinin geçiş anahtarı olmayabilir.

### Kurumlar nasıl ayrılır?

- Ayrımı idpass yapar. corecore gönderilen kurum adına güvenmez.
- Kişi üye olmadığı kurumun uygulamasını, davetini ya da kullanımını okuyamaz. Yanıt 403 olur.
- idpass hesabı olmayan kişi veri görmez. Panel kişiye önce idpass hesabı açmasını söyler.
- İki tarafta da bunun testi vardır.

### Seçilmeyen yollar

- **Tarayıcı idpass'i kendisi çağırsın.** Seçilmedi. Belirteç tarayıcıya giderdi.
- **corecore tek bir servis hesabı kullansın.** Seçilmedi. O hesap bütün kurumları görürdü.
- **İki site ortak çerez kullansın.** Seçilmedi. İki ürün birbirine bağlanırdı.

### İlk teslimde olmayanlar

Ödeme, paket, gizli anahtar yenileme ve uygulama kapatma panelde yoktur. Bu işler idpass'in kendi sayfalarında kalır. O sayfalar kaldırılmadı.

## 3. Canlı kurulum adımları

Bu adımlar yapılmadı. Her adım proje sahibinin ayrı onayını ister. Adımları DevOps sorumlusu sırayla uygular.

1. idpass sürümünü kurun. Sürüm `idpass_cloud.panel_access` dosyasını taşımalıdır.
2. Keycloak'ta `aud-identity-console` adlı istemci kapsamını açın. Kapsam belirtece yalnız `identity-console` hedefini ekler.
3. Kapsamı sitenin giriş istemcisine "isteğe bağlı" olarak bağlayın.
4. idpass sitesinde `idpass_panel_access` ayarını yazın. Ayar giriş adresini, hedefi ve sitenin istemci adını taşır.
5. corecore sitesinde `identity_console_url` ayarını yazın. Değer idpass sitesinin HTTPS adresidir.
6. Yöneticiden çıkış yapıp yeniden girmesini isteyin. Eski oturum yeni kapsamı taşımaz.

2. ve 3. adımı 5. adımdan önce yapın. Sıra bozulursa Keycloak girişi reddeder. O durumda `identity_console_url` ayarını silin. Giriş hemen düzelir.

`create-tenant-client.py` betiği fazladan isteğe bağlı kapsam taşıyan istemciyi kabul etmez. Bu betiği 3. adımdan önce çalıştırın.

Geri almak için `identity_console_url` ve `idpass_panel_access` ayarlarını silin. Bölüm kapanır, giriş aynı kalır.

## 4. Denenen ve denenmeyen

- Belirteç yolu yerel bir Keycloak 26.8.2 sunucusunda denendi (`pass`). idpass kodu yeni belirteci kabul etti. Kapsamsız belirteci, kimlik belirtecini ve başka istemcinin belirtecini reddetti.
- Kapsam istemciye bağlı değilken Keycloak girişi `invalid_scope` hatasıyla reddetti. Yukarıdaki sıra bu yüzden önemlidir.
- Başka sağlayıcıyla giriş, sahte bir OIDC sunucusuyla denendi (`pass`). Gerçek bir dış sağlayıcıyla denenmedi (`not_run`).
- idpass yerel bir Frappe 16 sitesine kuruldu ve gerçek Keycloak belirteciyle denendi (`pass`). Dokuz işlem de doğru yanıt verdi.
- Aynı denemede ikinci kurumun yöneticisi ilk kurumun yedi işlemini çağırdı. idpass yedisini de 403 ile reddetti.
- Panelden idpass'e kadar bütün yol tek seferde denenmedi (`not_run`). Canlı sunucuda deneme de yapılmadı (`not_run`).
