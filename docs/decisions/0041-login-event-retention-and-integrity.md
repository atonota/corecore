# Karar notu 0041. Giriş kayıtlarının 25 ay saklanması, IP adresinin korunması ve günlük bütünlük özeti

Karar tarihi 26 Aralık 2026 Cumartesi günüdür. Bu karar CC-P333 ve G-117 gereksinimi içindir.

Proje sahibi 26 Aralık 2026 Cumartesi günü giriş kayıtlarının 25 ay saklanmasına karar verdi. Teknik ayrıntılarda en güvenli ve en yalın yol seçildi (D-10).

## Sorun

Keycloak giriş olaylarını 30 gün (`eventsExpiration: 2592000` saniye) saklıyordu. Ayrıca `PrivateEventStoreFactory` bütün olaylardan IP adresini siliyordu.

5651 sayılı kanun giriş kaydında IP adresini ve olay zamanını zorunlu kılar. Proje sahibi bu kayıtların 25 ay tutulmasını istedi. Bunun yanında parola, doğrulama ya da yetkilendirme kodu ve oturum anahtarı kayda girmemelidir. Kayıtları yalnız yetkili rol okumalı ve her günün kayıtları için değişmezliği gösteren bir bütünlük özeti üretilmelidir.

## Kararlar

1. `identity/keycloak/realm/platform-realm.json` dosyasındaki `eventsExpiration` değeri `65836800` saniye yapıldı.
   - Bu süre 762 gündür ve en uzun 25 takvim ayını kapsar.
   - `adminEventsExpiration` değeri 30 gün (`2592000` saniye) olarak bu sınırın altında kalır.
2. Giriş olaylarında (`LOGIN`, `LOGOUT`, `LOGIN_ERROR`) IP adresi ve olay zamanı korunur.
   - `PrivateEventStoreFactory` bu üç olay türünde `ipAddress` ve `time` alanlarını veritabanına yazar.
   - İmzalı denetim akışı (`EventPayloads.auditUser`) da yalnız bu üç olay türünde `ipAddress` alanını taşır.
   - Giriş dışındaki kullanıcı olaylarında (`UPDATE_EMAIL`) ve yönetici olaylarında IP adresi yine silinir.
3. Parola, kod ve oturum anahtarı hiçbir olay kaydına yazılmaz.
   - Olay deposu `sessionId` alanını boşaltır.
   - Ayrıntı (`details`) haritasındaki parola, doğrulama kodu, yetkilendirme kodu, belirteç ve oturum alanları kayıttan önce çıkarılır.
4. Giriş kayıtlarını ve özet uçlarını yalnız yetkili rol okur.
   - Realm dosyasına `login-audit-reader` rolü eklendi. Bu rol yalnız `realm-management` istemcisindeki `view-events` yetkisini verir; kullanıcı ya da istemci yazma yetkisi vermez.
   - `identity-sync` ve sıradan kullanıcı belirteçleri `view-events` yetkisi taşımaz ve hem Keycloak hem özet sunucusu tarafından reddedilir.
5. Her UTC takvim gününün giriş kayıtları için bütünlük özeti üretilir.
   - UTC, eşgüdümlü evrensel zamandır. Özet o günün sıralı ve arındırılmış giriş kayıtları üzerinden hesaplanır.
   - `LOGIN_AUDIT_DIGEST_KEY` gizli anahtarı tanımlıysa HMAC-SHA256 (anahtarlı kriptografik özet), tanımlı değilse SHA-256 özeti kullanılır.
   - Özeti elle başlatılan `identity/keycloak/bin/login-audit.py` komutu ve `POST /v1/login-events/daily-digest` HTTP ucu üretir ve doğrular. HTTP ucu `contracts/login_audit.openapi.json` sözleşmesinde tanımlıdır.
   - Zamanlanmış iş kurulmaz (D-6).
   - O günün herhangi bir kaydı değişirse hesaplanan özet kayıtlı özetle eşleşmez. Komut uyumsuzluğu bildirir ve `3` koduyla çıkar; HTTP ucu `409` ve `integrity_mismatch` yanıtı döner.

## Kapsam dışı

- Canlı sunucunun ayarları değiştirilmedi.
- Ayrı bir günlük sunucusu kurulmadı.

## Uygulama ve testler

- Realm ve olay deposu: `identity/keycloak/realm/platform-realm.json`, `identity/keycloak/event-listener/src/main/java/net/atonota/keycloak/events/PrivateEventStoreFactory.java`, `identity/keycloak/event-listener/src/main/java/au/com/ais/keycloak/webhook/EventPayloads.java`.
- Özet hizmeti, komut ve sözleşme: `identity/keycloak/login_audit.py`, `identity/keycloak/bin/login-audit.py`, `contracts/login_audit.openapi.json`.
- Testler: `identity/keycloak/tests/test_cc_p333.py`, `identity/keycloak/tests/test_standards_audit.py` ve `identity/keycloak/event-listener` JUnit testleri.
