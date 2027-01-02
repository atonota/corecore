# Module and field contracts

This is the source text of the SDK documentation in British English (`en-GB`). The Turkish copy is [README.tr.md](README.tr.md). To build your first module, follow [GETTING_STARTED.md](GETTING_STARTED.md). Endpoint changes are listed in [docs/api-changelog.md](../../../../docs/api-changelog.md). Both files keep the same headings in the same order. When you add a section here, add it to the Turkish copy too. `python -m platform_core.sdk.doc_headings` names every section that is missing in Turkish.

Corecore is made of modules that can run in one process inside Frappe. Each module owns its data and its actions. Calls between modules go through explicitly declared actions. A module never changes the records of another application directly.

<!-- section: enable-module -->
## Enabling and disabling a module

The `hooks.py` file of an installed example application can provide the following declaration.

```python
sdk_modules = [{"name": "notes", "version": "1.0.0", "actions": ["list"]}]
```

Add the technical name of the application to the `sdk_enabled_apps` list in the site configuration. On every request the server collects the entries for that site only with `Registry.current()`. `catalog()` lists the installed and enabled modules. A version has three numbers. Entries without a version and duplicate entries are rejected. `resolve("demo.notes", "list", permitted)` takes a server function that checks the user's permission. It returns only the action definition. The code that carries out the action checks document permissions separately. Removing the application from the list disables its entry on the next request. Its data is not deleted.

<!-- section: capability-provider -->
## Choosing a provider for a capability

A feature sometimes needs an action of another application. The application that offers this action is called a provider. A provider does not declare itself with a new entry. The existing `sdk_modules` declaration is enough. It states the module version and the actions it offers.

A feature asks for a provider like this:

```python
from platform_core.sdk.capabilities import provider_for

choice = provider_for("sign_document", ">=1.2.0,<2.0.0")
```

The server looks only at the `Registry.current()` entries. So only applications that are installed and enabled on the site count. The provider must offer the action and its version must match the range. A range is made of comma-separated conditions. Conditions use `>=`, `>`, `<=`, `<`, `==` and `!=`. An empty or invalid range raises `ValueError`.

If exactly one provider matches, it is chosen. If several providers match, the company's site setting decides:

```json
"sdk_providers": {"sign_document": "acme_sign.signer"}
```

If no provider can be chosen, the feature stays disabled. The result has `available` set to `false`. The `reason` field gives the cause:

- `no_provider`: no enabled module offers the action.
- `no_compatible_version`: a module offers the action, but its version does not match the range.
- `provider_not_chosen`: several providers match and there is no site setting.
- `chosen_provider_unavailable`: the provider in the site setting is disabled or does not match.

The server never switches to another provider silently. `choice.require()` raises `ProviderUnavailableError` for a disabled feature. The choice only finds the module. Before the action runs, `Registry.check_permission(choice.module, action)` checks the user's permission again. The core depends on no provider application.

To test, run `python3.14 -B -m unittest platform_core.tests.test_cc_p664` in apps/platform_core.

<!-- section: required-capabilities -->
### Capabilities a module requires

A module lists the actions it cannot work without in the `app_module_required_capabilities` hook:

```python
app_module_required_capabilities = {"sign_document": ">=1.2.0,<2.0.0"}
```

Before the site enables the module, it chooses a provider for each action with `provider_for`. If any action has no provider, the module stays disabled. The response is 422 with `ModuleCapabilityError`. `module_capability_error.missing` gives the names of the missing capabilities. A module without this hook is enabled without a provider. Optional capabilities are not listed in this hook. Frappe `required_apps` is only an installation requirement.

To test, run `python3.14 -B -m unittest platform_core.tests.test_mod_04`.

<!-- section: sdk-version -->
## SDK version and the range a module asks for

The SDK has its own version number. The number is in the `platform_core.sdk.SDK_VERSION` constant. The current version is `1.0.0`. A change that can break an older module increases the major number.

A module writes the SDK range it supports in its own `pyproject.toml` file:

```toml
[tool.platform_core]
sdk = ">=1.0.0,<2.0.0"
```

Installation checks this range in the `before_app_install` hook. The check runs straight after the Frappe version check. Frappe calls this hook before it adds module records and before the DocType sync. If the range does not include this SDK version, installation stops with `IncompatibleSdkError`. No module record is written to the site. An invalid or empty range is rejected too.

<!-- section: legacy-range -->
### Transition rule for older modules without a range

- A module without a `[tool.platform_core]` table or an `sdk` key is treated as asking for `>=1.0.0,<2.0.0`.
- Such a module still installs on SDK 1 versions.
- When SDK 2.0.0 is released, a module without a range no longer installs.
- The owner of an older module must write the range in `pyproject.toml` before SDK 2.
- The `frappe` and `platform_core` applications skip this check.

