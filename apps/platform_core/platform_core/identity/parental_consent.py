# SPDX-License-Identifier: MIT
"""Digital consent age by country and guardian e-mail parental consent (CC-P325).

Country rules live in `platform_core/config/digital_consent_ages.json`. Each country entry names
its `minimum_age`. A country without a rule falls back to `platform_default`. All age thresholds
in the configuration file are examples until reviewed by a legal adviser.

Privacy minimization:
- Date of birth (`birth_date`, `date_of_birth`, `dob`) is refused on input and never stored.
- Numeric age is evaluated transiently in memory and never stored; only `age_class` (`minor` or
  `adult`) is persisted.
- When `age_class` is `minor`, the account waits in `pending_parental_consent` and features that
  process personal data stay closed until the guardian confirms the mailed single-use link, which
  writes a separate append-only `PLT Parental Consent` record (`contracts/parental_consent.schema.json`).
"""

import json
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlencode

import frappe
from frappe import _

from platform_core.identity.doctype.plt_age_consent_status.plt_age_consent_status import (
	authorized_age_consent_status_write,
)
from platform_core.identity.doctype.plt_parental_consent.plt_parental_consent import (
	authorized_parental_consent_create,
)
from platform_core.identity.exceptions import InvalidInput
from platform_core.text_direction import with_root_direction

RULES_FILE = Path(__file__).resolve().parents[1] / "config" / "digital_consent_ages.json"
SCHEMA_NAME = "parental_consent.schema.json"
STATUS_DOCTYPE = "PLT Age Consent Status"
CONSENT_DOCTYPE = "PLT Parental Consent"

AGE_CLASS_MINOR = "minor"
AGE_CLASS_ADULT = "adult"
SOURCE_COUNTRY = "country"
SOURCE_DEFAULT = "platform_default"
CONSENT_UNCLASSIFIED = "unclassified"
CONSENT_NOT_REQUIRED = "not_required"
CONSENT_PENDING = "pending_parental_consent"
CONSENT_APPROVED = "approved"
VERIFIED_VIA_EMAIL = "guardian_email"

TOP_LEVEL_KEYS = frozenset({"status", "platform_default", "countries"})
FORBIDDEN_BIRTH_KEYS = frozenset(
	{"birth_date", "date_of_birth", "dob", "birthdate", "birth_year"}
)
COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")
COUNTRY_NAMES = {"Türkiye": "TR", "Turkey": "TR"}
EMAIL_ADDRESS = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+$")
TOKEN_SHAPE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
MIN_RULE_AGE = 1
MAX_RULE_AGE = 25
MAX_USER_AGE = 130
DEFAULT_TOKEN_TTL = timedelta(days=7)
CONFIRM_ENDPOINT_PATH = "/api/method/platform_core.api.privacy.confirm_parental_consent"
CONSENT_FIELDS = (
	"user",
	"age_class",
	"country",
	"rule_source",
	"guardian_email",
	"verified_via",
	"approved_at",
)
STATUS_FIELDS = (
	"name",
	"user",
	"age_class",
	"country",
	"rule_source",
	"consent_status",
	"pending_guardian_email",
	"pending_token_hash",
	"token_expires_at",
	"parental_consent",
	"updated_at",
)
TRANSLATION_CONTEXT = "platform_core.identity"


class ConsentAgeRulesError(ValueError):
	"""The digital consent age configuration file breaks its contract."""


class DuplicateConsentAgeKeyError(ConsentAgeRulesError):
	"""The digital consent age configuration file repeats a JSON key."""


class ParentalConsentRequired(frappe.PermissionError):
	"""The user is below the digital consent age and awaits verified guardian consent."""

	http_status_code = 403


class ConsentTokenInvalid(frappe.DoesNotExistError):
	"""The guardian confirmation token is unknown or has already been used."""

	http_status_code = 404


