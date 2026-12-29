# Press TR

Keycloak sign-in and identity synchronization for Press on Frappe 16.

## Installation

Use the isolated environment in [Press development setup](../../dev/press/README.md).
The Press image builds the shared `oidc_verify` wheel from `libs/oidc_verify`.
The Bench setup installs that wheel together with `press_tr`.
The package exports `JwksUnavailable`. The login callback, logout notification and service routes require it.

Configure these site settings before starting the web process:

- `host_name` is the exact Press origin registered for the Keycloak callback.
- `keycloak_public_url` and `keycloak_realm` identify the issuer. Use
  `keycloak_internal_url` when the bench reaches Keycloak through a different address.
- `keycloak_client_id` and `keycloak_client_secret` identify the Keycloak client. Keep the secret in site configuration.
- `platform_panel_url` is where legacy Press login and signup pages redirect.
- `press_identity_sync_user` identifies a dedicated, enabled Website User without administrative roles.
- `press_metrics_user` identifies a second dedicated, enabled Website User without administrative roles.
  Prometheus reads `press_tr.api.site_setup.site_setup_metrics` as this user. Its Keycloak token must come from the
  `press-metrics` client (CC-P195). The same user reads `press_tr.api.billing.pending_payment_metrics` (CC-P352).
- `press_pending_payment_alert_minutes` (default 60) is the age from which a Pending iyzico payment is counted.
  `press_pending_payment_alert_count` (default 0) is the alert threshold: the alert fires above it (CC-P352).

Register the exact callback and logout notification addresses in the
[OpenAPI contract](../../contracts/press_tr.openapi.yaml).

## Owned identity records and events

- `PTR Identity Link` connects a verified Keycloak issuer and subject to a local Press user.
  The application keeps a digest in the link when it anonymizes the account.
- `PTR Keycloak Session` links each Keycloak session to the Press session it may revoke.
  The Press session ID is encrypted.
- `User.on_update` revokes local API credentials when a user becomes disabled.
- `on_logout` removes the current Press session's identity mappings.

## Organization mapping

Run `bench --site <site> migrate` to add the unique `Team.keycloak_org_id` field.
The same customization expresses Press v0.154.1's disabled performance-tuning default
as `0`, the value Frappe 16 accepts for a Check field.

Identity Sync must only send verified Keycloak email addresses to `ensure_team`.
Press creates a team at sign-in only if the user has no team membership.
Press assigns the first member as the owner of a new team. Single-team removal
requires an ownership transfer before removing an owner. Bulk deactivation removes
memberships and credentials while preserving the recorded team owner. A System Manager
can transfer ownership. Provisioning can add members and returns `owner_disabled: true` when the recorded owner is disabled. Re-enable a disabled Press account separately if needed.

## Operations

For Administrator recovery, run `bench --site <site> browse --user Administrator`
on the Press host. This opens an Administrator session without enabling password login.

Keep direct backend access private. Include
[`forwarded-client.conf`](../../dev/press/forwarded-client.conf) in the public proxy
location so request limits use the address seen by that proxy. If a load balancer
sits in front of Nginx, configure real-IP handling for the explicit trusted balancer
addresses first. Do not use a forwarding header from an untrusted client.

The request hook adds only documented RPC paths to Press's in-memory
`press.auth.ALLOWED_PATHS` before Press runs its own authentication hook. This
preserves native machine checks. The test suite requires Press tag `v0.154.1` so
an upgrade reopens review of the allowlist and webhook credentials.

`press_tr.ansible_bridge` lets Press's unchanged Ansible runner work on ansible-core 2.19
and later: it initialises the plugin loader and forwards playbook events to Press's own
callback through the `press_tr_bridge` stdout callback plugin. The `before_job` and
`before_request` hooks activate it. For `bench` commands that run plays directly, export
`ANSIBLE_STDOUT_CALLBACK=press_tr_bridge` and point `ANSIBLE_CALLBACK_PLUGINS` at
`press_tr/ansible_bridge/callback_plugins`. Plays with `async` tasks still fail inside Press;
see `docs/decisions/0018-press-ansible-python314.md`.

A System Manager can run `press_tr.api.maintenance.cleanup_expired_sessions` with
an authenticated POST to remove expired Press session mappings.

CC-P205: a System Manager can run `press_tr.api.billing.reconcile_payments` with an
authenticated POST. It asks iyzico about every `Pending` card payment older than
`older_than_minutes` (30 by default) and settles it as a notification would. A second paid form
of the same `conversationId` gets its own `Review` record with `duplicate_of`, gives nothing, and
every System Manager gets a Notification Log alert. No schedule runs it. A second run changes no
record.

CC-45: a System Manager can run `press_tr.api.retention.purge_expired_records`
with an authenticated POST and a `team`. It removes only that company's `PTR Retention Record`
rows that the company approved and whose `retain_until` has passed. Pending rows and rows with
`legal_hold` stay. Other companies' rows are not read.
CC-P223: the cleanup deletes permanently, so no copy stays in "Deleted Document". When it
removes a row, it also removes the company's personal records. Their types are listed in
`TEAM_PERSONAL_DOCTYPES` (`press_tr/press_identity/retention.py`). A legal hold on any row of
the company keeps every record of that company.

