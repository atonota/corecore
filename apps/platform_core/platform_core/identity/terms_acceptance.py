"""Terms acceptance record: terms version, company country, shown language and text digest (AJA-1781, CC-P215, CC-P294).

The record shape is `contracts/terms_acceptance.schema.json` (AJA-1776, CC-P294). The offered
languages come from `contracts/locales.json`. This module keeps no language list of its own.

- The country (`jurisdiction`) is read from the country on the company record. A country sent by
  the client is never trusted.
- A published `PLT Terms Version` is one text for one country (`jurisdiction`) and one language
  (`locale`). Its `document_type` names the kind of text. The server computes and stores the
  SHA-256 digest of the text. A published version is never changed or deleted.
- `select_terms` picks the current text for the company's country and the requested language, its
  base language or `en-GB`. Without these it picks the first published text of the country.
- A new acceptance writes a new `PLT Terms Acceptance` record with `jurisdiction`, `shown_locale`
  and `text_sha256`. An old record is never changed or deleted.
- `shown_locale` is the language of the text on the screen. The account language of the user is a
  separate value and never fills this field.
- A version that is not published for the company's country and the shown language, or whose stored
  text no longer matches its published SHA-256 digest, is refused with HTTP 422 and writes nothing.
- The same user accepts the same version only once. A second acceptance returns the first record
  (CC-P215). The unique key on terms id, version, country and user keeps two parallel requests in
  two languages from writing twice. The second request returns the first record.
- Without a company country the gate holds nobody and writes one Error Log for the operator.

CC-P215 endpoints and gate:

- `current_terms` (GET) returns the current version of the terms of use for the signed-in user, and
  includes the selected text and digest when `locale` is requested.
- `accept_terms` (POST) writes the acceptance. The subject comes only from the session and the
  country comes only from the company record.
- `check_request` runs as a request hook. A user with a Keycloak identity link who has not accepted
  the current version gets 403 on panel pages and API calls. The accept endpoint, the read endpoint,
  sign-out and the CSRF token read stay open, so the panel can show and send the acceptance.
"""

import json
import re
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import frappe
from frappe import _

from platform_core.identity import site_settings
from platform_core.identity.doctype.plt_terms_version.plt_terms_version import text_digest
from platform_core.identity.exceptions import IdentityLinkMissing, KeycloakSettingsMissing

ACCEPTANCE_DOCTYPE = "PLT Terms Acceptance"
VERSION_DOCTYPE = "PLT Terms Version"
COMPANY_DOCTYPE = "Company"
COUNTRY_DOCTYPE = "Country"
USER_PERMISSION_DOCTYPE = "User Permission"
GLOBAL_DEFAULTS_DOCTYPE = "Global Defaults"
MISSING_COUNTRY_TITLE = "CC-P294: the company country is not configured"
MISSING_COUNTRY_CACHE_KEY = "platform_core:cc-p294:missing-country-logged"
BACKFILL_SKIPPED_TITLE = "CC-P294: terms backfill skipped records"
BACKFILL_RERUN = "bench --site <site> execute platform_core.identity.terms_acceptance.backfill_jurisdiction"
SCHEMA_NAME = "terms_acceptance.schema.json"
LOCALES_NAME = "locales.json"
LOCALE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
JURISDICTION = re.compile(r"^[A-Z]{2}$")
FALLBACK_LOCALE = "en-GB"
COUNTRY_NAMES = {"Türkiye": "TR", "Turkey": "TR"}
DOCUMENT_TYPES = ("terms_of_use", "data_processing_agreement", "imprint", "accessibility_statement")
FIELDS = ("terms_id", "terms_version", "jurisdiction", "shown_locale", "text_sha256", "user", "accepted_at")
VERSION_FIELDS = (
	"name",
	"terms_id",
	"terms_version",
	"jurisdiction",
	"locale",
	"document_type",
	"text",
	"text_sha256",
)
IDENTITY_LINK = "PLT Identity Link"
# The binding text that the panel gate checks (CC-P215). The schema example uses the same id.
CURRENT_TERMS_ID = "terms-of-use"
ACCEPT_METHOD = "platform_core.identity.terms_acceptance.accept_terms"
CURRENT_METHOD = "platform_core.identity.terms_acceptance.current_terms"
# These calls stay open for a user who has not accepted yet: accept, read, sign-out, CSRF token.
OPEN_METHODS = frozenset(
	{
		ACCEPT_METHOD,
		CURRENT_METHOD,
		"logout",
		"platform_core.api.auth.logout",
		"platform_core.api.auth.get_csrf_token",
	}
)
PANEL_ROOT = "panel"
API_PREFIX = "/api/"
METHOD_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")