class ConsentTokenExpired(frappe.ValidationError):
	"""The guardian confirmation token has expired."""

	http_status_code = 410


@dataclass(frozen=True, slots=True)
class ConsentAgeRule:
	"""Resolved digital consent age threshold for a country or platform fallback."""

	country: str | None
	minimum_age: int
	source: str


@dataclass(frozen=True, slots=True)
class AgeEvaluation:
	"""Evaluated age classification without retaining numeric age or birth date."""

	age_class: str
	country: str | None
	minimum_age: int
	rule_source: str
	requires_parental_consent: bool


def _contract_path(filename: str) -> Path:
	here = Path(__file__).resolve()
	for root in (here.parents[2], here.parents[4]):
		candidate = root / "contracts" / filename
		if candidate.is_file():
			return candidate
	raise FileNotFoundError(filename)


def contract_file() -> Path:
	return _contract_path(SCHEMA_NAME)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
	parsed: dict[str, Any] = {}
	for key, rule_part in pairs:
		if key in parsed:
			raise DuplicateConsentAgeKeyError(
				f"The digital consent age rule file repeats the key {key!r}."
			)
		parsed[key] = rule_part
	return parsed


def _check_age_entry(where: str, entry: Any) -> None:
	if not isinstance(entry, dict) or set(entry) != {"minimum_age"}:
		raise ConsentAgeRulesError(f"{where} needs exactly 'minimum_age'.")
	threshold = entry["minimum_age"]
	if isinstance(threshold, bool) or not isinstance(threshold, int):
		raise ConsentAgeRulesError(f"{where}: 'minimum_age' must be a whole number.")
	if not (MIN_RULE_AGE <= threshold <= MAX_RULE_AGE):
		raise ConsentAgeRulesError(
			f"{where}: 'minimum_age' must be between {MIN_RULE_AGE} and {MAX_RULE_AGE}."
		)


def check_rules(rules: Any) -> dict[str, Any]:
	"""Validate parsed digital consent age rules and return them unchanged."""
	if not isinstance(rules, dict):
		raise ConsentAgeRulesError("The digital consent age rules must be one JSON object.")
	unknown_keys = set(rules) - TOP_LEVEL_KEYS
	if unknown_keys:
		raise ConsentAgeRulesError(
			f"Unknown keys in digital consent age rules: {sorted(unknown_keys)}."
		)
	if "status" in rules and (not isinstance(rules["status"], str) or not rules["status"].strip()):
		raise ConsentAgeRulesError("'status' must be a non-empty string when present.")
	_check_age_entry("platform_default", rules.get("platform_default"))
	countries = rules.get("countries")
	if not isinstance(countries, dict):
		raise ConsentAgeRulesError("'countries' must be an object keyed by two-letter country code.")
	for country_key, country_entry in countries.items():
		if not isinstance(country_key, str) or not COUNTRY_CODE.match(country_key):
			raise ConsentAgeRulesError(f"{country_key!r} is not a two-letter uppercase country code.")
		_check_age_entry(f"countries.{country_key}", country_entry)
	return rules


def load_rules(raw_json: str) -> dict[str, Any]:
	"""Parse and validate digital consent age rule JSON text, rejecting repeated keys."""
	return check_rules(json.loads(raw_json, object_pairs_hook=_unique_keys))


def read_rules_file(path: Path = RULES_FILE) -> dict[str, Any]:
	return load_rules(path.read_text(encoding="utf-8"))


def normalize_country_code(raw_country: Any) -> str | None:
	if not isinstance(raw_country, str):
		return None
	cleaned = raw_country.strip()
	if not cleaned:
		return None
	mapped = COUNTRY_NAMES.get(cleaned, cleaned.upper())
	return mapped if COUNTRY_CODE.match(mapped) else None