CC-P252: a System Manager can run `press_tr.api.disk_quota.check_disk_quota` with an
authenticated POST. It compares each site's latest `Site Usage` files (`public + private`) with
`max_storage_usage` of its `Site Plan`. A new overage opens a `PTR Disk Quota Overage` record with
its first day, and the site's team gets one `ptr_disk_quota_exceeded` e-mail. A second run sends
no second e-mail. The report lists overages older than 14 days separately. The check never
suspends a site and never changes a plan limit. No scheduled job runs it.

CC-47: a System Manager with company permission can record or sync completed deletion
outcomes for one company (`press_tr.api.deletion_history.record_deletion_outcome` and
`press_tr.api.deletion_history.sync_deletion_history`) and read the company's deletion
count history (`press_tr.api.deletion_history.get_deletion_history`). Only the operation
number, company, timestamp and deleted count are stored in `PTR Deletion History`. Record
contents are discarded, and each operation number is recorded once per company.

CC-P202: a registered billing operator with the `Press Ops Billing` role can record an
incoming bank transfer once per `(bank_account, bank_reference)` pair
(`press_tr.api.ops.record_bank_transfer`, stored in `PTR Bank Transfer`) and allocate
manual credit (`press_tr.api.ops.allocate_credit`). Both endpoints require a reason and
write the operator and reason to the record comment.

CC-P203: the same operator can move the due date of an unpaid invoice
(`press_tr.api.ops.extend_payment_due`), suspend and reopen the sites of a team through Press
`Team.suspend_sites` and `Team.unsuspend_sites` (`press_tr.api.ops.suspend_team`,
`press_tr.api.ops.unsuspend_team`) and mark an unpaid invoice as `Uncollectible`
(`press_tr.api.ops.mark_as_uncollectible`). A due date change writes only the invoice
`due_date` field and submits a Press `Payment Due Extension`. The billing role has no `submit`
right on that DocType, so only this endpoint can activate an extension. Site actions run with the
rights of the Press suspension job after the operator check. Every call needs a reason.
The operator and reason are written to the record comment. No scheduled job is added.

CC-P204: the same operator refunds a paid invoice through iyzico
(`press_tr.api.ops.refund_invoice`). The request carries an `Idempotency-Key`, and one
`PTR Iyzico Refund` record is committed per key before iyzico is called, so a repeated key never
sends a second refund. The refund uses the `paymentTransactionId` of the invoice's iyzico payment.
Full and partial refunds are allowed up to the paid amount. An accepted refund marks the invoice
"Refunded" and writes a negative "Adjustment" Balance Transaction. A declined refund changes
neither and is written to the "Error Log".

CC-P328: the same operator closes a short-paid invoice with a withholding tax certificate
(`press_tr.api.ops.settle_withholding`, or the hand-started `bench settle-withholding` command).
The bank transfer is recorded first with `record_bank_transfer`. The bank description finds the
open invoice even when letters, spaces or the text encoding differ, for example `S` for `Ş`.
The transfer amount and the certificate amount must add up to the invoice amount. Otherwise the
request is refused and the answer gives the difference. The certificate number, amount and
private file are kept in `PTR Withholding Certificate`. The transfer credit pays the invoice
through a negative "Adjustment" Balance Transaction, and the invoice turns "Paid".

CC-P349: every submitted `Balance Transaction` credit movement receives an accounting movement kind
(`advance_receipt`, `revenue_transfer`, `credit_refund`, `gift_credit`) and an accounting class read
from `Press Settings` (`ptr_advance_receipt_class`, `ptr_revenue_transfer_class`,
`ptr_credit_refund_class`, `ptr_gift_credit_class`), allowing the certified public accountant to configure account codes.
A billing operator can refund unused customer credit from the advance balance
(`press_tr.api.ops.refund_credit`) and export credit movements on separate rows
(`press_tr.api.ops.export_credit_accounting`) without connecting to external accounting software.
Credit that the seller gives for free ("Free Credits" and "Discount") is a `gift_credit`, not an
advance. `vat_amount` and `discount_amount` show the VAT and the gift discount inside a credit
payment. When the invoice is cancelled, the returned credit rows carry both with a minus sign.

A subscription invoice of a team in Türkiye always has VAT (`press_tr/invoice_tax.py`). The invoice
currency and the payment from credit do not remove it. A credit top-up has no VAT. The VAT is worked
out before credit is used, and the credit pays the total with VAT. Gift credit ("Free Credits" and
"Discount") used when the invoice is issued is a discount before VAT. An invoice in another currency
keeps the TCMB buying rate of its tax day and its lira amounts. Invoices issued before this rule do
not change. See `docs/decisions/0050-turkish-vat-currency-and-credit.md`.