class TermsAcceptanceRefused(frappe.ValidationError):
	"""The acceptance or selection names an invalid version, country, language or digest."""

	http_status_code = 422


class TermsNotAccepted(frappe.PermissionError):
	"""The signed-in user has not accepted the current version of the terms (CC-P215)."""

	http_status_code = 403


def _contract_path(name: str) -> Path:
	here = Path(__file__).resolve()
	# In the image the contracts sit in the app folder. In the repository they sit at the root.
	for root in (here.parents[2], here.parents[4]):
		candidate = root / "contracts" / name
		if candidate.is_file():
			return candidate
	raise FileNotFoundError(name)


def contract_file() -> Path:
	return _contract_path(SCHEMA_NAME)


@cache
def terms_languages() -> frozenset[str]:
	"""Languages a binding text can be shown in (CC-P334).

	Only the fully translated languages count. An open language without its own text shows the
	English source, so its acceptance would record a language the user never saw.
	"""
	locales = json.loads(_contract_path(LOCALES_NAME).read_text(encoding="utf-8"))
	return frozenset(locales["translated_languages"])


def _text(raw_text: Any) -> str:
	return raw_text.strip() if isinstance(raw_text, str) else ""


def _refuse(message: str) -> None:
	"""Refuse with a message that the caller already translated."""
	frappe.throw(message, TermsAcceptanceRefused)


def _is_terms_locale(locale: Any) -> bool:
	return isinstance(locale, str) and bool(LOCALE.match(locale)) and locale.split("-")[0] in terms_languages()