<!-- section: module-actions -->
## Public actions of a module

A module groups its actions in a class. The class inherits from `platform_core.sdk.Module`. Public actions are listed in the class's `actions` tuple. Example:

```python
class Notes(Module):
	actions = ("list_notes",)

	def permitted(self, action):
		return frappe.has_permission("Note", "read")

	def list_notes(self):
		return frappe.get_list("Note", fields=["name"])
```

The hook entry carries the class path in the `module_class` key. Example: `{"name": "notes", "version": "1.0.0", "actions": ["list_notes"], "module_class": "demo.notes.Notes"}`. The class path must start with the application's own name.

A signed-in user calls the `platform_core.api.app_modules.call_action` endpoint with POST. The body looks like `{"module": "demo.notes", "action": "list_notes"}`. The server runs the action only when two conditions hold. First, the action must be both in the hook entry and in the class's `actions` tuple. Second, the class's `permitted` method must allow it. The default `permitted` answer is a refusal.

Methods that start with an underscore are never called. Methods that are not listed and methods of the base class are not called either. For example, if `clear` is not listed, the call gets a 403 error.

<!-- section: module-check -->
## Checking a module with one command

Check your module with this command before you open a PR: `python -m platform_core.sdk.module_check <app>`.
The command checks the declaration, the version, permissions, company separation, disabling and translations.
Each error tells you in one sentence what to do. If there is an error, the command exits with code 1.
The module class receives the test context through the `for_check(context)` class method.
The context offers `has_permission(action)`, `company` and `records()`, which returns the records of two companies.
For an action that needs arguments, write a `check_arguments` dictionary.
The network is closed while the command runs. Real providers are not called and the report shows `not_run`.
To test, run `python3.14 -B -m unittest platform_core.tests.test_cc_p414` in apps/platform_core.

<!-- section: field-suggestion -->
## Field suggestion

`schema(doc)` classifies the fields of a document that the server has read. Fields that are explicitly allowed are defined in the site configuration, for example with `"sdk_ai_fields": {"Example": ["title"]}`. Hidden, personal or forbidden fields never enter the schema. The default for other fields is manual entry. The definition contains no field values.

`preview(doc, {"field": "title", "text": "İstanbul"}, expected_version)` only suggests text. The interface shows the result as plain text. If the user picks the change, the existing suggestion and approval flow must read the document again and check permission, version and field constraints again. This code calls no model, writes no record and opens no new endpoint.

<!-- section: child-table-cell -->
## Suggestion for a child table cell

`suggest_cell_reference(doc, "lines", row_name, "item")` suggests a record for a child table cell. Three values fix the cell: the table field, the row's `name` and the field name. The row position (`idx`) is not used to find the cell.

The site configuration opens the cell explicitly. For example, write `"sdk_ai_fields": {"Example": ["lines.item"]}`. A cell outside the list is closed to suggestions.

After the model answers, the server looks up the row by name again. If the rows move, the suggestion stays on the same row. The `idx` in the response shows the row's current position. If the row is deleted, the function raises `LookupError`. So the suggestion never moves to another row.

`preview(doc, {"table": "lines", "row": row_name, "field": "item", "record": record_id}, expected_version)` shows the suggestion with the same rules. Neither function changes the record.

To test, run `python3.14 -B -m unittest platform_core.sdk.test_sdk` in apps/platform_core.

<!-- section: genui -->
## Generating an interface from fields

`platform_core.sdk.genui.components(doc)` returns a list of the allowed fields, ready for manual entry. If there is a model response, pass it as the second argument, for example `[{"field":"title","type":"text"}]`. The model may only choose fields that are open to suggestions. A single undefined, duplicate or unauthorised field invalidates the whole response. Record values are never added to the components. This function calls no model and does not change the record.

`platform_core.sdk.genui.generate(doc, provider)` gives the model adapter only the names of fields that are open to suggestions. The adapter applies the time limit and raises `TimeoutError` when it runs out. In that case the fields for manual entry are returned. If no field can be sent, the adapter is not called. When a response arrives, the server checks permissions again.

<!-- section: selective-approval -->
## Selective approval for several fields

A model can suggest changes for several fields. The user approves these changes one by one.

1. The server calls `platform_core.ai.fields.offer_field_changes(doc, {"title": "New name", "priority": "High"})`.
2. The call separates each change by field name. Each change waits in the "pending" state.
3. The user picks some fields. The server calls `decide_field_changes(doc, offer, accepted=["priority"])`.
4. The server writes only the chosen field to the record. Fields that were not chosen stay "pending".

