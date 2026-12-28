# Karar notu 0038: Kuruluş üyeliğinin tek esas kaynağı idpass olur

Karar tarihi 26 Aralık 2026 Cumartesi günüdür. Bu karar CC-P346, AJA-392 ve Codex bulgu 9 kalemleri içindir.

Ürün sahipliğinin tamamı [0047 numaralı not](0047-idpass-corecore-ownership.md) içindedir.

Proje sahibi kararları ajana bıraktı (D-10). Ajan en güvenli ve en yalın seçeneği seçti. Proje sahibi kararı değiştirebilir.

## Sorun

Kuruluş üyeliği iki yerde tutuluyordu:

1. Kimlik sunucusundaki Keycloak kuruluşu (`identity-sync` ve `atonota-login apply` burayı okuyordu).
2. Kiracı sitesindeki `PLT Organization Membership` kaydı (üyelik kanıtı ve `enterprise-sso-required` rolü buradan çıkıyordu).

İki kayıt birbirinden ayrılabiliyordu. Örneğin kullanıcı kuruluşundan çıktığında Frappe kaydı `active` kalabiliyordu. Bu durumda şirketten çıkan kişinin kurumsal rolü ve oturum yetkisi açık kalabiliyordu. Yöneticiler Frappe kaydını elle değiştirebildiği için iki taraf kolayca sapıyordu.

## Kararlar

1. Kuruluş üyeliğinin tek esas kaynağı idpass'tir.
   - idpass, kuruluş üyeliğini kendi içindeki Keycloak kuruluşunda tutar.
   - Keycloak, idpass ürününün altında çalışan bir iç servistir. Ayrı bir üyelik kaynağı değildir.
2. Frappe'deki `PLT Organization Membership` kaydı esas kaynak değildir. Bu kayıt idpass'ten türetilen bir yansımadır.
   - Kaydı yalnız `identity-sync` servisi yazar.
   - `System Manager`, `Tenant Admin` ve `Administrator` dahil hiçbir kullanıcının kaydı elle açmasına, değiştirmesine, yeniden adlandırmasına veya silmesine izin verilmez. Elle değişiklik `PermissionError` ile reddedilir.
3. idpass'te üyelik bitince Frappe kaydı ve kurumsal roller aynı veritabanı işleminde kapanır.
   - `identity-sync` kullanıcıyı kiracı sitesinde kapattığında (`set_enabled(enabled=False)` veya `provision(enabled=False)`), `OrganizationMembershipSync.close_membership_and_roles` tek kayıt noktası (`savepoint`) içinde çalışır.
   - Etkin ve duraklatılmış `PLT Organization Membership` kayıtları `ended` durumuna çekilir. Böylece `required_realm_roles` içindeki `enterprise-sso-required` rolü de düşer.
   - Aynı işlemde kullanıcının `User` kaydındaki `role_profiles` ve `roles` listeleri boşaltılır ve hesap kapatılır.
   - İki yazımdan biri hata verirse kayıt noktası geri alınır ve kısmi durum kalmaz. Oturum kapatma (`clear_sessions`) iki veritabanı yazımı tamamlandıktan sonra çalışır.
4. `atonota-login compare-memberships` komutu fark bulunca onaylı düzeltme önerisi üretir.
   - Komut Keycloak üzerinde salt okunur kalır ve doğrudan yazma yapmaz.
   - Fark bulunduğunda rapor `remediation` bölümünü ve `proposal_digest` özetini üretir. Her öneri adımı Frappe kaydını `identity-sync` üzerinden idpass durumuna getirecek işlemi tanımlar ve insan onayı gerektirir (`requires_approval: true`).
   - Operatör `--approval-id` ve `--proposal-digest` seçenekleriyle öneriyi onaylayabilir. Özet değişmişse komut `proposal_changed` hatasıyla durur.

## Uygulama

- `apps/platform_core/platform_core/identity/enterprise_membership.py`: `OrganizationMembershipSync` hizmetini kurucu bağımlılıklarıyla (`MembershipRecordStore`, `CorporateRoleRevoker`, `organization_reader`) tanımlar ve elle yazmaları `require_identity_sync_write` ile reddeder.
- `apps/platform_core/platform_core/identity/doctype/plt_organization_membership/`: Yazma, oluşturma ve silme izinlerini kapatır; denetleyici (`PLTOrganizationMembership`) yalnız `identity-sync` yazmalarına izin verir.
- `apps/platform_core/platform_core/identity/provisioning.py`: Kullanıcı açma ve kapama adımlarında `PLT Organization Membership` kaydını ve kurumsal rolleri `OrganizationMembershipSync` ile eşitler.
- `identity/atonota_login/atonota_login/keycloak_apply.py` ve `identity/atonota_login/bin/atonota-login`: `MembershipComparisonService` ile farkları ve onaylı düzeltme önerisini üretir.

## Testler

- `apps/platform_core/platform_core/tests/test_cc_p346.py`: Ayrı `cc-p346.localhost` deneme sitesinde ve sahte Keycloak ile CC-P346-A (üyelik bitince kayıt ve kurumsal rollerin aynı işlemde kapanması ve hata anında geri alınması), CC-P346-B (elle yönetici değişikliğinin reddi) ve CC-P346-C (fark ve onaylı düzeltme önerisi) senaryolarını doğrular.
- `identity/atonota_login/tests/test_cc_p346.py`: `compare-memberships` düzeltme önerisi ve onay özeti denetimlerini doğrular.