class CompanyCountryReader:
	"""Read the two-letter ISO 3166-1 country code from the company record on the server."""

	def __init__(self, runtime: Any | None = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		return self._runtime if self._runtime is not None else frappe

	def country_code(self, raw_country: Any) -> str | None:
		if not isinstance(raw_country, str) or not raw_country.strip():
			return None
		cleaned = raw_country.strip()
		if JURISDICTION.match(cleaned):
			return cleaned
		if cleaned in COUNTRY_NAMES:
			return COUNTRY_NAMES[cleaned]
		database = self._active_runtime().db
		code = database.get_value(COUNTRY_DOCTYPE, cleaned, "code")
		if isinstance(code, str):
			upper = code.strip().upper()
			if JURISDICTION.match(upper):
				return upper
		return None

	def _company_code(self, company_name: Any) -> str | None:
		if not isinstance(company_name, str) or not company_name.strip():
			return None
		database = self._active_runtime().db
		return self.country_code(database.get_value(COMPANY_DOCTYPE, company_name.strip(), "country"))

	def country_for(self, user: str | None = None) -> str | None:
		runtime = self._active_runtime()
		database = runtime.db
		active_user = user if isinstance(user, str) and user else getattr(getattr(runtime, "session", None), "user", None)
		if isinstance(active_user, str) and active_user and active_user != "Guest":
			defaults = getattr(runtime, "defaults", None)
			user_default = (
				defaults.get_user_default(COMPANY_DOCTYPE, active_user)
				if defaults is not None and hasattr(defaults, "get_user_default")
				else None
			)
			if not user_default and hasattr(database, "get_default"):
				user_default = database.get_default(COMPANY_DOCTYPE, active_user) or database.get_default(
					"company", active_user
				)
			if code := self._company_code(user_default):
				return code
			if database.exists("DocType", USER_PERMISSION_DOCTYPE):
				# list-limit: one user's own company permissions; a cut list could hide a second country.
				permissions = runtime.get_all(
					USER_PERMISSION_DOCTYPE,
					filters={"user": active_user, "allow": COMPANY_DOCTYPE},
					fields=["for_value", "is_default"],
					order_by="is_default desc, creation asc",
				)
				if permissions:
					if permissions[0].get("is_default") and (
						code := self._company_code(permissions[0].get("for_value"))
					):
						return code
					codes = {self._company_code(row.get("for_value")) for row in permissions}
					return next(iter(codes)) if len(codes) == 1 and None not in codes else None
		if hasattr(database, "get_default"):
			for key in (COMPANY_DOCTYPE, "company"):
				if code := self._company_code(database.get_default(key)):
					return code
		if hasattr(database, "get_single_value") and database.exists("DocType", GLOBAL_DEFAULTS_DOCTYPE):
			if code := self._company_code(database.get_single_value(GLOBAL_DEFAULTS_DOCTYPE, "default_company")):
				return code
		if not database.exists("DocType", COMPANY_DOCTYPE):
			return None
		# list-limit: distinct countries of all companies; a cut list could hide a second country.
		countries = runtime.get_all(COMPANY_DOCTYPE, pluck="country", distinct=True, order_by="country asc")
		if not countries:
			return None
		codes = {self.country_code(country) for country in countries}
		return next(iter(codes)) if len(codes) == 1 and None not in codes else None


class TermsAcceptanceService:
	"""Select, verify and record binding terms using the company country from the constructor reader."""

	def __init__(self, country_reader: CompanyCountryReader) -> None:
		if country_reader is None or not callable(getattr(country_reader, "country_for", None)):
			raise TypeError("TermsAcceptanceService requires a country reader.")
		self._country_reader = country_reader

	def company_country(self, user: str | None = None) -> str | None:
		return self._country_reader.country_for(user)

	def require_company_country(self, user: str | None = None) -> str:
		jurisdiction = self.company_country(user)
		if not jurisdiction:
			_refuse(_("The country of the company is not configured.", context="platform_core.identity"))
		return jurisdiction

	def publish_version(
		self,
		terms_id: str,
		terms_version: str,
		*,
		jurisdiction: str,
		locale: str,
		document_type: str,
		text: str,
	):
		values = {
			"terms_id": _text(terms_id),
			"terms_version": _text(terms_version),
			"jurisdiction": jurisdiction,
			"locale": locale,
		}
		if not values["terms_id"] or not values["terms_version"]:
			_refuse(_("Enter the terms id and the terms version.", context="platform_core.identity"))
		if not isinstance(jurisdiction, str) or not JURISDICTION.match(jurisdiction):
			_refuse(_("The country of the terms is not valid.", context="platform_core.identity"))
		if not _is_terms_locale(locale):
			_refuse(_("The terms are not offered in this language.", context="platform_core.identity"))
		if document_type not in DOCUMENT_TYPES:
			_refuse(_("The document type of the terms is not valid.", context="platform_core.identity"))
		if not isinstance(text, str) or not text.strip():
			_refuse(_("Enter the text of the terms.", context="platform_core.identity"))
		digest = text_digest(text)
		name = frappe.db.exists(VERSION_DOCTYPE, values)
		if name:
			old = frappe.get_doc(VERSION_DOCTYPE, name)
			if old.get("document_type") != document_type or old.get("text") != text or old.get("text_sha256") != digest:
				_refuse(
					_(
						"This terms version is already published with another text. Publish a new version.",
						context="platform_core.identity",
					)
				)
			return old
		# ignore-permissions: server-side helper with no endpoint; the DocType grants only read, so the insert skips the role check.
		return frappe.get_doc(
			{
				"doctype": VERSION_DOCTYPE,
				**values,
				"document_type": document_type,
				"text": text,
				"text_sha256": digest,
			}
		).insert(ignore_permissions=True)

	def current_version(self, terms_id: str = CURRENT_TERMS_ID, *, jurisdiction: str | None = None) -> str | None:
		# A version without a published digest cannot be accepted, so it is never current.
		filters: dict[str, Any] = {"terms_id": terms_id, "text_sha256": ("is", "set")}
		if jurisdiction is not None:
			filters["jurisdiction"] = jurisdiction
		rows = frappe.get_all(
			VERSION_DOCTYPE,
			filters=filters,
			fields=["terms_version"],
			order_by="creation desc",
			limit=1,
		)
		return rows[0]["terms_version"] if rows else None

	def select_terms(self, terms_id: Any = CURRENT_TERMS_ID, locale: Any = None, *, user: str | None = None) -> dict[str, str]:
		cleaned_id = _text(terms_id)
		if not cleaned_id:
			_refuse(_("Enter the terms id and the terms version.", context="platform_core.identity"))
		jurisdiction = self.require_company_country(user)
		version = self.current_version(cleaned_id, jurisdiction=jurisdiction)
		if not version:
			_refuse(_("No terms are published for this country.", context="platform_core.identity"))
		wanted = [locale, locale.split("-")[0]] if _is_terms_locale(locale) else []
		# None is the last step: any published language of the country, so no user is locked out.
		for candidate in dict.fromkeys([*wanted, FALLBACK_LOCALE, None]):
			filters = {"terms_id": cleaned_id, "terms_version": version, "jurisdiction": jurisdiction}
			if candidate is not None:
				filters["locale"] = candidate
			rows = frappe.get_all(
				VERSION_DOCTYPE,
				filters=filters,
				fields=list(VERSION_FIELDS),
				order_by="creation asc" if candidate is None else "creation desc",
				limit=1,
			)
			if rows:
				return {field: rows[0][field] for field in VERSION_FIELDS if field != "name"}
		_refuse(_("No terms are published for this country.", context="platform_core.identity"))

	def accept(
		self,
		terms_id: Any,
		terms_version: Any,
		shown_locale: Any,
		subject: Any,
		*,
		user: str | None = None,
	):
		cleaned_id, cleaned_version, cleaned_subject = _text(terms_id), _text(terms_version), _text(subject)
		if not cleaned_subject:
			_refuse(_("The user who accepted the terms is missing.", context="platform_core.identity"))
		if not isinstance(shown_locale, str) or not LOCALE.match(shown_locale):
			_refuse(_("The language of the shown terms is not valid.", context="platform_core.identity"))
		if shown_locale.split("-")[0] not in terms_languages():
			_refuse(_("The terms are not offered in this language.", context="platform_core.identity"))
		jurisdiction = self.require_company_country(user)
		# The row lock on the published version makes parallel acceptances of it wait for each other.
		version = (
			frappe.db.get_value(
				VERSION_DOCTYPE,
				{
					"terms_id": cleaned_id,
					"terms_version": cleaned_version,
					"jurisdiction": jurisdiction,
					"locale": shown_locale,
				},
				["name", "text", "text_sha256"],
				as_dict=True,
				for_update=True,
			)
			if cleaned_id and cleaned_version
			else None
		)
		if not version:
			_refuse(_("This terms version is not published.", context="platform_core.identity"))
		published_digest = version.get("text_sha256")
		if not published_digest or text_digest(version.get("text") or "") != published_digest:
			_refuse(
				_("The stored terms text does not match its published digest.", context="platform_core.identity")
			)
		key = {
			"terms_id": cleaned_id,
			"terms_version": cleaned_version,
			"jurisdiction": jurisdiction,
			"user": cleaned_subject,
		}
		existing = frappe.db.get_value(ACCEPTANCE_DOCTYPE, key, "name")
		if existing:
			# CC-P215-C: the same user accepts the same version once. The first record stays as it is.
			return frappe.get_doc(ACCEPTANCE_DOCTYPE, existing)
		accepted_at = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
		try:
			return self._insert_acceptance(key, shown_locale, published_digest, accepted_at)
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError, frappe.QueryDeadlockError):
			# A parallel request on another connection wrote the same acceptance first. The rollback
			# ends this transaction's old snapshot, so the next read sees the committed first record.
			frappe.db.rollback()
			frappe.clear_messages()
			existing = frappe.db.get_value(ACCEPTANCE_DOCTYPE, key, "name")
			if not existing:
				raise
			return frappe.get_doc(ACCEPTANCE_DOCTYPE, existing)

	@staticmethod
	def _insert_acceptance(key: dict[str, str], shown_locale: str, published_digest: str, accepted_at: str):
		# ignore-permissions: subject, language, company country, published version and text digest are checked above; the endpoint takes the subject from the session.
		return frappe.get_doc(
			{
				"doctype": ACCEPTANCE_DOCTYPE,
				**key,
				"shown_locale": shown_locale,
				"text_sha256": published_digest,
				"accepted_at": accepted_at,
			}
		).insert(ignore_permissions=True)

	def has_accepted(
		self,
		subjects: list[str],
		terms_version: str,
		terms_id: str = CURRENT_TERMS_ID,
		*,
		jurisdiction: str | None = None,
	) -> bool:
		if not subjects:
			return False
		filters: dict[str, Any] = {
			"terms_id": terms_id,
			"terms_version": terms_version,
			"user": ("in", subjects),
		}
		if jurisdiction is not None:
			filters["jurisdiction"] = jurisdiction
		return bool(frappe.db.exists(ACCEPTANCE_DOCTYPE, filters))

	def status(self, user: str, terms_id: str = CURRENT_TERMS_ID) -> dict[str, Any]:
		jurisdiction = self.company_country(user)
		if not jurisdiction:
			# Without a country no text applies. Holding every user would close the whole panel.
			report_missing_country()
			return {"terms_id": terms_id, "terms_version": None, "accepted": False, "required": False}
		version = self.current_version(terms_id, jurisdiction=jurisdiction)
		# Without a published version nothing is held, so the links are not read.
		subjects = linked_subjects(user) if version else []
		accepted = (
			bool(version)
			and self.has_accepted(subjects, version, terms_id, jurisdiction=jurisdiction)
		)
		return {
			"terms_id": terms_id,
			"terms_version": version,
			"accepted": accepted,
			# The gate holds only a linked user, and only while a version is published.
			"required": bool(version and subjects) and not accepted,
		}