The user can reject every field. In that case every field goes into the `rejected` list. The server sends no update request to the record at all.

The server checks permission and the field rule again for every decision. If the record changed after the offer, the decision is rejected. An offer alone never changes the record. Field values are not written to the log.

<!-- section: storage-quota -->
## Storage quota

`StorageQuota` protects the storage limit of a site. Product code calls `upload(size, write)` for every file. The limit and the size are whole units.

1. The service reserves the size before writing.
2. Reservation and the limit check happen in one step.
3. If the write succeeds, the reserved space counts as used.
4. If the write fails, the service releases the reserved space.

For example, the limit is ten units. A six-unit upload has not finished yet. A second six-unit upload that arrives at the same time is rejected. The service then raises `StorageQuotaExceededError`.

The default counter lives in the site's Redis cache. All server processes of the site share this counter. Tests pass a `MemoryUsage` counter to the constructor.

<!-- section: file-suggestion -->
## Field value suggestion from a file

`suggest_from_file(doc, "end_date", file_name)` suggests one field value from a file the user can read. The field must be editable and must be in the `sdk_ai_fields` list. The field type must be text, number or date.

The server asks Frappe whether the user may read the file. Frappe grants permission based on the file owner, sharing and the record the file is attached to. A file whose sharing was removed has no permission. In that case the file is not read and the extractor does not run.

An installed application provides the extractor. The application writes the extractor path in the `ai_file_extractors` hook. The site chooses one of these paths with the `ai_file_extractor` setting. An extractor that is not in the list does not run.

You can state the expected language and writing direction of the document separately. For example, use this call for an Arabic document.

```python
suggest_from_file(doc, "end_date", file_name, expected_language="ar", writing_direction="rtl")
```

The extractor reads the language from the `request.expected_language` field. Use a language tag such as `ar` or `tr-TR`. The extractor reads the direction from the `request.writing_direction` field. `ltr` means left to right, `rtl` right to left and `vertical` vertical writing. Fields you do not state reach the extractor as `None`.

Besides `value` and `page`, the extractor can return the `seal_detected` field. The extractor returns `true` if it finds a seal or stamp, and `false` if it does not. The server adds this information to the suggestion only. It does not change the record. The server drops invalid seal values and any other extra fields. If the value does not fit the field type, the suggestion is empty. For example, a date must look like `2026-11-13`.

The response looks like `{"type": "file-suggestion", "field": "end_date", "suggestions": [{"value": "2026-11-13", "source": {"file": "...", "page": 2}}]}`. The server checks permissions again before it responds. This code does not change the record and does not write the file content to the log. If the user approves the suggestion, the existing suggestion flow writes the record.

<!-- section: confidence-threshold -->
## Sorting extractions by confidence threshold

`extract_field(doc, fieldname, source_text)` compares a model extraction for an allowed field with the field's minimum confidence threshold. The threshold comes from the `ai_field_confidence_thresholds` site setting, from the field's `ai_min_confidence` definition or from the default limit of eighty per cent.

If the confidence score equals or exceeds the threshold, the extraction is offered for review in the `suggested` key with the `ready_for_review` state. If the score is below the threshold, the extraction is set aside in the `review_candidate` field with the `needs_review` and `low_confidence` labels. If the score is missing or invalid, no definite result label is shown and the response is set aside for review with the `unverified` label. The function does not change the record and does not write the raw text to the log.

<!-- section: job-site-context -->
## Site context in a background job

A background job runs in a separate process after the user's request. A module queues such a job with `platform_core.sdk.jobs.enqueue("demo.notes.rebuild", note="A")`. The server takes the site from the Frappe context of the open request. Calling code cannot pass the site name as an argument. The names `site`, `job_site`, `job_method`, `job_kwargs`, `job_language` and `job_user` are rejected.

The worker process calls `platform_core.sdk.jobs.run_site_job`. This method runs the job only on its own site. If no site is open in the worker, the method opens it. When the job finishes or fails, it closes the site. So the next job in the same process never sees the context of the previous site.

A job without a site does not run and raises `MissingSiteError`. If another site is open in the worker, the job does not run either and raises `SiteMismatchError`. If `enqueue` is called without an open request, the job is not queued.

The job runs as the user of the session that queued it (TEN-05). `enqueue` takes the user from the session of the open request. A worker that opens the site itself signs in as this user. If there is no user, the job runs as `Guest`. The job never receives the `Administrator` permission that follows `frappe.connect`. So permission checks in the job use the role of the user who queued it.

To test, run `python3.14 -B -m unittest platform_core.tests.test_cc_185 platform_core.tests.test_ten_05` in apps/platform_core.

<!-- section: job-language -->
## Language in background jobs and event notifications