def consent_age_rule(rules: Mapping[str, Any], country: Any) -> ConsentAgeRule:
	"""Pure lookup of the digital consent age rule for `country`, falling back to `platform_default`."""
	normalized_country = normalize_country_code(country)
	countries = rules["countries"]
	country_entry = countries.get(normalized_country) if normalized_country else None
	if country_entry is not None:
		return ConsentAgeRule(
			country=normalized_country,
			minimum_age=country_entry["minimum_age"],
			source=SOURCE_COUNTRY,
		)
	return ConsentAgeRule(
		country=normalized_country,
		minimum_age=rules["platform_default"]["minimum_age"],
		source=SOURCE_DEFAULT,
	)


def resolve_user_or_site_country(user: str | None = None) -> str | None:
	"""Read the user's country default first, then the tenant's billing or system country."""
	database = getattr(frappe, "db", None)
	if database is None:
		return None
	get_default = getattr(database, "get_default", None)
	if callable(get_default):
		if isinstance(user, str) and user.strip() and user != "Guest":
			user_country = normalize_country_code(get_default("country", user.strip()))
			if user_country:
				return user_country
		billing_country = normalize_country_code(get_default("billing_country"))
		if billing_country:
			return billing_country
		default_country = normalize_country_code(get_default("country"))
		if default_country:
			return default_country
	get_single = getattr(database, "get_single_value", None)
	if callable(get_single):
		return normalize_country_code(get_single("System Settings", "country"))
	return None


def _utc_iso(moment: datetime) -> str:
	aware = moment.astimezone(UTC) if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
	return aware.replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


def _parse_utc_iso(timestamp: str) -> datetime | None:
	if not isinstance(timestamp, str) or not timestamp.endswith("Z"):
		return None
	try:
		parsed = datetime.fromisoformat(timestamp[:-1])
	except ValueError:
		return None
	return parsed.replace(tzinfo=UTC)


def _token_digest(token: str) -> str:
	return sha256(token.encode("ascii")).hexdigest()


class DigitalConsentAgePolicy:
	"""Country-aware digital consent age policy with constructor-injected country and rule readers."""

	def __init__(
		self,
		country_resolver: Callable[[str | None], str | None] = resolve_user_or_site_country,
		rules_loader: Callable[[], Mapping[str, Any]] = read_rules_file,
	) -> None:
		if not callable(country_resolver):
			raise TypeError("DigitalConsentAgePolicy requires a callable country_resolver.")
		if not callable(rules_loader):
			raise TypeError("DigitalConsentAgePolicy requires a callable rules_loader.")
		self._country_resolver = country_resolver
		self._rules_loader = rules_loader

	def rule_for(self, country: Any = None, *, user: str | None = None) -> ConsentAgeRule:
		effective_country = normalize_country_code(country)
		if effective_country is None and (country is None or (isinstance(country, str) and not country.strip())):
			effective_country = normalize_country_code(self._country_resolver(user))
		return consent_age_rule(self._rules_loader(), effective_country)

	def classify_age(
		self, age: Any, *, country: Any = None, user: str | None = None
	) -> AgeEvaluation:
		if isinstance(age, bool) or not isinstance(age, int) or not (0 <= age <= MAX_USER_AGE):
			frappe.throw(
				_("Enter a valid whole-number age.", context=TRANSLATION_CONTEXT),
				InvalidInput,
			)
		resolved_rule = self.rule_for(country, user=user)
		is_minor = age < resolved_rule.minimum_age
		return AgeEvaluation(
			age_class=AGE_CLASS_MINOR if is_minor else AGE_CLASS_ADULT,
			country=resolved_rule.country,
			minimum_age=resolved_rule.minimum_age,
			rule_source=resolved_rule.source,
			requires_parental_consent=is_minor,
		)