Review on MariaDB 11.8 uses the default repeatable-read transaction isolation.
Membership updates reset the read snapshot before acquiring a locking Team document.
Frappe locks its child membership rows as well. The first write follows the lock.
The lock behavior does not depend on MariaDB returning snapshot error 1020.
Tests can run with `innodb_snapshot_isolation` enabled or disabled.

## Local HTTP tests

Start and migrate a disposable Press Compose project first. Use a unique Compose
project name with `dev/press/compose.sh -p <project>`. Set
`keycloak_client_id` to `press` and use a fake client secret.
Set the test issuer public URL to `http://keycloak.example.test`, its internal URL
to `http://127.0.0.1:3205`, and its realm to `platform`.
Set the site origin to HTTP for the local test and configure an enabled Website User
for service requests. Set `throttle_user_limit` to `300` on this disposable site to allow repeated test runs.
Set `PRESS_TEST_PANEL_URL` to the site's `platform_panel_url`. Set
`PRESS_TEST_COMPOSE_PROJECT` to the project name. If the project runs on the
default Colima profile, set `FS_COLIMA_PROFILE=default`.

Run the Press TR suite from the repository root. The runner selects the project's
running `web` service. It starts and stops a temporary Bench web process.
Use an unused container port for `PRESS_TEST_PORT` (default `3363`).
The suite creates fictional users, teams and sessions.
`bench run-tests --app press_tr` does not discover this HTTP suite.

```sh
PRESS_TEST_COMPOSE_PROJECT=press-test PRESS_TEST_PANEL_URL=https://panel.example.test/ \
  sh apps/press_tr/tests/run.sh
```

## License

AGPL-3.0. See [license.txt](license.txt).

### Müşteri oturumunda açık uçlar

Press müşteri oturumunda `frappe.auth.get_logged_user` ucu 401 döner. Aynı oturumda `press.api.account.me` ucu 200 döner. Bu ret Press'in kendi korumasıdır. Press TR bu davranışı değiştirmez. Testler oturumu `press.api.account.me` ile denetler.

### Hesabı anonim yapma

Identity Sync, silme uç noktasını servis belirteciyle çağırır.
Press, Identity Sync yanıtını varsayılan olarak 45 saniye bekler.
`press_deletion_request_timeout` site ayarı bu süreyi saniye olarak değiştirir.
Bu ayar ondalıklı sayı kabul eder. Değer 0'dan büyük ve en çok 90 olmalıdır.
Geçersiz ayar isteği durdurur. Press günlüğe bir uyarı yazar.
Süreyi Identity Sync'in anonim yapma bekleme süresinden uzun tutun.
Press bağlantı için en çok 10 saniye bekler. Bağlantı kurulamazsa sayfa hata gösterir.
Yanıtı okuma süresi dolarsa sayfa silme işleminin sürdüğünü gösterir.
Identity Sync sonucu `unknown` olarak bildirirse sayfa aynı durumu gösterir.
Oturum açıkken sayfayı yenileyerek Press'in son bildiği durumu görün.
Press bu bilgiyi aynı oturumda beş dakika saklar.
İsteğin gönderilmesi, silmenin tamamlandığını göstermez.
Tekrar gönderim aynı hesap için yeni bir silme işi açmaz.
Silme kaydı, Keycloak kimliği yerine gizli anahtarla üretilen bir özet tutar.
`press_anonymization_hmac_key` için sabit bir site sırrı kullanın.
Bu ayar yoksa Press, Frappe'nin `encryption_key` değerini kullanır.
Silme kayıtları durduğu sürece kullanılan anahtarı değiştirmeyin.

Müşteri `/account-deletion` sayfasında hesap silme isteği verir.
Press, Identity Sync'in iç adresini `identity_sync_url` ayarından okur.
`press_service_client_secret` değerini site ayarındaki sır olarak saklayın.
Keycloak'ta `press-service` istemcisine `aud-identity-sync` kapsamını verin.
Press yalnız yeniden doğrulanan tarayıcı oturumundan silme isteği gönderir.

### G-4 panel settings

From the bench directory, run the command for the intended site:

```sh
bench --site <site> execute press_tr.panel_settings.apply
```

The command applies the fixed settings in `press_tr/panel_settings.json`. To
fill the optional fields, keep a JSON object outside the repository in a
file readable only by the operator. Set only fields marked `null` in the
template. Use JSON numbers for `enable_site_pooling` and
`tls_renewal_queue_size`. Use strings for the other fields, including
`rsa_key_size`. Omitted and `null` fields keep their stored values.

```sh
bench --site <site> execute press_tr.panel_settings.apply --kwargs '{"private_settings_path": "/path/to/private-panel-settings.json"}'
```

The command prints `true` after saving changes. It prints nothing when
the values already match. Run the unit tests from the repository root:

```sh
python3.14 -B -m unittest discover -s deploy/tests -p test_panel_settings.py
```
