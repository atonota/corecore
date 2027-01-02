# Customer Profiles

Bu uygulama bir müşterinin modüllerden gelen olaylarını tek profilde toplar (CC-P436).
Profil her zaman tek bir şirkete aittir. Şirketler profil paylaşmaz.

Modül olayı `customer_profiles.profiles` modülünün `record_event` işlemiyle gönderir.
Sözleşme `customer_profiles.event` adını ve `1` sürümünü taşır.

```python
{"contract": "customer_profiles.event", "version": 1, "company": "ornek-as",
 "module": "crm.leads", "event_id": "L-1", "event_type": "lead_created",
 "occurred_at": "2026-12-01T10:00:00", "contact": "CONT-0001", "data": {}}
```

Kimlik Frappe `Contact` kaydının adıdır. Kişi verisi kopyalanmaz.
`merge_profiles` iki kişiyi yalnız aynı e-posta ya da telefon varsa birleştirir. Ad benzerliği sayılmaz.
`split_profile` yanlış birleşen kişiyi kendi profiline geri ayırır.
`erase_profile` profili ve bütün olaylarını siler.