class ParentalConsentStore(Protocol):
	"""Persistence contract for age-class status and separate append-only guardian consent records."""

	def is_available(self) -> bool: ...

	def user_email(self, user: str) -> str: ...

	def read_status(self, user: str) -> dict[str, Any] | None: ...

	def read_status_by_token_hash(self, token_hash: str) -> dict[str, Any] | None: ...

	def write_status(
		self,
		*,
		user: str,
		age_class: str,
		country: str,
		rule_source: str,
		consent_status: str,
		updated_at: str,
		pending_guardian_email: str | None = None,
		pending_token_hash: str | None = None,
		token_expires_at: str | None = None,
		parental_consent: str | None = None,
	) -> dict[str, Any]: ...

	def create_consent(
		self,
		*,
		user: str,
		age_class: str,
		country: str,
		rule_source: str,
		guardian_email: str,
		verified_via: str,
		approved_at: str,
	) -> str: ...

	def read_consent(self, consent_id: str) -> dict[str, str] | None: ...


class FrappeParentalConsentStore:
	"""Frappe persistence adapter for `PLT Age Consent Status` and `PLT Parental Consent`."""

	def __init__(self, runtime=frappe) -> None:
		self._runtime = runtime

	def is_available(self) -> bool:
		database = getattr(self._runtime, "db", None)
		if database is None or not callable(getattr(database, "exists", None)):
			return False
		return bool(database.exists("DocType", STATUS_DOCTYPE))

	def user_email(self, user: str) -> str:
		database = getattr(self._runtime, "db", None)
		if database is None or not callable(getattr(database, "get_value", None)):
			return user
		stored_email = database.get_value("User", user, "email")
		return stored_email.strip() if isinstance(stored_email, str) and stored_email.strip() else user

	def read_status(self, user: str) -> dict[str, Any] | None:
		if not self.is_available():
			return None
		row = self._runtime.db.get_value(
			STATUS_DOCTYPE, {"user": user}, list(STATUS_FIELDS), as_dict=True
		)
		return dict(row) if row else None

	def read_status_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
		if not self.is_available() or not token_hash:
			return None
		row = self._runtime.db.get_value(
			STATUS_DOCTYPE,
			{"pending_token_hash": token_hash},
			list(STATUS_FIELDS),
			as_dict=True,
		)
		return dict(row) if row else None

	def write_status(
		self,
		*,
		user: str,
		age_class: str,
		country: str,
		rule_source: str,
		consent_status: str,
		updated_at: str,
		pending_guardian_email: str | None = None,
		pending_token_hash: str | None = None,
		token_expires_at: str | None = None,
		parental_consent: str | None = None,
	) -> dict[str, Any]:
		existing_name = self._runtime.db.exists(STATUS_DOCTYPE, {"user": user})
		fields = {
			"user": user,
			"age_class": age_class,
			"country": country,
			"rule_source": rule_source,
			"consent_status": consent_status,
			"pending_guardian_email": pending_guardian_email or "",
			"pending_token_hash": pending_token_hash or "",
			"token_expires_at": token_expires_at or "",
			"parental_consent": parental_consent or "",
			"updated_at": updated_at,
		}
		if existing_name:
			document = self._runtime.get_doc(STATUS_DOCTYPE, existing_name)
			for field_name, field_value in fields.items():
				setattr(document, field_name, field_value)
			with authorized_age_consent_status_write(document):
				document.save()
		else:
			document = self._runtime.get_doc({"doctype": STATUS_DOCTYPE, **fields})
			with authorized_age_consent_status_write(document):
				document.insert()
		return {"name": document.name, **fields}

	def create_consent(
		self,
		*,
		user: str,
		age_class: str,
		country: str,
		rule_source: str,
		guardian_email: str,
		verified_via: str,
		approved_at: str,
	) -> str:
		document = self._runtime.get_doc(
			{
				"doctype": CONSENT_DOCTYPE,
				"user": user,
				"age_class": age_class,
				"country": country,
				"rule_source": rule_source,
				"guardian_email": guardian_email,
				"verified_via": verified_via,
				"approved_at": approved_at,
			}
		)
		with authorized_parental_consent_create(document):
			document.insert()
		return document.name

	def read_consent(self, consent_id: str) -> dict[str, str] | None:
		if not self.is_available() or not consent_id:
			return None
		row = self._runtime.db.get_value(
			CONSENT_DOCTYPE, consent_id, list(CONSENT_FIELDS), as_dict=True
		)
		if not row:
			return None
		return {
			"consent_id": consent_id,
			**{field_name: row.get(field_name) or "" for field_name in CONSENT_FIELDS},
		}


