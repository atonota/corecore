# G-85 kapanış kanıtı: yapay zekâ araçlarında yetki eşitliği

Bu belge G-85 gereksiniminin koşu kaydıdır. Kaynak iş AJA-532 kaydıdır.
Koşu 23 Aralık 2026 Çarşamba günü yapıldı.

G-85 şunu ister: Yapay zekâ aracı, kullanıcının REST ucunda aldığı yetkiyle çalışır.
Kurallar `docs/decisions/0002-ai-layer.md` dosyasının 6. bölümündedir.

## Yeni test

Eksik kanıt, erişim kuralı retlerinin günlüğe yazılmasıydı.
Erişim kuralı, “PLT Access Rule” kaydıdır. Kural kimin hangi kaydı göreceğini söyler.
Günlük, “PLT AI Action Log” kaydıdır.

Yeni test dosyası şudur:
`apps/platform_core/platform_core/access/tests/test_ai_record_rule_denials.py`

Test MCP ucunu gerçek HTTP isteğiyle çağırır.
İstek yalnız ajan belirtecini taşır. Oturum çerezi göndermez (D-6).
Beklenen ret kodları `contracts/platform_core-yapay-zeka.openapi.yaml` dosyasındandır (D-1).

Test şu beş durumu sınar:

1. Çalışan, kendi kuralının dışındaki kaydı okuyamaz. Ret günlüğe `denied` olarak yazılır.
2. Yönetici, başka ekibin kaydını okuyamaz. Ret günlüğe yazılır.
3. Kuralı olmayan kullanıcı boş liste alır. Tek kayıt isteği reddedilir ve günlüğe yazılır.
4. Kural içindeki kayıtta bile 1. izin seviyesindeki alan reddedilir. Ret günlüğe yazılır.
5. Kural içindeki kayıt okunur. Günlükte karar `allowed` olur. Bu durum karşılaştırma içindir.

Her ret satırında kullanıcı, belirteç türü ve ret nedeni denetlenir.
Ret yanıtında kaydın değeri bulunmaz.

Kod zaten vardı. Bu yüzden test ilk koşuda geçti.
Yeni kod yazılmadı. Test yalnız var olan davranışın kanıtıdır.

## Kanıt tablosu

| Madde | Test | Sonuç |
| --- | --- | --- |
| Kısıtlı kullanıcı başkasının kaydını okuyamaz | `ai.tests.test_read`, `ai.tests.test_permission_parity`, yeni test 1 ve 2 | pass |
| Erişim kuralı listede ve tek kayıtta aynı sonucu verir | `access.tests.test_surface_matrix`, yeni test 3 | pass |
| İzin seviyesi yüksek alan dönmez | `ai.tests.test_read`, `ai.tests.test_permission_parity`, yeni test 4 | pass |
| İzinsiz DocType reddedilir | `ai.tests.test_read`, `ai.tests.test_permission_parity` | pass |
| Her ret günlüğe `denied` olarak düşer | `ai.tests.test_permission_parity`, yeni testin 1. ile 4. durumu | pass |
| Onaydan sonra izin yeniden denetlenir | `ai.tests.test_approval` | pass |
| Araç kodunda izin atlayan çağrı yoktur | `dev/tests/test_ai_layer_static_rules.py` | pass |
| Alan okuma ve yazma kuralları | `dev/tests/test_ai_field_rules.py` | pass |

## Komutlar ve sonuçlar

Site testleri yerel Frappe sitesinde koştu. Site adı `test-platform-core.localhost` idi.
Ortam `colima` profilindeydi. `factory` profilinde imaj derlemesi DNS hatası verdi.

Önce ortamın değişkenleri verildi:

```sh
export PANE_PORT=5320 FS_COLIMA_PROFILE=default
```

| Komut | Test sayısı | Sonuç |
| --- | --- | --- |
| `dev/bin/test platform_core --module platform_core.access.tests.test_ai_record_rule_denials` | 5 | pass |
| `dev/bin/compose run --rm --no-deps tenant-web bench --site test-platform-core.localhost run-tests --app platform_core --module platform_core.ai.tests.test_permission_parity` | 4 | pass |
| Aynı komut, modül `platform_core.ai.tests.test_read` | 12 | pass |
| Aynı komut, modül `platform_core.access.tests.test_surface_matrix` | 30 | pass |
| Aynı komut, modül `platform_core.ai.tests.test_approval` | 25 | pass |
| `python3.14 -B -m unittest dev.tests.test_ai_field_rules dev.tests.test_ai_layer_static_rules` | 25 | pass |
| `ruff check` ve `ruff format --check`, yeni test dosyası | 1 dosya | pass |

## Açık kalanlar

- Jenkins, `platform_core` testlerini Frappe sitesinde koşar. Bu koşu GitHub CI'da yoktur.
  Jenkins koşusu bu işte yapılmadı. Durumu `not_run` olarak kalır.
- `dev/bin/ruff` komutu bütün uygulamada 31 eski bulgu verir.
  Bulgular bu işin dosyalarında değildir.