def report_missing_country() -> None:
	"""Write one Error Log that the operator sees.

	GET requests and error responses roll back their transaction, so the log is deferred and
	written outside it. A cache key makes later requests skip it.
	"""
	if frappe.cache.get_value(MISSING_COUNTRY_CACHE_KEY):
		return
	frappe.cache.set_value(MISSING_COUNTRY_CACHE_KEY, 1)
	frappe.log_error(
		title=MISSING_COUNTRY_TITLE,
		message="No single company country was found. Set the country on the company record. "
		"Until then no terms text is selected and the terms gate holds nobody.",
		defer_insert=True,
	)


def terms_service() -> TermsAcceptanceService:
	return TermsAcceptanceService(CompanyCountryReader())


def company_country(user: str | None = None) -> str | None:
	"""Two-letter ISO 3166-1 country code of the company record, or None when not configured."""
	return terms_service().company_country(user)


def publish_version(
	terms_id: str,
	terms_version: str,
	*,
	jurisdiction: str,
	locale: str,
	document_type: str,
	text: str,
):
	"""Publish one text of a binding document for one country and one language."""
	return terms_service().publish_version(
		terms_id,
		terms_version,
		jurisdiction=jurisdiction,
		locale=locale,
		document_type=document_type,
		text=text,
	)