class GuardianConsentMailer(Protocol):
	"""Outbound delivery contract for the guardian confirmation link."""

	def send_verification(
		self, *, guardian_email: str, token: str, country: str, user: str
	) -> str: ...


class FrappeGuardianConsentMailer:
	"""Send localized guardian confirmation e-mail messages through Frappe's mail service."""

	def __init__(
		self,
		sendmail: Callable[..., Any] | None = None,
		site_url_reader: Callable[[str], str] | None = None,
		locale_reader: Callable[[str], str] | None = None,
		translator: Callable[..., str] | None = None,
	) -> None:
		self._sendmail = sendmail
		self._site_url_reader = site_url_reader
		self._locale_reader = locale_reader
		self._translator = translator

	def _resolve_locale(self, user: str) -> str:
		if self._locale_reader is not None:
			return self._locale_reader(user)
		database = getattr(frappe, "db", None)
		if database is not None and callable(getattr(database, "get_value", None)):
			user_lang = database.get_value("User", user, "language")
			if isinstance(user_lang, str) and user_lang.strip().lower().startswith("tr"):
				return "tr"
			get_single = getattr(database, "get_single_value", None)
			if callable(get_single):
				site_lang = get_single("System Settings", "language")
				if isinstance(site_lang, str) and site_lang.strip().lower().startswith("tr"):
					return "tr"
		return "en-GB"

	def _build_link(self, token: str) -> str:
		query = urlencode({"token": token})
		relative = f"{CONFIRM_ENDPOINT_PATH}?{query}"
		url_reader = self._site_url_reader or getattr(getattr(frappe, "utils", None), "get_url", None)
		if callable(url_reader):
			return url_reader(relative)
		return relative

	def send_verification(
		self, *, guardian_email: str, token: str, country: str, user: str
	) -> str:
		del country
		locale = self._resolve_locale(user)
		translate = self._translator or frappe._
		confirmation_link = self._build_link(token)
		escape_fn = getattr(getattr(frappe, "utils", None), "escape_html", lambda text: text)
		subject = translate(
			"Parental consent confirmation required",
			lang=locale,
			context=TRANSLATION_CONTEXT,
		)
		body_template = translate(
			"Open the following link to confirm parental consent for this account: {0}",
			lang=locale,
			context=TRANSLATION_CONTEXT,
		)
		rendered_body = with_root_direction(
			escape_fn(body_template.format(confirmation_link)),
			locale,
		)
		sender = self._sendmail or frappe.sendmail
		sender(
			recipients=[guardian_email],
			subject=subject,
			message=rendered_body,
			email_headers={"Content-Language": locale},
		)
		return confirmation_link


