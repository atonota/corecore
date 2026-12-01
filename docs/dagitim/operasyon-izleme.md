# G-36 operasyon izleme ve güvenlik kararı

[Ayar şablonu](../../deploy/settings/operations-monitoring.example.json) örnek değerleri taşır.
Dağıtım bu dosyayı kendiliğinden uygulamaz.

## Olay algılama ve uyarılar

Olay algılama, hizmetteki sorunları fark eder.
Gündüz ve gece eşikleri, olay doğrulama süresini saniye olarak gösterir.
Bu örnekleri `confirmation_threshold_day` ve `confirmation_threshold_night` alanlarıyla eşleyin.
Eşikleri uygulamadan önce rc ortamında deneyin.
rc, canlıya çıkmadan önce kullanılan deneme ortamıdır.

Telegram ve e-posta alıcıları örnektir.
Telefon araması bu ayar şablonunun dışında kalır.

## Ajan güncellemesi

Ajan, sunucuda çalışan yardımcı yazılımdır.
Her yeni sürümün güncellemesini `Agent Update` kaydıyla başlatın.
Sürümü önce rc sunucusunda deneyin.
Aynı sürüm rc sunucusunda başarılı olmadan başka ortama geçmeyin.
Canlı ortama geçiş için ayrıca kullanıcı onayı alın.

## Hata ve ziyaret kayıtları

`Trace Server` kaydı, hata izleme sunucusunu tanımlar.
Şablon, kendi sunucumuzda çalışacak GlitchTip seçeneğini gösterir.
`Analytics Server` kaydı, Plausible ziyaret ölçüm sunucusunu tanımlar.
Şablondaki adresler örnektir. Kurulumda gerçek adresleri yetkili kişi girer.

## Güvenlik ajanı ve tarama kararı

İlk uygulama rc ortamında yapılır.
Wazuh güvenlik olaylarını izler.
YARA, dosyaları zararlı yazılım kurallarına göre denetler.
auditd, sunucudaki güvenlik olaylarını kayda alır.

`Server` kaydındaki `is_wazuh_agent_installed` alanı Wazuh kurulumunu gösterir.
`is_yara_installed` ve `is_auditd_setup` alanları YARA ve auditd durumunu gösterir.
Durum alanlarını yalnız kurulum doğrulandıktan sonra güncelleyin.

İlk zararlı yazılım taramasını rc ortamında elle başlatın.
Sonucu `Malware Scan` kaydında denetleyin.
Canlı tarama kararı için test sonucunu Team B PO'ya iletin.