def select_terms(
	terms_id: Any = CURRENT_TERMS_ID, locale: Any = None, *, user: str | None = None
) -> dict[str, str]:
	"""The newest published text for the company's country in the chosen language, en-GB or any language."""
	return terms_service().select_terms(terms_id, locale, user=user)


def accept(
	terms_id: Any,
	terms_version: Any,
	shown_locale: Any,
	subject: Any,
	*,
	user: str | None = None,
):
	"""Write a new acceptance record with the company's country and the digest of the shown text."""
	return terms_service().accept(terms_id, terms_version, shown_locale, subject, user=user)


def record(name: str) -> dict[str, str]:
	"""An acceptance in the shape of `contracts/terms_acceptance.schema.json`."""
	row = frappe.db.get_value(ACCEPTANCE_DOCTYPE, name, FIELDS, as_dict=True)
	if not row:
		raise frappe.DoesNotExistError(name)
	return {"acceptance_id": name, **{field: row[field] for field in FIELDS}}


def current_version(terms_id: str = CURRENT_TERMS_ID, *, jurisdiction: str | None = None) -> str | None:
	"""The newest published version of a binding text. None when no version is published."""
	return terms_service().current_version(terms_id, jurisdiction=jurisdiction)


def linked_subjects(user: str) -> list[str]:
	"""The Keycloak subjects of the user's identity links with the configured issuer."""
	if not user or user in ("Guest", "Administrator"):
		return []
	try:
		issuer = site_settings.issuer()
	except KeycloakSettingsMissing:
		# A site without Keycloak has no linked users, so no user is held at the gate.
		return []
	# The identity links are system data. Only the signed-in user's own links are read.
	# list-limit: a user has few identity links, and a cut list could hold a user who accepted.
	return frappe.get_all(IDENTITY_LINK, filters={"user": user, "issuer": issuer}, pluck="subject")