class ParentalConsentService:
	"""Coordinate age-class evaluation, guardian e-mail confirmation and feature gating."""

	def __init__(
		self,
		*,
		age_policy: DigitalConsentAgePolicy,
		store: ParentalConsentStore,
		mailer: GuardianConsentMailer,
		clock: Callable[[], datetime] | None = None,
		token_generator: Callable[[], str] | None = None,
		token_ttl: timedelta = DEFAULT_TOKEN_TTL,
		require_classification: Callable[[], bool] | None = None,
	) -> None:
		self._age_policy = age_policy
		self._store = store
		self._mailer = mailer
		self._clock = clock or (lambda: datetime.now(UTC))
		self._token_generator = token_generator or (lambda: secrets.token_urlsafe(32))
		self._token_ttl = token_ttl
		self._require_classification = require_classification or _site_requires_age_classification

	@staticmethod
	def _clean_user(user: Any) -> str:
		cleaned = user.strip() if isinstance(user, str) else ""
		if not cleaned or cleaned == "Guest" or len(cleaned) > 140:
			frappe.throw(
				_("A valid signed-in user is required.", context=TRANSLATION_CONTEXT),
				frappe.PermissionError,
			)
		return cleaned

	def _validate_guardian_email(self, raw_email: Any, user: str) -> str:
		cleaned = raw_email.strip() if isinstance(raw_email, str) else ""
		if (
			not cleaned
			or len(cleaned) > 140
			or any(ord(ch) <= 32 or ord(ch) == 127 for ch in cleaned)
			or not EMAIL_ADDRESS.match(cleaned)
		):
			frappe.throw(
				_("Enter a valid guardian e-mail address.", context=TRANSLATION_CONTEXT),
				InvalidInput,
			)
		own_email = self._store.user_email(user)
		if cleaned.lower() in {user.lower(), own_email.lower()}:
			frappe.throw(
				_("The guardian e-mail address must differ from the user's own e-mail address.", context=TRANSLATION_CONTEXT),
				InvalidInput,
			)
		return cleaned

	@staticmethod
	def _reject_birth_date_fields(extra_fields: Mapping[str, Any] | None) -> None:
		if not extra_fields:
			return
		if set(extra_fields) & FORBIDDEN_BIRTH_KEYS:
			frappe.throw(
				_("Date of birth is not accepted. Submit only the age for classification.", context=TRANSLATION_CONTEXT),
				InvalidInput,
			)
		unknown = sorted(set(extra_fields))
		if unknown:
			frappe.throw(
				_("This endpoint does not take this parameter.", context=TRANSLATION_CONTEXT),
				InvalidInput,
			)

	def _has_verified_consent(self, status_row: Mapping[str, Any]) -> bool:
		consent_id = status_row.get("parental_consent") or ""
		if status_row.get("consent_status") != CONSENT_APPROVED or not consent_id:
			return False
		consent_row = self._store.read_consent(consent_id)
		return bool(
			consent_row
			and consent_row.get("user") == status_row.get("user")
			and consent_row.get("age_class") == AGE_CLASS_MINOR
			and consent_row.get("verified_via") == VERIFIED_VIA_EMAIL
		)

	def evaluate_and_record(
		self,
		*,
		user: Any,
		age: Any,
		country: Any = None,
		guardian_email: Any = None,
		extra_fields: Mapping[str, Any] | None = None,
	) -> dict[str, Any]:
		"""Classify `age` into `age_class`, persist only `age_class` and send guardian verification when minor."""
		self._reject_birth_date_fields(extra_fields)
		clean_user = self._clean_user(user)
		evaluation = self._age_policy.classify_age(age, country=country, user=clean_user)
		now = self._clock()
		now_iso = _utc_iso(now)
		country_text = evaluation.country or ""
		existing = self._store.read_status(clean_user)

		if evaluation.age_class == AGE_CLASS_ADULT:
			preserved_consent = (existing or {}).get("parental_consent") or ""
			self._store.write_status(
				user=clean_user,
				age_class=AGE_CLASS_ADULT,
				country=country_text,
				rule_source=evaluation.rule_source,
				consent_status=CONSENT_NOT_REQUIRED,
				parental_consent=preserved_consent,
				updated_at=now_iso,
			)
			return {
				"age_class": AGE_CLASS_ADULT,
				"country": country_text,
				"minimum_age": evaluation.minimum_age,
				"rule_source": evaluation.rule_source,
				"consent_status": CONSENT_NOT_REQUIRED,
				"requires_parental_consent": False,
				"personal_data_processing_allowed": True,
				"verification_sent": False,
				"parental_consent_id": preserved_consent or None,
			}

		if existing and self._has_verified_consent(existing):
			verified_id = existing["parental_consent"]
			self._store.write_status(
				user=clean_user,
				age_class=AGE_CLASS_MINOR,
				country=country_text,
				rule_source=evaluation.rule_source,
				consent_status=CONSENT_APPROVED,
				parental_consent=verified_id,
				updated_at=now_iso,
			)
			return {
				"age_class": AGE_CLASS_MINOR,
				"country": country_text,
				"minimum_age": evaluation.minimum_age,
				"rule_source": evaluation.rule_source,
				"consent_status": CONSENT_APPROVED,
				"requires_parental_consent": False,
				"personal_data_processing_allowed": True,
				"verification_sent": False,
				"parental_consent_id": verified_id,
			}

		checked_guardian: str | None = None
		verification_code: str | None = None
		verification_digest: str | None = None
		expires_iso: str | None = None
		if guardian_email is not None and (not isinstance(guardian_email, str) or guardian_email.strip()):
			checked_guardian = self._validate_guardian_email(guardian_email, clean_user)
			verification_code = self._token_generator()
			verification_digest = _token_digest(verification_code)
			expires_iso = _utc_iso(now + self._token_ttl)

		self._store.write_status(
			user=clean_user,
			age_class=AGE_CLASS_MINOR,
			country=country_text,
			rule_source=evaluation.rule_source,
			consent_status=CONSENT_PENDING,
			pending_guardian_email=checked_guardian,
			pending_token_hash=verification_digest,
			token_expires_at=expires_iso,
			updated_at=now_iso,
		)
		verification_sent = False
		if checked_guardian and verification_code:
			self._mailer.send_verification(
				guardian_email=checked_guardian,
				token=verification_code,
				country=country_text,
				user=clean_user,
			)
			verification_sent = True

		return {
			"age_class": AGE_CLASS_MINOR,
			"country": country_text,
			"minimum_age": evaluation.minimum_age,
			"rule_source": evaluation.rule_source,
			"consent_status": CONSENT_PENDING,
			"requires_parental_consent": True,
			"personal_data_processing_allowed": False,
			"verification_sent": verification_sent,
			"parental_consent_id": None,
		}

	def confirm_consent(self, token: Any) -> dict[str, Any]:
		"""Verify a single-use guardian confirmation token, write `PLT Parental Consent` and open features."""
		cleaned_token = token.strip() if isinstance(token, str) else ""
		if not cleaned_token or not TOKEN_SHAPE.match(cleaned_token):
			frappe.throw(
				_("The parental consent token is not valid.", context=TRANSLATION_CONTEXT),
				InvalidInput,
			)
		status_row = self._store.read_status_by_token_hash(_token_digest(cleaned_token))
		if (
			not status_row
			or status_row.get("consent_status") != CONSENT_PENDING
			or not status_row.get("pending_guardian_email")
		):
			frappe.throw(
				_("This parental consent link is not valid or has already been used.", context=TRANSLATION_CONTEXT),
				ConsentTokenInvalid,
			)
		now = self._clock()
		expires_at = _parse_utc_iso(status_row.get("token_expires_at") or "")
		if expires_at is None or now >= expires_at:
			frappe.throw(
				_("This parental consent link has expired.", context=TRANSLATION_CONTEXT),
				ConsentTokenExpired,
			)
		approved_iso = _utc_iso(now)
		country_text = status_row.get("country") or ""
		rule_source = status_row.get("rule_source") or SOURCE_DEFAULT
		consent_id = self._store.create_consent(
			user=status_row["user"],
			age_class=AGE_CLASS_MINOR,
			country=country_text,
			rule_source=rule_source,
			guardian_email=status_row["pending_guardian_email"],
			verified_via=VERIFIED_VIA_EMAIL,
			approved_at=approved_iso,
		)
		self._store.write_status(
			user=status_row["user"],
			age_class=AGE_CLASS_MINOR,
			country=country_text,
			rule_source=rule_source,
			consent_status=CONSENT_APPROVED,
			parental_consent=consent_id,
			updated_at=approved_iso,
		)
		return {
			"consent_id": consent_id,
			"age_class": AGE_CLASS_MINOR,
			"consent_status": CONSENT_APPROVED,
			"verified_via": VERIFIED_VIA_EMAIL,
			"approved_at": approved_iso,
			"personal_data_processing_allowed": True,
		}

	def consent_record(self, consent_id: str) -> dict[str, str]:
		"""Return a `PLT Parental Consent` record in the shape of `contracts/parental_consent.schema.json`."""
		cleaned_id = consent_id.strip() if isinstance(consent_id, str) else ""
		found = self._store.read_consent(cleaned_id) if cleaned_id else None
		if not found:
			raise frappe.DoesNotExistError(cleaned_id)
		return found

	def status_for(self, user: str) -> dict[str, Any]:
		clean_user = self._clean_user(user)
		status_row = self._store.read_status(clean_user)
		if not status_row:
			allowed = not self._require_classification()
			return {
				"age_class": None,
				"consent_status": CONSENT_UNCLASSIFIED,
				"requires_parental_consent": not allowed,
				"personal_data_processing_allowed": allowed,
				"parental_consent_id": None,
			}
		age_class = status_row.get("age_class")
		if age_class == AGE_CLASS_ADULT:
			return {
				"age_class": AGE_CLASS_ADULT,
				"consent_status": CONSENT_NOT_REQUIRED,
				"requires_parental_consent": False,
				"personal_data_processing_allowed": True,
				"parental_consent_id": status_row.get("parental_consent") or None,
			}
		verified = self._has_verified_consent(status_row)
		return {
			"age_class": AGE_CLASS_MINOR,
			"consent_status": CONSENT_APPROVED if verified else CONSENT_PENDING,
			"requires_parental_consent": not verified,
			"personal_data_processing_allowed": verified,
			"parental_consent_id": status_row.get("parental_consent") if verified else None,
		}

	def may_process_personal_data(self, user: str | None) -> bool:
		if not isinstance(user, str) or not user.strip() or user == "Guest":
			return False
		clean_user = user.strip()
		if clean_user == "Administrator":
			return True
		if not self._store.is_available():
			return not self._require_classification()
		status_row = self._store.read_status(clean_user)
		if not status_row:
			return not self._require_classification()
		if status_row.get("age_class") == AGE_CLASS_ADULT:
			return True
		return self._has_verified_consent(status_row)

	def require_personal_data_consent(self, user: str | None = None) -> None:
		active_user = user if user is not None else getattr(getattr(frappe, "session", None), "user", None)
		if not self.may_process_personal_data(active_user):
			frappe.throw(
				_(
					"Parental consent is required before using features that process personal data.",
					context=TRANSLATION_CONTEXT,
				),
				ParentalConsentRequired,
			)


def _site_requires_age_classification() -> bool:
	site_conf = getattr(frappe, "conf", None)
	raw_flag = site_conf.get("require_digital_consent_age_check") if hasattr(site_conf, "get") else None
	return raw_flag in (True, 1, "1", "true")


def default_age_policy() -> DigitalConsentAgePolicy:
	return DigitalConsentAgePolicy()


def default_parental_consent_service() -> ParentalConsentService:
	return ParentalConsentService(
		age_policy=default_age_policy(),
		store=FrappeParentalConsentStore(frappe),
		mailer=FrappeGuardianConsentMailer(),
	)


def may_process_personal_data(user: str | None) -> bool:
	return default_parental_consent_service().may_process_personal_data(user)


def require_personal_data_consent(user: str | None = None) -> None:
	default_parental_consent_service().require_personal_data_consent(user)