`platform_core.sdk.jobs.enqueue` adds the language of the open request (`frappe.local.lang`) to the job. `run_site_job` runs the job in this language. `frappe._()` calls in the job produce text in the session language.

When the job finishes or fails, the language returns to its old value. The next job on the same worker never sees the language of the previous job.

A notification message to a recipient does not use the language of the user who queued it. The message chooses the recipient's language with `platform_core.notification_email.choose_locale`. If the recipient has no language, the tenant language is chosen, then `en-GB`.

`WebhookSender` and `EventPublisher` add a `Content-Language` header to every HTTP request. The header value is chosen with the `choose_locale` rule. The `type`, `code`, `status` and `data` codes in the event body are not translated. These machine codes stay in English. `EventPayload` translates only the human text in the `message` field into the target language.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p305`.

<!-- section: event-transaction -->
## Event notification and the database transaction

`platform_core.sdk.webhooks.publish_event` does not send the notification straight away. It adds the delivery job to Frappe's `frappe.db.after_commit` list. The job is queued when the open transaction commits.

If the transaction is rolled back (`frappe.db.rollback()`), Frappe empties this list. In that case the job is not queued and no request reaches the recipient. Rolling back to a savepoint does not empty the list. In that case the outer transaction decides.

If the recipient returns a temporary error after the commit, the next attempt goes with the same `webhook-id`. The recipient accepts the notification once. There is no separate message broker.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p665`.

<!-- section: single-runner -->
## Giving a scheduled job to a single runner

Frappe can start the same scheduled job on several runners. The job then runs twice. `platform_core.sdk.scheduled.single_runner` prevents this. An add-on application wraps its function like this:

```python
from platform_core.sdk.scheduled import single_runner

@single_runner(period_seconds=86400, lease_seconds=900)
def update_rate():
	...
```

1. Before the job, the runner tries to take a lock for that period in Redis.
2. The runner that takes the lock runs the job. Any other runner skips the job and returns `None`.
3. If the job succeeds, a "done" mark stays until the end of the period. A late runner still skips the job.
4. If the job fails, the lock is released at once. Another runner may retry in the same period.
5. If the runner stops half-way, the lock expires by itself after `lease_seconds`. The lock never outlives the end of the period.

Periods start by UTC time. A daily period starts at 00:00 UTC. The lock key carries the site prefix, so each company's site stays separate. This module adds no `scheduler_events` entry. The add-on application adds the entry under its own rules.

To test, run `python3.14 -B -m unittest platform_core.tests.test_cc_186` in apps/platform_core.

<!-- section: organization-package -->
## Organisation hand-over package

The hand-over package collects the records and attachments of an organisation in one ZIP file. Each organisation has its own site.

1. A system manager calls the `platform_core.api.collection.organization_package` endpoint with POST.
2. The body looks like `{"organization": "org-a"}`.
3. The server compares this value with the site's `keycloak_organization_id` setting.
4. If the values differ, the server returns a 403 error. The error message contains no organisation name.
5. If the values match, the server sends the package in the response.

The package contains every record of the enabled modules. Files that belong to these records and are stored on the site are included too. No file of another site is ever read. A file with the same name in another organisation is never included.

The `manifest.json` file is the content list of the package. It gives the number of records and files for each DocType. It also gives each file's size and SHA-256 digest. A digest is a short fingerprint that shows the file has not changed.

The package is either complete or not sent at all. The server reads records and files with the caller's permissions. If the caller cannot see a record or file, the server returns a 403 error. Child table rows enter the package only together with their parent record.

If a file cannot be read, the server returns a 417 error. The same error is returned when the attachments exceed 256 MiB in total. In both cases nothing is sent.

The server creates no download link. It creates no new `File` record either. Internal backups and externally linked files are not included.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_29`.

<!-- section: homoglyph -->
## Look-alike text

`platform_core.sdk.homoglyph.skeleton(text)` returns the skeleton of a text. A skeleton is a shared key for texts that look alike. The rule comes from Unicode UTS #39. For example, “pаypal” written with the Cyrillic “а” gets the same skeleton as the Latin “paypal”.

`mixed_script_words(text)` returns mixed words. In these words a Latin letter appears together with a Cyrillic or Greek letter. Turkish letters count as Latin. So “Ayşe Işık” is not mixed.

The data is in `sdk/data/confusables.txt`. The licence and version decision is in `docs/decisions/0033-uts39-confusables.md`.

The identity module uses these two functions for person names. A mixed name gets a 400 response. A name that looks like another user's name is saved. In that case the response carries the `similar_name` warning.

<!-- section: quantity -->
## Storing a measured value with its unit

`platform_core.sdk.quantity.Quantity` stores a measured value. For example, write `Quantity(Decimal("1"), "mile")`.

The record carries four values:

- `entered_value` holds the entered value. In the example the value is 1.
- `entered_unit` holds the entered unit. In the example the unit is the mile.
- `base_unit` holds the base unit. For length the base unit is the metre.
- `base_value` holds the value in the base unit. In the example the value is 1609.344.

Values are of type `Decimal`. The code rejects a `float` value with `ValueError`.

Conversion factors live in one table. The table is the `contracts/units.json` file. The application reads its `config/units.json` copy. If the two files differ, the test fails.

`value_in("metre")` gives the value in another unit. The stored entered value does not change. If the result does not divide exactly, the system rounds it to 6 digits.

`QuantityDisplay().for_user(quantity, user)` shows the value in the user's unit. The system chooses the unit from the user's measurement system. Some countries have a mixed unit profile. For example, in the United Kingdom distance is in miles and weight in kilograms.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p263`.

