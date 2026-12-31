### SDK Example

Ekip not defteri, SDK ile baştan sona çalışan küçük bir örnek modüldür (CC-P408).
Uygulama `press-ai scaffold-app` iskelet aracıyla üretildi.

- Kayıt türü: `SDE Team Note`.
- İşlemler: `sdk_example.team_notes` modülünün `add_note` ve `list_notes` işlemleri.
- Ekran: `/panel/sdk-example/team-notes`, dosyası `public/screens/team_notes.js`.
- Olay: `sdk_example.note_created`, kayıt commit olunca kuyruğa girer.
- Yapay zekâ aracı: `sdk_example_propose_team_note`. Not, kullanıcı onaylayınca kaydedilir.

Deneme sitesine kurmak için şu adımları izleyin:

```bash
bench --site cc-p408.localhost install-app sdk_example
bench --site cc-p408.localhost set-config sdk_enabled_apps '["sdk_example"]' --parse
```

Testi depo kökünden çalıştırın:

```bash
PYTHONPATH=apps/platform_core:apps/sdk_example python3.14 -B -m unittest sdk_example.tests.test_cc_p408
```

SDK açığı: `call_action` ucu işleme parametre geçirmez. Bu yüzden işlemler değerleri istek gövdesinden okur.

#### License

MIT
