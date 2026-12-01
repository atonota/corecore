# 0021. G-43 ayarları en zayıf izinli değerdir

Bu not `platform_core` uygulamasının parola ve oturum ayarlarını anlatır. Kararı geliştirici ajan verdi (D-10). Orkestratör kararı birleştirmede inceler. Not, PR 73'ün ProPR incelemesindeki 2 numaralı bulgudan sonra yazıldı. Tarih 29 Kasım 2026 Pazar günüdür.

## Sorun

`session_policy.apply` her `migrate` işleminde dokuz `System Settings` değerini yazar.

İlk sürüm tam eşitliğe bakıyordu. Yönetici daha sıkı bir değer seçerse `migrate` o değeri gevşetiyordu. Örneğin parola puanı 4 iken `migrate` puanı 3 yapıyordu.

## Karar

1. G-43 değerleri izin verilen en zayıf değerlerdir.
2. `migrate` daha zayıf değeri G-43 değeriyle değiştirir.
3. `migrate` daha sıkı değeri korur.
4. Şu alanlarda büyük sayı daha sıkıdır: `minimum_password_score` ve `allow_login_after_fail`.
5. Şu alanlarda küçük sayı daha sıkıdır: `allow_consecutive_login_attempts`, `reset_password_link_expiry_duration`, `password_reset_limit` ve `document_share_key_expiry`.
6. Bu dört alanda sıfır sınırı kapatır. `migrate` sıfırı G-43 değeriyle değiştirir.
7. Şu üç alan tam değerdir: `session_expiry`, `enable_password_policy` ve `logout_on_password_reset`.

## Gerekçe

- Bu seçenek en güvenli seçenektir. Kurulum bir ayarı hiçbir zaman gevşetmez.
- `session_expiry` tam değer kalır. Bu süre Keycloak'taki kiracı istemcilerinin 1 saatlik süresiyle aynı olmalıdır.

## Kanıt

Testler `apps/platform_core/platform_core/identity/tests/test_password_session_settings.py` dosyasındadır:

- `test_apply_keeps_a_stricter_value` daha sıkı altı değerin korunduğunu sınar.
- `test_apply_replaces_a_limit_that_is_switched_off` sıfır değerinin düzeltildiğini sınar.
- `test_idle_limit_is_always_the_exact_value` boşta kalma süresinin tam değer olduğunu sınar.

## Geri dönüş

Tam değer kuralına dönmek için `session_policy.py` dosyasında `AT_LEAST_FIELDS` ve `AT_MOST_FIELDS` kümelerini boşaltın.