<!-- section: formula -->
## User formula

A user writes a formula in their own language. The SDK stores the formula as a language-independent syntax tree. The syntax tree describes the parts of the formula as JSON objects.

- `platform_core.sdk.formula.parse_formula("=TOPLA(A1; 1,5)", "tr")` reads the formula. The result is a JSON tree.
- The tree carries the English name of the function. For example, `TOPLA` becomes `SUM` in the tree.
- Numbers in the tree use a decimal point. For example, `1,5` becomes `"1.5"` in the tree.
- `render_formula(tree, "en")` draws the same tree in English. The result is `=SUM(A1, 1.5)`.
- `render_formula(tree, "tr")` draws the tree in Turkish. The result is `=TOPLA(A1; 1,5)`.

Separators and function names are in the `config/formula_functions.json` table. In Turkish the argument separator is a semicolon. In Turkish the decimal mark is a comma. The table carries every open language in `contracts/locales.json`. The table also keeps the names of closed languages. When you add a new function, write a name for every language in the table.

The parser never runs Python code. A function name that is not in the table raises `FormulaError`. For example, a formula that contains `__import__` is rejected. A stored tree is checked again before it is drawn. So a tree that was broken by hand is rejected too.

This module does not calculate the formula. The calculation engine that applies formulas to records is separate work.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p284`.


<!-- section: counterparty-document -->
## Document for an external recipient

An external recipient is a person without a user on the site. For example, a customer who receives a quotation is an external recipient. The server cannot read an external recipient's language from a user record. So the calling code passes a `CounterpartyProfile` object. This object carries the recipient's email address, language tag and region. Example: `CounterpartyProfile(email="purchasing@example.test", language="de-DE", region="DE")`.

`CounterpartyDocumentService().render_quote(quote, recipient)` produces the quotation in the recipient's language. The sender's language never enters the document. If the recipient's language is unknown, the document is produced in the tenant language. The tenant language is the language in the site's `System Settings`. In that case the `warnings` field of the response carries a warning. The same rule applies when there is no document text for the recipient's language.

If `mode="bilingual"` is chosen, the document is produced in two languages. Each line is written in two columns. One column is in the tenant language and the other in the recipient's language. A site setting decides the column order. Example: `"counterparty_document": {"column_order": "counterparty_first", "legal_language": "tr"}`. The default order is `tenant_first`. This value puts the tenant language first.

Each column states clearly which language of the document is legally binding. The `legal_language` setting decides this language. If the setting is empty, the tenant language is binding in a bilingual document. In a single-language document the document's own language is binding.

This code sends no email and adds no e-signature. Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p281`.


<!-- section: locale-providers -->
## Country-specific providers

Some services change by country. For example, a different courier works in each country. The provider registry chooses the service that fits the company's data region. The code is in the `platform_core.sdk.locale_providers` module.

The registry holds nine kinds: `e_signature`, `shipping`, `accounting`, `messaging`, `national_identity`, `maps`, `payment`, `tax` and `e_invoice`. Each kind has a base class. For example, a messaging provider inherits from `MessagingProvider` and implements the `send` method.

An application registers its provider in its own `hooks.py` file with the `locale_providers` hook:

```python
locale_providers = [
	{"kind": "messaging", "name": "acme_tr_sms", "regions": ["TR"], "provider": "acme.sms.TrSms"},
	{"kind": "messaging", "name": "acme_any_sms", "regions": [], "provider": "acme.sms.AnySms", "fallback": True},
]
```

Each line holds the provider's kind, name and valid regions. A region is a two-letter country code. For example, write `TR` for Türkiye. The `fallback` value marks the fallback provider.