def has_accepted(
	subjects: list[str],
	terms_version: str,
	terms_id: str = CURRENT_TERMS_ID,
	*,
	jurisdiction: str | None = None,
) -> bool:
	return terms_service().has_accepted(subjects, terms_version, terms_id, jurisdiction=jurisdiction)


def backfill_jurisdiction() -> dict[str, int]:
	"""CC-P294 patch: give old versions and acceptances the company country.

	No text or digest is made up. An old version without a digest is never current, so it holds
	no user. Without a company country nothing changes and the operator gets an Error Log.
	When one user accepted the same version twice, only the first acceptance gets the country.
	The later ones keep no country, so the unique key does not stop migrate. Skipped records are
	counted, printed and logged. The patch runs once; it only touches records without a country,
	so it can be run again with `bench --site <site> execute
	platform_core.identity.terms_acceptance.backfill_jurisdiction`.
	"""
	missing = {"jurisdiction": ("is", "not set")}
	# list-limit: the old records from before CC-P294 are a small, closed set.
	versions = frappe.get_all(VERSION_DOCTYPE, filters=missing, pluck="name")
	# list-limit: the old records from before CC-P294 are a small, closed set.
	acceptances = frappe.get_all(
		ACCEPTANCE_DOCTYPE,
		filters=missing,
		fields=["name", "terms_id", "terms_version", "user"],
		order_by="creation asc",
	)
	jurisdiction = company_country()
	without_country = 0 if jurisdiction else len(versions) + len(acceptances)
	if not jurisdiction:
		versions, acceptances = [], []
	taken = set()
	if acceptances:
		# list-limit: only acceptances of the old records' users in this country are read.
		for row in frappe.get_all(
			ACCEPTANCE_DOCTYPE,
			filters={"jurisdiction": jurisdiction, "user": ("in", sorted({row.user for row in acceptances}))},
			fields=["terms_id", "terms_version", "user"],
		):
			taken.add((row.terms_id, row.terms_version, row.user))
	firsts = []
	for row in acceptances:
		acceptance_key = (row.terms_id, row.terms_version, row.user)
		if acceptance_key not in taken:
			taken.add(acceptance_key)
			firsts.append(row.name)
	duplicates = len(acceptances) - len(firsts)
	for doctype, names in ((VERSION_DOCTYPE, versions), (ACCEPTANCE_DOCTYPE, firsts)):
		for name in names:
			frappe.db.set_value(doctype, name, "jurisdiction", jurisdiction, update_modified=False)
	without_digest = frappe.db.count(VERSION_DOCTYPE, {"text_sha256": ("is", "not set")})
	skipped = without_country + duplicates
	summary = (
		f"CC-P294: company country {jurisdiction or 'not configured'}. Set it on {len(versions)} terms versions "
		f"and {len(firsts)} acceptances. Skipped {skipped} records: {duplicates} later duplicate acceptances "
		f"keep no country and {without_country} records wait for a company country. {without_digest} terms "
		f"versions have no text digest and are never current. Run again with: {BACKFILL_RERUN}"
	)
	print(summary)
	if not jurisdiction and without_country:
		report_missing_country()
	if skipped:
		# Migrate commits each patch, so the log with the skipped count is written directly.
		frappe.log_error(title=BACKFILL_SKIPPED_TITLE, message=summary)
	return {
		"versions": len(versions),
		"acceptances": len(firsts),
		"duplicates": duplicates,
		"skipped": skipped,
		"without_digest": without_digest,
	}


