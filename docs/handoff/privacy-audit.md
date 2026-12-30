# Kişisel veri ve işlem geçmişi testleri

## G-52

HRMS TR testi sentetik çalışan verisi kullanır.
Test, indirme talebinin özel bir dosya oluşturduğunu denetler.
Test, başka bir çalışanın kaydının dosyaya girmediğini denetler.
Silme testi, kişisel alanları ve korunan iş geçmişini denetler.

Press TR kişisel veri kancası etkindir.
Kanca `apps/press_tr/press_tr/hooks.py` dosyasında `user_data_fields` adını taşır.
Kişisel veri indirme dosyası iki kayıt türünü okur: `PTR Identity Link` ve `PTR Recovery Review`.
İndirme dosyasında `PTR Recovery Review` kaydının `review_note` alanı gizlenir.
`PTR Keycloak Session` kaydı kapsam dışıdır. Bu kayıt canlı oturum kimliği taşır. Hesap silme bu kaydı siler.
`PTR MCP Call` kaydı da kapsam dışıdır. Bu kayıt hizmet hesabının işlem günlüğüdür.
Test `apps/press_tr/tests/test_user_data_fields.py` dosyasındadır.
Test, kancanın yorum satırı olmadığını ve indirme dosyasını denetler.
Test, hesap silmenin inceleme notunu temizlediğini de denetler.
Bu açık kayıt 27 Aralık 2026 Pazar günü kapandı (CC-P237).
Hukuk sorumlusu saklama sürelerini belirler. Karar O-68'de kayıtlıdır.

## G-64

İşlem testi kullanıcıyı, aracı, onayı, sonucu ve değişiklik kaydını denetler.
Maliyet testi yerel bir sahte sağlayıcı kullanır.
Test, kullanıcıyı, token sayısını, maliyeti ve para birimini denetler.
Token, modelin işlediği metin parçasıdır.

Karar notu 0002, iki kaydın oturum kimliğiyle eşleşeceğini söyler.
Maliyet kaydında oturum kimliği alanı yok.
Bir oturumda birden fazla işlem olabilir.
AJA-132, kayıtları konuşma düzeyinde bağlama kararı aldı.
Team B PO, model geçidi için kodlama işi açar.
Model geçidi, maliyet kaydına konuşma kimliğinin aynı özetini yazar.
Ekip, bağlantı kurulduktan sonra iki kaydın özetini karşılaştırır.

Yönetici denetim ekranı kapsam dışı: atonota-web.