The site's own configuration holds the company's data region in the `tenant_data_region` setting. For example, write `"tenant_data_region": "TR"`. For a `provider_for("messaging")` call the server chooses the provider in this order:

1. The server chooses the provider whose region matches the site's region.
2. If no provider matches, the server chooses the fallback provider of that kind.
3. If there is no fallback either, the server raises `ProviderNotFoundError`. The server never switches to another provider silently.

Two providers of one kind cannot take the same region. A kind has at most one fallback. So the choice never depends on the order in which applications were installed. A line that breaks the rules raises an error.

A module calculates tax with `platform_core.sdk.tax.calculate_tax`. The module sends the lines of the document. The result carries the tax of each line and the total. The result follows the `contracts/tax_result.openapi.json` contract. The `TaxProvider` provider holds the tax rules. The SDK holds no tax rate. If the country has no rule, the line becomes “could not be calculated”. The server never writes zero tax to this line.

A module sends an e-invoice with the `e_invoice` kind (CC-P420). The provider inherits from the `EInvoiceProvider` class. A new country arrives only through an add-on. The core does not change.

- `send_invoice` sends the invoice and gives the tracking number (`tracking_id`). The same `invoice_key` never creates a second document. The response returns the first document with the `replayed` mark.
- `invoice_status` reads the status. `download_invoice` downloads the document.
- Cancellation and return differ in each country. The module first asks with `supports("cancel")` or `supports("return")`. An unsupported action raises `UnsupportedActionError` and never reaches the provider.

`platform_core.sdk.fake_providers` contains a fake provider for each kind. A fake provider sends no request outside. It writes calls to the `calls` list and returns a fixed response. Fake providers are only for tests and trial sites. No application registers them in production.

To test, run `python3.14 -B -m unittest platform_core.tests.test_cc_p274` in apps/platform_core.

<!-- section: module-payment -->
### Module payment

The `payment` kind lets a module take payment from its own customer (CC-P419). The code is in the `platform_core.sdk.payments` module. The provider inherits from the `PaymentProvider` class.

The module calls three functions:

- `start_payment` starts the payment. The response carries the `payment_url` address. The payer enters their card on this page of the provider.
- `payment_status` reads the payment status from the provider.
- `refund_payment` refunds part or all of the payment.

The rules are:

- The region rule above chooses the provider. If there is no provider for the region, `ProviderNotFoundError` is returned. In that case no record is written.
- Card data never reaches the module or the SDK. If the request has a card field or a card number, `CardDataError` is returned. Only known fields are taken from the provider's response.
- `idempotency_key` is a lower-case UUID 4 value. The same module and key open a single "PLT Module Payment" record. If the same request arrives twice, the server returns the same payment and does not call the provider. If the same key arrives with other content, `IdempotencyKeyReusedError` is returned.
- The provider that opened a payment is used until the payment ends. If the region chooses another provider, `PaymentProviderChangedError` is returned.
- A module reads and refunds only its own payment. The refunds in total cannot exceed the payment amount.

`fake_providers.FakePayment` is the fake payment provider. It sends no request outside. `press_tr.iyzico` collects Corecore's own invoices. This code does not touch it.

To test, run `python3.14 -B -m unittest platform_core.tests.test_cc_p419` in apps/platform_core.


<!-- section: backup-key -->
## Backup encryption key and algorithm

`platform_core.sdk.key_provider` encrypts and decrypts backups. `encrypt_backup_bytes(data)` encrypts a backup. `decrypt_backup_bytes(encrypted_backup)` decrypts a backup. Both functions take the key from a key provider. A key provider is the code that supplies the key. The provider inherits from the `KeyProvider` class.

The site manager writes the choice in the site's own `site_config.json` file. These settings are not read from `common_site_config.json`:

- `backup_key_provider` is the name of the provider. Without the setting the `site` provider is used.
- `backup_encryption_algorithm` is the name of the algorithm. Without the setting `aes-256-gcm` is used.
- `tenant_data_region` is the company's data region. For example, write `"tr"`.

The default `site` provider uses the current key. This key is the `backup_encryption_key` value in the site's own file. So older backups open with the same key. If the key is also in `common_site_config.json`, the provider is rejected.

The algorithm is chosen from an allow list. The list starts with the FIPS-approved `aes-256-gcm`. If an algorithm outside the list is requested, the function raises `AlgorithmNotAllowedError`.

A company connects its own key vault with an add-on application. The application writes this line in `hooks.py`:

```python
backup_key_providers = {"company_vault": "company_app.backup_keys.vault_provider"}
```

The site setting looks like `{"name": "company_vault", "key_ref": "kms/backups"}`. The factory function takes this setting and returns a `VaultKeyProvider`. The key is requested from the vault for every operation. The key is never written to any file.