def _status(user: str, terms_id: str = CURRENT_TERMS_ID) -> dict[str, Any]:
	return terms_service().status(user, terms_id)


def _session_subject(user: str) -> str:
	"""The Keycloak subject of this session. It must match one of the user's identity links."""
	session_data = getattr(frappe.session, "data", None) or {}
	subject = session_data.get("keycloak_sub")
	if isinstance(subject, str) and subject and subject in linked_subjects(user):
		return subject
	raise IdentityLinkMissing(
		_("This session is not linked to a {0} account.", context="platform_core.identity").format(
			site_settings.brand_name()
		)
	)


def _require_user() -> str:
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Log in to access this resource.", context="shell.session"), frappe.PermissionError)
	frappe.local.response_headers.update({"Cache-Control": "private, no-store"})
	return user


# The caller reads only its own state. The user comes from the session and the country from the company record.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def current_terms(locale: str | None = None, terms_id: str | None = None) -> dict[str, Any]:
	"""The current terms version and whether the signed-in user accepted it (CC-P215, CC-P294)."""
	user = _require_user()
	chosen_id = _text(terms_id) if terms_id is not None else CURRENT_TERMS_ID
	service = terms_service()
	state = service.status(user, chosen_id or CURRENT_TERMS_ID)
	if locale is None:
		return state
	selected = service.select_terms(chosen_id, locale, user=user)
	return {**state, **selected}


# The subject comes from the session and the country from the company record. Client user/country parameters are not taken.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def accept_terms(terms_version: str, shown_locale: str, terms_id: str | None = None) -> dict[str, Any]:
	"""Accept a published version for the signed-in user. A second call returns the first record."""
	user = _require_user()
	subject = _session_subject(user)
	service = terms_service()
	row = service.accept(terms_id or CURRENT_TERMS_ID, terms_version, shown_locale, subject, user=user)
	gate_state = service.status(user, CURRENT_TERMS_ID)
	return {
		**record(row.name),
		"accepted": gate_state["accepted"],
		"required": gate_state["required"],
	}


def _method(request: Any) -> str | None:
	"""The RPC method of an API path or of a legacy `cmd` request. None for other paths."""
	path = request.path or ""
	for prefix in METHOD_PREFIXES:
		if path.startswith(prefix):
			return path[len(prefix) :]
	command = (getattr(frappe.local, "form_dict", None) or {}).get("cmd")
	return command if isinstance(command, str) else None


def is_panel_request(request: Any) -> bool:
	"""Panel pages and every API call. The panel reads all its data through `/api/`."""
	raw = request.path or ""
	if raw.startswith(API_PREFIX) or _method(request) is not None:
		return True
	path = raw.strip("/ ")
	if path.endswith(".html"):
		path = path[: -len(".html")]
	if path == PANEL_ROOT or path.startswith(PANEL_ROOT + "/"):
		return True
	# Frappe joins the path to `www`, so /./panel and /x/../panel open the panel page too.
	return PANEL_ROOT in path.split("/") and any(part in (".", "..") for part in path.split("/"))


def check_request() -> None:
	"""CC-P215 request hook. Stop a panel request of a linked user who has not accepted the terms."""
	request = getattr(frappe.local, "request", None)
	if request is None or request.method == "OPTIONS" or not is_panel_request(request):
		return
	if _method(request) in OPEN_METHODS:
		return
	if _status(frappe.session.user)["required"]:
		frappe.throw(
			_("Accept the current terms of use to continue.", context="platform_core.identity"),
			TermsNotAccepted,
		)