The vault's region must be the same as `tenant_data_region`. If the region differs, the provider is rejected. If the site region is not set, the vault is rejected too.

Each encrypted output carries four values: format, algorithm, provider and key id. The key id does not reveal the key. If the vault rotates the key, a new backup gets a new id. If a backup is opened with another key, the function raises `BackupKeyMismatchError`.

To test, run `python3.14 -B -m unittest platform_core.tests.test_cc_p279` in the `apps/platform_core` folder. The test needs the `cryptography` package. Frappe installs this package.


<!-- section: name-match -->
## Cross-script name matching and ICAO MRZ

`platform_core.sdk.NameMatchKey` is the search key contract that matches person names across scripts. `IcaoNameMatchKey` is the built-in handler and takes its dependencies through its constructor.

1. The built-in handler applies the ICAO Doc 9303 transliteration for Latin, Cyrillic and Greek letters. For example, `mrz("ÇAĞLA")` returns `"CAGLA"` and `mrz("Иван")` returns `"IVAN"`.
2. The tenant's name variation dictionary is read from the `name_variation_dictionary` site setting. For example, when the dictionary defines `"Mohammed"` and `"Muhammad"` as equal, `key("Mohammed")` and `key("Muhammad")` produce the same search key.
3. Arabic, Hebrew and Chinese transliteration sits behind the `ScriptTransliterationProvider` interface. An installed application writes the provider path in the `name_transliteration_providers` hook. The site chooses one of these paths with the `name_transliteration_provider` setting. Without a provider the system does not guess and raises `MissingTransliterationProviderError`.
4. `NamePhoneticIndex` provides a cross-script index search through the search key and the `phonetic_key` phonetic skeleton.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p283`.


<!-- section: codes -->
## Barcode, payment QR code and label printer

`platform_core.sdk.codes.CodeEncoders` is an encoder registry. An encoder produces the text of one code from data. `CodeEncoders.default()` comes with three ready encoders:

- `gs1` adds the GS1 check digit to a number. For example, the result for `{"digits": "629104150021"}` is `6291041500213`.
- `epc_qr` produces the text of the European payment QR code. The text starts with the `BCD` line. The amount is given in euros as a `Decimal`.
- `zatca_tlv` produces the data of the Saudi Arabian e-invoice QR code. Five fields are written in order and encoded with Base64.

`encode("gs1", data)` returns an `EncodedCode`. The result carries the code type, the drawing format and the text. Invalid data gets `ValueError`. For example, an IBAN with a wrong check digit is rejected. A `float` amount is rejected too.

An installed application adds a new provider. Examples are the TR Karekod and Swiss QR-bill providers. The application writes the class path in the `sdk_code_encoders` hook. The class inherits from `CodeEncoder`. The class path must start with the application's own name. `CodeEncoders.current()` loads only the providers of applications that are installed and enabled on the site. A provider cannot replace a ready encoder.

`ZplLabelPrinter` draws a label in the ZPL language. ZPL is the command language of label printers. Each label starts with the `^CI28` command. This command makes the printer select the UTF-8 code page. So Turkish letters such as "ş" and "İ" print correctly. Label text is written with hexadecimal escape codes. So the text cannot add new commands to the printer.

A printer device inherits from the `LabelPrinter` class. An installed application provides the real device. Tests use `MemoryLabelPrinter`. This fake printer keeps the data sent and the code page. This module connects to no printer, bank or payment system.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p285`.


<!-- section: message-format -->
## Plural, gender and list messages

`platform_core.sdk.message_format.format_message(message, values, language_tag)` writes a server message for a language. The message uses ICU MessageFormat 1.0. ICU is a common format that writes the options of a message in braces.

This call writes "5 records": `format_message("{count, plural, one {# record} other {# records}}", {"count": 5}, "en")`.

The function reads these structures:

- `plural` chooses a form by number. The rules carry the six CLDR categories: `zero`, `one`, `two`, `few`, `many`, `other`. CLDR is the shared rule database of languages.
- `selectordinal` chooses a form by ordinal number. For example, English writes "2nd" for 2.
- `select` chooses a form by key. For example, a sentence is chosen by the person's gender.
- If the value is a list, it is written in the language's list format. A Turkish example: "Ali, Ayşe ve Can".

Each `plural`, `selectordinal` and `select` structure must carry an `other` branch. Without it the function raises `MessageFormatError`.

If the person's gender is unknown, the `select` structure writes the `other` branch. If an organisation wants gender-neutral language, write `"gender_neutral_language": true` in the site setting. Then every `select` structure in notifications writes the `other` branch.

Do not join two translated parts with `+`. Word order can change in another language. Write one complete message. `dev/check_translations.py` finds such joins.

Plural and list rules come from the Babel package. Frappe 16 installs this package.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p259`.


<!-- section: grapheme -->
## Length and truncation by grapheme

A grapheme (grapheme cluster) is a unit that appears on screen as one letter or one symbol. A grapheme can consist of several Unicode code points. For example, the `👩‍👩‍👧` emoji is five code points but one grapheme. An `e` with a combining accent is two code points but one grapheme.

`platform_core.sdk.grapheme_length(text)` returns the number of graphemes in a text. `platform_core.sdk.grapheme_truncate(text, limit)` shortens a text to the given number of graphemes. The cut never falls in the middle of an emoji or a letter. Both functions apply the Unicode UAX #29 grapheme boundary rules. For object-oriented use, the `GraphemeSegmenter` class is passed to services through their constructor.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p257`.


<!-- section: idn -->
## Internationalised domain names and email

The `platform_core.sdk.idn` module converts domain names with the IDNA2008 rule (CC-P278).

- The result of `to_ascii_domain("şirket.com.tr")` is `xn--irket-idb.com.tr`. Store this form.
- The result of `to_unicode_domain("xn--fa-hia.de")` is `faß.de`. Show this form to the user.
- `parse_email` checks an address. If the address is in the `şirket.com.tr` domain, the domain in the `address` field is `xn--irket-idb.com.tr`.

Some addresses have non-English letters before the @ sign. For these addresses the `smtputf8` field is `True`. These addresses need SMTPUTF8 support from the mail server.

`smtp_mail_options` checks the server before sending. If the server does not support SMTPUTF8, the function raises `SmtpUtf8NotSupportedError`. Sending stops with this error.

<!-- section: business-documents -->
## Sales and purchase records

A module asks for customer, supplier, quotation, order, invoice and payment records through an explicit contract (CC-P379). The contract is in the `platform_core.sdk.business_documents` module. The core does not know any business application. The ERPNext connection is in the separate `erpnext_bridge` application.

A module calls the service like this:

```python
from platform_core.sdk.business_documents import current_business_documents

receipt = current_business_documents().create_draft(
	"sales_invoice",
	operation_key,
	{"customer": "Demo AS", "items": [{"item_code": "SERVICE-001", "qty": "1", "rate": "100.00"}]},
	module="sales_desk",
)
```

- The record kinds are `customer`, `supplier`, `quotation`, `sales_order`, `purchase_order`, `sales_invoice`, `purchase_invoice` and `payment`.
- The required and optional fields of each kind are in `KIND_FIELDS`. A field outside the contract is rejected.
- Amounts and quantities are written as text. For example, write `"1250.50"`. Dates use the ISO format.
- Each request carries an operation key. The key is a lower-case UUID 4 value. A module creates the key once for each user operation.
- If the same key arrives again with the same values, no second record is opened. The name of the first record returns with `replayed=True`.
- If the same key arrives with other values, `OperationKeyReusedError` is returned.
- A record is opened only as a draft. Submission and accounting entries stay in the business application.
- If the user has no create permission, no record is opened. For a repeated request the read permission is checked again.

If ERPNext is not installed, the request is rejected with `BusinessBackendUnavailableError`. The error's `reason` value is `backend_not_installed`. The HTTP status is 503. The site keeps working. You can check the `available` property to see whether the service is ready.

A business application connection writes this line in its own `hooks.py` file:

```python
business_document_gateway = "erpnext_bridge.gateway.ErpnextDocumentGateway"
```

Only one connection can be set up on a site. If there are two connections, the request is rejected with the `backend_ambiguous` reason. The details of the contract are in the `contracts/business-documents.md` file.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p379`.

<!-- section: domain-glossary -->
## Ubiquitous Language for Business Domains

`platform_core.sdk.domain_glossary` validates the shared terms of each business domain (CC-P688). The data is in the `config/domain_glossary.json` file.

- `default_domain_glossary().resolve(context, term, locale="tr")` returns the approved term for the context, its meaning, its single data owner, its Frappe DocType and its public API counterpart.
- `Tenant`, `Company`, `Organisation`, `Employee`, `Contact`, `Customer` and `Party Account` are defined separately in each context.
- A conflicting name in the same context raises `ConflictingDomainTermError`. An undefined new business term raises `UndefinedDomainTermError`.
- Differences in meaning between contexts are not forced together. For example, `Customer` is the buying party in the CRM context, but in the reseller context it is the referred tenant site.
- `DomainGlossaryModule` and `DomainProfileInspector` check the version, compatibility range and open-source licence of installed applications.

Run the test in the `apps/platform_core` folder. The command is `python3.14 -B -m unittest platform_core.tests.test_cc_p688`.
