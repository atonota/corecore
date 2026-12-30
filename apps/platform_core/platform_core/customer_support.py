# SPDX-License-Identifier: MIT
"""Constructor-injected customer support domain services and Frappe adapters (CC-P234, CC-P315, SA-30).

Provides five tenant-scoped customer ticket operations:

- `create_ticket`: idempotent ticket creation enriching the ticket with the customer's language and
  time zone from user settings and routing it to a follow-the-sun queue from configuration.
- `list_tickets` (CC-P233): paged summaries of the company tickets the caller may read on this site.
- `add_reply`: idempotent customer reply delivery to the company's Helpdesk ticket.
- `upload_attachment_chunk`: idempotent, private-only chunked attachment upload built on
  `ResumableUploadService` (`platform_core.access.files`) and `FileContentVerifier`
  (`platform_core.upload_guard`).
- `update_ticket`: optimistic version-checked ticket editing built on `update_with_version`
  (`platform_core.version_check`), returning HTTP 409 `VersionConflictError` on stale edits.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn, Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo

import frappe

import platform_core
from platform_core.access import files as access_files
from platform_core.idempotency import write_guard
from platform_core.identity import site_membership
from platform_core.site_guard import normalize_site_name, verify_current_request
from platform_core.upload_guard import (
	ContentMismatchError,
	DisallowedContentTypeError,
	FileContentInspector,
	FileContentVerifier,
	SiteAllowedFileTypes,
)
from platform_core.version_check import update_with_version

TICKET_DOCTYPE = "HD Ticket"
# Helpdesk is a separate app (CC-P385, docs/decisions/0048-helpdesk-telephony-trial.md); the core never requires it.
HELPDESK_APP = "helpdesk"
COMMUNICATION_DOCTYPE = "Communication"
FILE_DOCTYPE = "File"
TRANSLATION_CONTEXT = "platform_core.support"
MAX_TICKET_ID_LENGTH = 140
MAX_SUBJECT_LENGTH = 140
MAX_MESSAGE_LENGTH = 20000
MAX_ATTACHMENTS_PER_REPLY = 20
# Upper bound of messages returned by `get_ticket`; the oldest messages come first.
MAX_TICKET_MESSAGES = 500
DEFAULT_TICKET_PAGE_LENGTH = 20
MAX_TICKET_PAGE_LENGTH = 50
CUSTOMER_EDITABLE_STATUSES = frozenset({"Open", "Closed"})
FILE_KEY_SUBFOLDER = ".support_file_keys"
DEFAULT_CUSTOMER_LANGUAGE = "en-GB"
DEFAULT_CUSTOMER_TIME_ZONE = "UTC"
FALLBACK_OPEN_LANGUAGES = frozenset({"en", "tr"})
SUPPORT_QUEUES_FILENAME = "support_queues.json"
DEFAULT_SUPPORT_QUEUES_FILE = Path(__file__).resolve().parent / "config" / SUPPORT_QUEUES_FILENAME
LOCALES_CONTRACT_FILENAME = "locales.json"
ALLOWED_CREATE_FIELDS = frozenset({"subject", "description"})
WEEKDAY_NAMES = (
	"monday",
	"tuesday",
	"wednesday",
	"thursday",
	"friday",
	"saturday",
	"sunday",
)
QUEUE_IDENTIFIER_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
LANGUAGE_TAG_PATTERN = re.compile(r"^([a-z]{2,3})(?:-([A-Z][a-z]{3}))?(?:-([A-Z]{2}|[0-9]{3}))?$")
TIME_ZONE_PATTERN = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+)+)$")
CLOCK_HHMM_PATTERN = re.compile(r"^([0-9]{2}):([0-9]{2})$")
TOP_LEVEL_QUEUE_CONFIG_KEYS = frozenset({"status", "default_queue", "fallback_languages", "queues"})
QUEUE_RULE_KEYS = frozenset(
	{"queue", "description", "languages", "time_zone", "working_days", "start_time", "end_time"}
)


class SupportQueueConfigError(ValueError):
	"""Raised when the support queue routing configuration file violates its contract."""


class DuplicateSupportQueueKeyError(SupportQueueConfigError):
	"""Raised when a JSON object in the support queue configuration file repeats a key."""


def _unique_json_pairs(raw_pairs: list[tuple[str, object]]) -> dict[str, object]:
	parsed_map: dict[str, object] = {}
	for pair_key, pair_content in raw_pairs:
		if pair_key in parsed_map:
			raise DuplicateSupportQueueKeyError(f"Support queue configuration repeats the key {pair_key!r}.")
		parsed_map[pair_key] = pair_content
	return parsed_map


def normalize_language_tag(raw_tag: object) -> tuple[str, str] | None:
	"""Normalize a BCP 47 tag into `(canonical_tag, lowercase_base_language)` or `None`."""
	if not isinstance(raw_tag, str) or not raw_tag.strip():
		return None
	tag_parts = raw_tag.strip().replace("_", "-").split("-")
	normalized_parts = [tag_parts[0].lower()]
	for segment in tag_parts[1:]:
		normalized_parts.append(segment.title() if len(segment) == 4 else segment.upper())
	candidate_tag = "-".join(normalized_parts)
	tag_match = LANGUAGE_TAG_PATTERN.fullmatch(candidate_tag)
	if tag_match is None:
		return None
	return candidate_tag, tag_match.group(1)


def is_valid_time_zone(raw_zone: object) -> bool:
	"""True when `raw_zone` is a valid IANA time zone name loadable by `ZoneInfo`."""
	if not isinstance(raw_zone, str) or not TIME_ZONE_PATTERN.fullmatch(raw_zone.strip()):
		return False
	try:
		ZoneInfo(raw_zone.strip())
	except (ValueError, KeyError, OSError):
		return False
	return True


def _parse_clock_minutes(raw_time: object, *, allow_end_of_day: bool) -> int:
	if not isinstance(raw_time, str):
		raise SupportQueueConfigError("Queue schedule times must be HH:MM strings.")
	clock_match = CLOCK_HHMM_PATTERN.fullmatch(raw_time.strip())
	if clock_match is None:
		raise SupportQueueConfigError(f"Invalid queue schedule time {raw_time!r}.")
	hours_num = int(clock_match.group(1), 10)
	minutes_num = int(clock_match.group(2), 10)
	if allow_end_of_day and hours_num == 24 and minutes_num == 0:
		return 24 * 60
	if hours_num > 23 or minutes_num > 59:
		raise SupportQueueConfigError(f"Out-of-range queue schedule time {raw_time!r}.")
	return hours_num * 60 + minutes_num


@dataclass(frozen=True, slots=True)
class CustomerLocaleProfile:
	"""Customer language and time zone resolved from user settings on the server."""

	language: str
	base_language: str
	time_zone: str


@dataclass(frozen=True, slots=True)
class SupportQueueRule:
	"""Working-hours and language rule for one follow-the-sun support queue."""

	queue: str
	description: str
	languages: tuple[str, ...]
	language_keys: frozenset[str]
	time_zone: str
	working_days: frozenset[str]
	start_minutes: int
	end_minutes: int

	def matches_language(self, language_code: str) -> bool:
		lowered = language_code.lower()
		base_code = lowered.split("-", 1)[0]
		return lowered in self.language_keys or base_code in self.language_keys

	def is_open_at(self, opened_at: datetime) -> bool:
		if not isinstance(opened_at, datetime) or opened_at.tzinfo is None or opened_at.utcoffset() is None:
			raise ValueError("Queue routing requires a timezone-aware datetime.")
		local_moment = opened_at.astimezone(ZoneInfo(self.time_zone))
		weekday_index = local_moment.weekday()
		weekday_name = WEEKDAY_NAMES[weekday_index]
		elapsed_seconds = (
			local_moment.hour * 3600
			+ local_moment.minute * 60
			+ local_moment.second
			+ (1 if local_moment.microsecond else 0)
		)
		start_seconds = self.start_minutes * 60
		end_seconds = self.end_minutes * 60
		if self.start_minutes < self.end_minutes:
			return weekday_name in self.working_days and start_seconds <= elapsed_seconds < end_seconds
		previous_weekday = WEEKDAY_NAMES[(weekday_index - 1) % 7]
		if weekday_name in self.working_days and elapsed_seconds >= start_seconds:
			return True
		return previous_weekday in self.working_days and elapsed_seconds < end_seconds


@dataclass(frozen=True, slots=True)
class SupportQueueConfig:
	"""Validated follow-the-sun queue routing configuration."""

	default_queue: str
	fallback_languages: tuple[str, ...]
	queues: tuple[SupportQueueRule, ...]


@dataclass(frozen=True, slots=True)
class QueueRoutingDecision:
	"""Selected support queue and the rule stage that chose it."""

	queue: str
	reason: str


def check_support_queue_config(raw_config: object) -> SupportQueueConfig:
	"""Validate parsed queue routing rules and construct a `SupportQueueConfig`."""
	if not isinstance(raw_config, Mapping):
		raise SupportQueueConfigError("Support queue configuration must be a JSON object.")
	unknown_top_keys = set(raw_config) - TOP_LEVEL_QUEUE_CONFIG_KEYS
	if unknown_top_keys:
		raise SupportQueueConfigError(
			f"Unknown top-level keys in support queue configuration: {sorted(unknown_top_keys)}."
		)
	default_queue = raw_config.get("default_queue")
	if not isinstance(default_queue, str) or not QUEUE_IDENTIFIER_PATTERN.fullmatch(default_queue):
		raise SupportQueueConfigError("default_queue must be a lowercase queue identifier.")

	raw_fallbacks = raw_config.get("fallback_languages", [])
	if not isinstance(raw_fallbacks, Sequence) or isinstance(raw_fallbacks, (str, bytes)):
		raise SupportQueueConfigError("fallback_languages must be a list of language tags.")
	fallback_languages: list[str] = []
	for lang_entry in raw_fallbacks:
		normalized_fallback = normalize_language_tag(lang_entry)
		if normalized_fallback is None:
			raise SupportQueueConfigError(f"Invalid fallback language {lang_entry!r}.")
		canonical_fallback = normalized_fallback[0].lower()
		if canonical_fallback not in fallback_languages:
			fallback_languages.append(canonical_fallback)

	raw_queues = raw_config.get("queues")
	if not isinstance(raw_queues, Sequence) or isinstance(raw_queues, (str, bytes)):
		raise SupportQueueConfigError("queues must be a list of queue rule objects.")
	queue_rules: list[SupportQueueRule] = []
	seen_queues: set[str] = set()
	for rule_entry in raw_queues:
		if not isinstance(rule_entry, Mapping) or set(rule_entry) != QUEUE_RULE_KEYS:
			raise SupportQueueConfigError(f"Each queue entry requires exact keys {sorted(QUEUE_RULE_KEYS)}.")
		queue_id = rule_entry["queue"]
		if not isinstance(queue_id, str) or not QUEUE_IDENTIFIER_PATTERN.fullmatch(queue_id):
			raise SupportQueueConfigError(f"Invalid queue identifier {queue_id!r}.")
		if queue_id in seen_queues:
			raise SupportQueueConfigError(f"Duplicate queue identifier {queue_id!r}.")
		seen_queues.add(queue_id)

		rule_description = rule_entry["description"]
		if not isinstance(rule_description, str) or not rule_description.strip():
			raise SupportQueueConfigError(f"Queue {queue_id!r} requires a non-empty description.")

		raw_languages = rule_entry["languages"]
		if (
			not isinstance(raw_languages, Sequence)
			or isinstance(raw_languages, (str, bytes))
			or not raw_languages
		):
			raise SupportQueueConfigError(f"Queue {queue_id!r} requires at least one language.")
		normalized_languages: list[str] = []
		for lang_entry in raw_languages:
			parsed_lang = normalize_language_tag(lang_entry)
			if parsed_lang is None:
				raise SupportQueueConfigError(
					f"Queue {queue_id!r} has an invalid language tag {lang_entry!r}."
				)
			normalized_languages.append(parsed_lang[0])

		zone_name = rule_entry["time_zone"]
		if not isinstance(zone_name, str) or not is_valid_time_zone(zone_name):
			raise SupportQueueConfigError(f"Queue {queue_id!r} has an invalid IANA time zone {zone_name!r}.")

		raw_days = rule_entry["working_days"]
		if not isinstance(raw_days, Sequence) or isinstance(raw_days, (str, bytes)) or not raw_days:
			raise SupportQueueConfigError(f"Queue {queue_id!r} requires at least one working day.")
		seen_days: set[str] = set()
		for day_entry in raw_days:
			if not isinstance(day_entry, str) or day_entry not in WEEKDAY_NAMES:
				raise SupportQueueConfigError(f"Queue {queue_id!r} has an invalid working day {day_entry!r}.")
			if day_entry in seen_days:
				raise SupportQueueConfigError(f"Queue {queue_id!r} repeats working day {day_entry!r}.")
			seen_days.add(day_entry)

		start_minutes = _parse_clock_minutes(rule_entry["start_time"], allow_end_of_day=False)
		end_minutes = _parse_clock_minutes(rule_entry["end_time"], allow_end_of_day=True)
		if start_minutes == end_minutes:
			raise SupportQueueConfigError(f"Queue {queue_id!r} cannot have equal start_time and end_time.")

		queue_rules.append(
			SupportQueueRule(
				queue=queue_id,
				description=rule_description.strip(),
				languages=tuple(normalized_languages),
				language_keys=frozenset(tag.lower() for tag in normalized_languages),
				time_zone=zone_name.strip(),
				working_days=frozenset(seen_days),
				start_minutes=start_minutes,
				end_minutes=end_minutes,
			)
		)

	return SupportQueueConfig(
		default_queue=default_queue,
		fallback_languages=tuple(fallback_languages),
		queues=tuple(queue_rules),
	)


def load_support_queue_config(raw_json_text: str) -> SupportQueueConfig:
	"""Parse and validate JSON text of a support queue configuration file."""
	if not isinstance(raw_json_text, str):
		raise SupportQueueConfigError("Support queue configuration text must be a string.")
	try:
		parsed_document = json.loads(raw_json_text, object_pairs_hook=_unique_json_pairs)
	except json.JSONDecodeError as decode_error:
		raise SupportQueueConfigError("Support queue configuration is not valid JSON.") from decode_error
	return check_support_queue_config(parsed_document)


def read_support_queue_config_file(path: Path = DEFAULT_SUPPORT_QUEUES_FILE) -> SupportQueueConfig:
	"""Read and validate a support queue configuration JSON file from disk."""
	return load_support_queue_config(Path(path).read_text(encoding="utf-8"))


def _translate(message: str) -> str:
	return frappe._(message, context=TRANSLATION_CONTEXT)


def _deny_access(message: str = "Not permitted.") -> NoReturn:
	frappe.throw(_translate(message), frappe.PermissionError)


def _reject_validation(message: str) -> NoReturn:
	frappe.throw(_translate(message), frappe.ValidationError)


class SupportUnavailableError(frappe.ValidationError):
	"""Raised when the separate Helpdesk app is not installed on the tenant site (HTTP 503)."""

	http_status_code = 503


def require_helpdesk_installed() -> None:
	"""Stop a support request with `SupportUnavailableError` when Helpdesk is not installed."""
	# A site that only carries the `HD Ticket` DocType (for example a migrated copy) keeps working.
	if not frappe.db.exists("DocType", TICKET_DOCTYPE) and HELPDESK_APP not in frappe.get_installed_apps():
		frappe.throw(
			_translate("Helpdesk is not installed on this site. Support tickets are unavailable."),
			SupportUnavailableError,
		)


def _clean_identifier(raw_text: object, *, max_length: int = MAX_TICKET_ID_LENGTH) -> str:
	if not isinstance(raw_text, str):
		return ""
	trimmed = raw_text.strip()
	if not trimmed or len(trimmed) > max_length or "\x00" in trimmed or "/" in trimmed or "\\" in trimmed:
		return ""
	return trimmed


@dataclass(frozen=True, slots=True)
class TenantSupportScope:
	"""Verified server-side company, site and authenticated user context."""

	company: str
	site: str
	user: str


@dataclass(frozen=True, slots=True)
class SupportTicketRecord:
	"""Snapshot of a Helpdesk ticket verified against tenant company and site metadata."""

	name: str
	company: str
	site: str
	subject: str
	description: str
	status: str
	modified: str
	raised_by: str = ""
	customer_language: str = ""
	customer_time_zone: str = ""
	support_queue: str = ""
	app_version: str = ""

	def to_dict(self) -> dict[str, object]:
		return {
			"name": self.name,
			"subject": self.subject,
			"description": self.description,
			"status": self.status,
			"company": self.company,
			"site": self.site,
			"raised_by": self.raised_by,
			"customer_language": self.customer_language,
			"customer_time_zone": self.customer_time_zone,
			"support_queue": self.support_queue,
			"app_version": self.app_version,
			"version": self.modified,
		}

	def to_summary_dict(self) -> dict[str, object]:
		"""List row without the ticket body; `get_ticket` returns the full ticket."""
		return {
			"name": self.name,
			"subject": self.subject,
			"status": self.status,
			"company": self.company,
			"site": self.site,
			"raised_by": self.raised_by,
			"app_version": self.app_version,
			"version": self.modified,
		}


@dataclass(frozen=True, slots=True)
class TicketReplyRecord:
	"""Customer reply recorded against a Helpdesk ticket."""

	name: str
	ticket: str
	message: str
	author: str
	attachments: tuple[str, ...] = ()

	def to_dict(self) -> dict[str, object]:
		return {
			"name": self.name,
			"ticket": self.ticket,
			"message": self.message,
			"author": self.author,
			"attachments": list(self.attachments),
		}


@dataclass(frozen=True, slots=True)
class SupportMessageRecord:
	"""Public message of a Helpdesk ticket conversation; internal comments are never included."""

	name: str
	author_role: str
	content: str
	sent_at: str

	def to_dict(self) -> dict[str, object]:
		return {
			"name": self.name,
			"author_role": self.author_role,
			"content": self.content,
			"sent_at": self.sent_at,
		}


class SupportScopeGateway(Protocol):
	"""Server-side company, site, membership and ticket permission collaborator."""

	def require_scope(self) -> TenantSupportScope:
		"""Verify active site, company membership and Helpdesk availability."""

	def require_create_scope(self) -> TenantSupportScope:
		"""Verify active scope plus create permission on `HD Ticket`."""

	def require_ticket_access(self, ticket_name: str) -> TenantSupportScope:
		"""Verify active scope plus read and write permission on `ticket_name`."""


class CustomerLocaleReader(Protocol):
	"""Collaborator reading a customer's language and time zone from user settings."""

	def read_customer_locale(self, user: str) -> CustomerLocaleProfile:
		"""Resolve the BCP 47 language tag and IANA time zone of `user`."""


class OpenLanguageDirectory(Protocol):
	"""Collaborator returning the set of open base language codes."""

	def open_languages(self) -> frozenset[str]:
		"""Return lowercase ISO 639 codes of currently open product languages."""


class SupportQueueConfigSource(Protocol):
	"""Collaborator loading the site's support queue routing configuration."""

	def load_config(self) -> SupportQueueConfig:
		"""Return validated follow-the-sun support queue rules."""


class SupportClock(Protocol):
	"""Clock collaborator providing the current UTC instant for working-hours checks."""

	def now(self) -> datetime:
		"""Return the current timezone-aware datetime."""


class HelpdeskTicketGateway(Protocol):
	"""Helpdesk persistence collaborator injected into `CustomerSupportService`."""

	def create_ticket(
		self,
		*,
		scope: TenantSupportScope,
		subject: str,
		description: str,
		customer_language: str,
		customer_time_zone: str,
		support_queue: str,
	) -> SupportTicketRecord:
		"""Persist a new company support ticket with customer locale and routed queue."""

	def read_ticket(self, ticket_name: str) -> SupportTicketRecord | None:
		"""Return ticket metadata for `ticket_name`, or `None` when absent."""

	def list_tickets(
		self,
		*,
		scope: TenantSupportScope,
		start: int,
		limit: int,
	) -> tuple[SupportTicketRecord, ...]:
		"""Return up to `limit` readable tickets of `scope`'s company and site, newest first."""

	def list_messages(self, ticket_name: str) -> tuple[SupportMessageRecord, ...]:
		"""Return the customer and team messages of `ticket_name` in time order."""

	def verify_private_attachments(
		self,
		ticket_name: str,
		attachment_ids: Sequence[str],
	) -> tuple[str, ...]:
		"""Verify that each file identifier is a private File attached to `ticket_name`."""

	def create_reply(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		message: str,
		attachments: tuple[str, ...],
	) -> TicketReplyRecord:
		"""Record a customer reply on `ticket_name` in Helpdesk."""

	def update_ticket_with_version(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		version: str,
		changes: dict[str, str],
	) -> dict[str, str]:
		"""Apply `changes` to `ticket_name` only when `version` matches current `modified`."""


class ChunkUploadKeyStore(Protocol):
	"""Maps a client `(site, company, user, ticket, file_key)` tuple to an `upload_id`."""

	def resolve_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> str | None:
		"""Return the open `upload_id` bound to `file_key`, if any."""

	def bind_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
		upload_id: str,
	) -> None:
		"""Bind `file_key` to `upload_id` for subsequent chunks."""

	def remove_binding(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> None:
		"""Delete any binding for `file_key` after completion or rejection."""


class FrappeSupportScopeGateway:
	"""Production `SupportScopeGateway` enforcing site guard, company membership and permissions."""

	def require_scope(self) -> TenantSupportScope:
		verify_current_request(after_auth=True)
		session = getattr(frappe.local, "session", None)
		raw_user = (
			getattr(session, "user", None) if session is not None else getattr(frappe.session, "user", None)
		)
		user = str(raw_user or "").strip()
		site = normalize_site_name(getattr(frappe.local, "site", None))
		company = site_membership.site_organization()
		if not user or user == "Guest" or not site or not company:
			_deny_access()
		if user != "Administrator" and not site_membership.active_membership(user, company):
			_deny_access()
		require_helpdesk_installed()
		return TenantSupportScope(company=company, site=site, user=user)

	def require_create_scope(self) -> TenantSupportScope:
		scope = self.require_scope()
		if not bool(frappe.has_permission(TICKET_DOCTYPE, "create", user=scope.user)):
			_deny_access()
		return scope

	def require_ticket_access(self, ticket_name: str) -> TenantSupportScope:
		scope = self.require_scope()
		readable = bool(frappe.has_permission(TICKET_DOCTYPE, "read", doc=ticket_name, user=scope.user))
		writable = bool(frappe.has_permission(TICKET_DOCTYPE, "write", doc=ticket_name, user=scope.user))
		if not (readable and writable):
			_deny_access()
		return scope


class FrappeCustomerLocaleReader:
	"""Production `CustomerLocaleReader` reading `User.language` and `User.time_zone`."""

	def __init__(
		self,
		*,
		default_language: str = DEFAULT_CUSTOMER_LANGUAGE,
		default_time_zone: str = DEFAULT_CUSTOMER_TIME_ZONE,
	) -> None:
		parsed_default = normalize_language_tag(default_language)
		if parsed_default is None:
			raise ValueError("default_language must be a valid BCP 47 language tag.")
		if not is_valid_time_zone(default_time_zone):
			raise ValueError("default_time_zone must be a valid IANA time zone.")
		self._default_language_tag, self._default_base_language = parsed_default
		self._default_time_zone = default_time_zone.strip()

	def _resolve_language(self, user: str) -> tuple[str, str]:
		database = getattr(frappe, "db", None)
		user_language = (
			database.get_value("User", user, "language")
			if database is not None and callable(getattr(database, "get_value", None))
			else None
		)
		if isinstance(user_language, str) and user_language.strip():
			parsed_user_lang = normalize_language_tag(user_language)
			if parsed_user_lang is not None:
				return parsed_user_lang
			return "und", "und"

		tenant_language = (
			database.get_single_value("System Settings", "language")
			if database is not None and callable(getattr(database, "get_single_value", None))
			else None
		)
		parsed_tenant_lang = normalize_language_tag(tenant_language)
		if parsed_tenant_lang is not None:
			return parsed_tenant_lang
		return self._default_language_tag, self._default_base_language

	def _resolve_time_zone(self, user: str) -> str:
		database = getattr(frappe, "db", None)
		user_zone = (
			database.get_value("User", user, "time_zone")
			if database is not None and callable(getattr(database, "get_value", None))
			else None
		)
		if isinstance(user_zone, str) and is_valid_time_zone(user_zone):
			return user_zone.strip()

		tenant_zone = (
			database.get_single_value("System Settings", "time_zone")
			if database is not None and callable(getattr(database, "get_single_value", None))
			else None
		)
		if isinstance(tenant_zone, str) and is_valid_time_zone(tenant_zone):
			return tenant_zone.strip()

		frappe_utils_mod = getattr(frappe, "utils", None)
		system_tz_fn = getattr(frappe_utils_mod, "get_system_timezone", None)
		if callable(system_tz_fn):
			system_zone = system_tz_fn()
			if isinstance(system_zone, str) and is_valid_time_zone(system_zone):
				return system_zone.strip()
		return self._default_time_zone

	def read_customer_locale(self, user: str) -> CustomerLocaleProfile:
		language_tag, base_language = self._resolve_language(user)
		return CustomerLocaleProfile(
			language=language_tag,
			base_language=base_language,
			time_zone=self._resolve_time_zone(user),
		)


class ContractOpenLanguageDirectory:
	"""Reads `open_languages` from `contracts/locales.json`, falling back only in isolated wheels."""

	def __init__(self, contract_path: Path | None = None) -> None:
		self._contract_path = contract_path

	def _locate_contract(self) -> Path | None:
		if self._contract_path is not None:
			return self._contract_path if self._contract_path.is_file() else None
		here = Path(__file__).resolve()
		for ancestor in (here.parents[1], here.parents[3]):
			candidate = ancestor / "contracts" / LOCALES_CONTRACT_FILENAME
			if candidate.is_file():
				return candidate
		return None

	def open_languages(self) -> frozenset[str]:
		located = self._locate_contract()
		if located is None:
			return FALLBACK_OPEN_LANGUAGES
		contract_doc = json.loads(located.read_text(encoding="utf-8"))
		raw_list = contract_doc.get("open_languages", [])
		return frozenset(
			str(code).strip().lower() for code in raw_list if isinstance(code, str) and str(code).strip()
		)


class FileSupportQueueConfigLoader:
	"""Loads `SupportQueueConfig` from the site's `support_queues.json` or the bundled config file."""

	def __init__(
		self,
		config_path: Path | Callable[[], Path] | None = None,
	) -> None:
		self._config_path = config_path

	def _resolve_path(self) -> Path:
		if callable(self._config_path):
			candidate_path = Path(self._config_path())
			if candidate_path.is_file():
				return candidate_path
			return DEFAULT_SUPPORT_QUEUES_FILE
		if isinstance(self._config_path, Path):
			return self._config_path
		active_site = getattr(getattr(frappe, "local", None), "site", None)
		site_path_fn = getattr(frappe, "get_site_path", None)
		if active_site and callable(site_path_fn):
			try:
				site_candidate = Path(site_path_fn(SUPPORT_QUEUES_FILENAME))
			except Exception:
				site_candidate = None
			if site_candidate is not None and site_candidate.is_file():
				return site_candidate
		return DEFAULT_SUPPORT_QUEUES_FILE

	def load_config(self) -> SupportQueueConfig:
		return read_support_queue_config_file(self._resolve_path())


class SystemSupportClock:
	"""Production UTC clock collaborator for queue working-hours evaluation."""

	def now(self) -> datetime:
		return datetime.now(UTC)


class SupportQueueRouter:
	"""Follow-the-sun queue selector driven by open languages and queue working-hours rules."""

	def __init__(
		self,
		*,
		config_source: SupportQueueConfigSource,
		language_directory: OpenLanguageDirectory,
	) -> None:
		if config_source is None or language_directory is None:
			raise TypeError("SupportQueueRouter requires config_source and language_directory.")
		self._config_source = config_source
		self._language_directory = language_directory

	def route(
		self,
		locale_profile: CustomerLocaleProfile,
		*,
		opened_at: datetime,
	) -> QueueRoutingDecision:
		if not isinstance(opened_at, datetime) or opened_at.tzinfo is None or opened_at.utcoffset() is None:
			raise ValueError("SupportQueueRouter.route requires a timezone-aware opened_at datetime.")
		config = self._config_source.load_config()
		open_codes = self._language_directory.open_languages()
		if locale_profile.base_language not in open_codes:
			return QueueRoutingDecision(
				queue=config.default_queue,
				reason="language_not_open",
			)

		for queue_rule in config.queues:
			if queue_rule.matches_language(locale_profile.language) and queue_rule.is_open_at(opened_at):
				return QueueRoutingDecision(
					queue=queue_rule.queue,
					reason="language_match",
				)

		for fallback_code in config.fallback_languages:
			fallback_base = fallback_code.split("-", 1)[0]
			if fallback_base not in open_codes or fallback_base == locale_profile.base_language:
				continue
			for queue_rule in config.queues:
				if queue_rule.matches_language(fallback_code) and queue_rule.is_open_at(opened_at):
					return QueueRoutingDecision(
						queue=queue_rule.queue,
						reason="follow_the_sun_fallback",
					)

		return QueueRoutingDecision(
			queue=config.default_queue,
			reason="default_fallback",
		)


class SupportUploadAccessGateway:
	"""`UploadAccessGateway` enforcing private ticket attachments and `upload_guard` verification."""

	def __init__(
		self,
		*,
		scope_gateway: SupportScopeGateway,
		helpdesk_gateway: HelpdeskTicketGateway,
		content_verifier: FileContentVerifier | None = None,
	) -> None:
		if scope_gateway is None or helpdesk_gateway is None:
			raise TypeError("SupportUploadAccessGateway requires scope_gateway and helpdesk_gateway.")
		self._scope_gateway = scope_gateway
		self._helpdesk_gateway = helpdesk_gateway
		self._content_verifier = content_verifier or FileContentVerifier(
			SiteAllowedFileTypes(),
			FileContentInspector(),
		)

	def active_site(self) -> str:
		return normalize_site_name(getattr(frappe.local, "site", None))

	def current_user(self) -> str:
		session = getattr(frappe.local, "session", None)
		raw_user = (
			getattr(session, "user", None) if session is not None else getattr(frappe.session, "user", None)
		)
		return str(raw_user or "Guest")

	def max_file_size(self) -> int:
		return access_files.get_max_file_size()

	def deny(self, message: str) -> NoReturn:
		frappe.throw(frappe._(message, context=access_files.TRANSLATION_CONTEXT), frappe.PermissionError)

	def reject_input(self, message: str, *format_args: object) -> NoReturn:
		translated = frappe._(message, context=access_files.TRANSLATION_CONTEXT)
		if format_args:
			translated = translated.format(*format_args)
		frappe.throw(translated, frappe.ValidationError)

	def authorize_upload(
		self,
		*,
		company_site: str,
		user: str,
		is_private: bool,
		attached_to_doctype: str | None,
		attached_to_name: str | None,
	) -> None:
		if not is_private:
			_deny_access()
		if attached_to_doctype != TICKET_DOCTYPE or not attached_to_name:
			_deny_access()
		scope = self._scope_gateway.require_ticket_access(attached_to_name)
		if normalize_site_name(company_site) != scope.site or user != scope.user:
			_deny_access()
		ticket_record = self._helpdesk_gateway.read_ticket(attached_to_name)
		if (
			ticket_record is None
			or ticket_record.company != scope.company
			or normalize_site_name(ticket_record.site) != scope.site
		):
			_deny_access()

	def verify_file_content(self, *, file_name: str, content: bytes) -> None:
		from frappe.core.doctype.file.exceptions import FileTypeNotAllowed

		try:
			self._content_verifier.verify(file_name, content)
		except ContentMismatchError:
			extension = os.path.splitext(file_name or "")[1].lstrip(".").upper()
			frappe.throw(
				_translate("The content of the file does not match the {0} file type.").format(extension),
				FileTypeNotAllowed,
			)
		except DisallowedContentTypeError as disallowed:
			frappe.throw(
				_translate("The {0} file type is not allowed.").format(disallowed.detected_type),
				FileTypeNotAllowed,
			)


class DirectoryChunkUploadKeyStore:
	"""Stores temporary `(site, company, user, ticket, file_key) -> upload_id` bindings on disk."""

	def __init__(self, directory_resolver: Callable[[], Path] | None = None) -> None:
		self._directory_resolver = directory_resolver or self._default_directory

	@staticmethod
	def _default_directory() -> Path:
		return Path(frappe.get_site_path("private", access_files.UPLOAD_FOLDER))

	def _binding_path(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> Path:
		raw_material = "\n".join((scope.site, scope.company, scope.user, ticket_name, file_key))
		binding_digest = hashlib.sha256(raw_material.encode("utf-8")).hexdigest()
		base_dir = (self._directory_resolver().resolve() / FILE_KEY_SUBFOLDER).resolve()
		return base_dir / f"{binding_digest}.json"

	def resolve_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> str | None:
		binding_file = self._binding_path(scope=scope, ticket_name=ticket_name, file_key=file_key)
		if not binding_file.is_file():
			return None
		try:
			payload = json.loads(binding_file.read_text(encoding="utf-8"))
		except (OSError, ValueError):
			return None
		candidate_id = payload.get("upload_id") if isinstance(payload, dict) else None
		if isinstance(candidate_id, str) and access_files.UPLOAD_ID_PATTERN.fullmatch(candidate_id):
			return candidate_id
		return None

	def bind_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
		upload_id: str,
	) -> None:
		binding_file = self._binding_path(scope=scope, ticket_name=ticket_name, file_key=file_key)
		parent_dir = binding_file.parent
		parent_dir.mkdir(parents=True, exist_ok=True)
		staging_file = parent_dir / f".part-{uuid4().hex}"
		encoded = json.dumps({"upload_id": upload_id}, separators=(",", ":")).encode("utf-8")
		try:
			staging_file.write_bytes(encoded)
			os.replace(staging_file, binding_file)
		except BaseException:
			if staging_file.exists():
				staging_file.unlink(missing_ok=True)
			raise

	def remove_binding(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> None:
		binding_file = self._binding_path(scope=scope, ticket_name=ticket_name, file_key=file_key)
		if binding_file.exists():
			binding_file.unlink(missing_ok=True)


class FrappeHelpdeskTicketGateway:
	"""Production `HelpdeskTicketGateway` backed by Helpdesk `HD Ticket` and `File` records."""

	@staticmethod
	def _snapshot_from_doc(doc) -> SupportTicketRecord:
		return SupportTicketRecord(
			name=str(doc.name),
			company=str(getattr(doc, "custom_platform_company", "") or ""),
			site=normalize_site_name(getattr(doc, "custom_platform_site", "") or ""),
			subject=str(getattr(doc, "subject", "") or ""),
			description=str(getattr(doc, "description", "") or ""),
			status=str(getattr(doc, "status", "") or "Open"),
			modified=str(getattr(doc, "modified", "") or ""),
			raised_by=str(getattr(doc, "raised_by", "") or ""),
			customer_language=str(getattr(doc, "custom_plt_customer_language", "") or ""),
			customer_time_zone=str(getattr(doc, "custom_plt_customer_time_zone", "") or ""),
			support_queue=str(getattr(doc, "custom_plt_support_queue", "") or ""),
			app_version=str(getattr(doc, "custom_platform_version", "") or ""),
		)

	def create_ticket(
		self,
		*,
		scope: TenantSupportScope,
		subject: str,
		description: str,
		customer_language: str,
		customer_time_zone: str,
		support_queue: str,
	) -> SupportTicketRecord:
		ticket_doc = frappe.get_doc(
			{
				"doctype": TICKET_DOCTYPE,
				"subject": subject,
				"description": description,
				"status": "Open",
				"raised_by": scope.user,
				"custom_platform_company": scope.company,
				"custom_platform_site": scope.site,
				"custom_plt_customer_language": customer_language,
				"custom_plt_customer_time_zone": customer_time_zone,
				"custom_plt_support_queue": support_queue,
				"custom_platform_version": platform_core.__version__,
			}
		)
		check_perm_fn = getattr(ticket_doc, "check_permission", None)
		if callable(check_perm_fn):
			check_perm_fn("create")
		inserted_doc = ticket_doc.insert()
		persisted_doc = inserted_doc if inserted_doc is not None else ticket_doc
		return self._snapshot_from_doc(persisted_doc)

	def read_ticket(self, ticket_name: str) -> SupportTicketRecord | None:
		if not frappe.db.exists(TICKET_DOCTYPE, ticket_name):
			return None
		doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
		return self._snapshot_from_doc(doc)

	def list_tickets(
		self,
		*,
		scope: TenantSupportScope,
		start: int,
		limit: int,
	) -> tuple[SupportTicketRecord, ...]:
		# `get_list` keeps Helpdesk's own record permissions on top of the tenant filters.
		rows = frappe.get_list(
			TICKET_DOCTYPE,
			filters={"custom_platform_company": scope.company, "custom_platform_site": scope.site},
			fields=[
				"name",
				"subject",
				"status",
				"modified",
				"raised_by",
				"custom_platform_company",
				"custom_platform_site",
				"custom_platform_version",
			],
			order_by="creation desc, name desc",
			start=start,
			page_length=limit,
		)
		return tuple(self._snapshot_from_doc(frappe._dict(row)) for row in rows)

	def list_messages(self, ticket_name: str) -> tuple[SupportMessageRecord, ...]:
		# Helpdesk v16.4.0 stores agent replies (`reply_via_agent`, "Sent") and customer replies
		# (`create_communication_via_contact`, "Received") as Communication records of type
		# "Communication". Comments and automated messages are other types and stay internal.
		rows = frappe.get_all(
			COMMUNICATION_DOCTYPE,
			filters={
				"reference_doctype": TICKET_DOCTYPE,
				"reference_name": ticket_name,
				"communication_type": "Communication",
			},
			fields=["name", "sent_or_received", "content", "creation"],
			order_by="creation asc",
			limit=MAX_TICKET_MESSAGES,
		)
		return tuple(
			SupportMessageRecord(
				name=str(row.get("name") or ""),
				author_role="team" if row.get("sent_or_received") == "Sent" else "customer",
				content=str(row.get("content") or ""),
				sent_at=str(row.get("creation") or ""),
			)
			for row in rows
		)

	def verify_private_attachments(
		self,
		ticket_name: str,
		attachment_ids: Sequence[str],
	) -> tuple[str, ...]:
		verified: list[str] = []
		for file_id in attachment_ids:
			if not frappe.db.exists(FILE_DOCTYPE, file_id):
				_deny_access()
			file_doc = frappe.get_doc(FILE_DOCTYPE, file_id)
			if (
				not bool(file_doc.get("is_private"))
				or file_doc.get("attached_to_doctype") != TICKET_DOCTYPE
				or str(file_doc.get("attached_to_name") or "") != ticket_name
				or not frappe.has_permission(FILE_DOCTYPE, "read", doc=file_doc)
			):
				_deny_access()
			verified.append(str(file_doc.name))
		return tuple(verified)

	def create_reply(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		message: str,
		attachments: tuple[str, ...],
	) -> TicketReplyRecord:
		ticket_doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
		if (
			str(getattr(ticket_doc, "custom_platform_company", "") or "") != scope.company
			or normalize_site_name(getattr(ticket_doc, "custom_platform_site", "") or "") != scope.site
		):
			_deny_access()
		ticket_doc.check_permission("write")

		escaped_body = html.escape(message, quote=True)
		contact_reply = getattr(ticket_doc, "create_communication_via_contact", None)
		if callable(contact_reply):
			created_entry = contact_reply(escaped_body)
			reply_name = str(getattr(created_entry, "name", "") or uuid4().hex)
		else:
			comment_doc = ticket_doc.add_comment("Comment", text=escaped_body)
			reply_name = str(getattr(comment_doc, "name", "") or uuid4().hex)

		return TicketReplyRecord(
			name=reply_name,
			ticket=str(ticket_doc.name),
			message=message,
			author=scope.user,
			attachments=attachments,
		)

	def update_ticket_with_version(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		version: str,
		changes: dict[str, str],
	) -> dict[str, str]:
		snapshot = self.read_ticket(ticket_name)
		if (
			snapshot is None
			or snapshot.company != scope.company
			or normalize_site_name(snapshot.site) != scope.site
		):
			_deny_access()

		def verify_locked_ticket(locked_doc, requested_changes: dict[str, str]) -> dict[str, str]:
			if (
				str(getattr(locked_doc, "custom_platform_company", "") or "") != scope.company
				or normalize_site_name(getattr(locked_doc, "custom_platform_site", "") or "") != scope.site
			):
				_deny_access()
			return requested_changes

		return update_with_version(
			TICKET_DOCTYPE,
			ticket_name,
			version,
			changes,
			prepare=verify_locked_ticket,
		)


class CustomerSupportService:
	"""Domain coordinator for ticket creation, replies, private attachments and versioned updates."""

	def __init__(
		self,
		*,
		scope_gateway: SupportScopeGateway,
		helpdesk_gateway: HelpdeskTicketGateway,
		upload_service: access_files.ResumableUploadService,
		idempotency_service: write_guard.WriteIdempotencyService,
		chunk_store: access_files.UploadChunkStore | None = None,
		file_key_store: ChunkUploadKeyStore | None = None,
		locale_reader: CustomerLocaleReader | None = None,
		queue_router: SupportQueueRouter | None = None,
		clock: SupportClock | None = None,
	) -> None:
		if (
			scope_gateway is None
			or helpdesk_gateway is None
			or upload_service is None
			or idempotency_service is None
		):
			raise TypeError(
				"CustomerSupportService requires scope_gateway, helpdesk_gateway, upload_service and idempotency_service."
			)
		self._scope_gateway = scope_gateway
		self._helpdesk_gateway = helpdesk_gateway
		self._upload_service = upload_service
		self._idempotency_service = idempotency_service
		self._chunk_store = chunk_store
		self._file_key_store = file_key_store
		self._locale_reader: CustomerLocaleReader = (
			FrappeCustomerLocaleReader() if locale_reader is None else locale_reader
		)
		self._queue_router: SupportQueueRouter = (
			SupportQueueRouter(
				config_source=FileSupportQueueConfigLoader(),
				language_directory=ContractOpenLanguageDirectory(),
			)
			if queue_router is None
			else queue_router
		)
		self._clock: SupportClock = SystemSupportClock() if clock is None else clock

	def create_ticket(
		self,
		*,
		subject: str,
		description: str,
		idempotency_key: str | None = None,
		request_payload: Mapping[str, object] | None = None,
	) -> dict[str, object]:
		scope = self._scope_gateway.require_create_scope()
		if request_payload is not None:
			unexpected_fields = set(request_payload) - ALLOWED_CREATE_FIELDS
			if unexpected_fields:
				_reject_validation("Unexpected ticket fields are not allowed.")
		if not isinstance(subject, str) or "\x00" in subject or not subject.strip():
			_reject_validation("Enter a valid ticket subject.")
		clean_subject = subject.strip()
		if len(clean_subject) > MAX_SUBJECT_LENGTH:
			_reject_validation("Enter a valid ticket subject.")
		if not isinstance(description, str) or "\x00" in description or not description.strip():
			_reject_validation("Enter a valid ticket description.")
		clean_description = description.strip()
		if len(clean_description) > MAX_MESSAGE_LENGTH:
			_reject_validation("Enter a valid ticket description.")

		effective_payload = (
			dict(request_payload)
			if request_payload is not None
			else {
				"subject": clean_subject,
				"description": clean_description,
			}
		)

		def perform_create() -> dict[str, object]:
			locale_profile = self._locale_reader.read_customer_locale(scope.user)
			opened_moment = self._clock.now()
			routing_decision = self._queue_router.route(locale_profile, opened_at=opened_moment)
			created_ticket = self._helpdesk_gateway.create_ticket(
				scope=scope,
				subject=clean_subject,
				description=clean_description,
				customer_language=locale_profile.language,
				customer_time_zone=locale_profile.time_zone,
				support_queue=routing_decision.queue,
			)
			return created_ticket.to_dict()

		created_response = self._idempotency_service.execute(
			organization=scope.site,
			account=scope.user,
			operation="platform_core.api.support.create_ticket",
			key=idempotency_key,
			payload=effective_payload,
			action=perform_create,
		)
		return dict(created_response)  # type: ignore[arg-type]

	def _require_owned_ticket(self, raw_ticket: object) -> tuple[TenantSupportScope, SupportTicketRecord]:
		scope = self._scope_gateway.require_scope()
		clean_ticket = _clean_identifier(raw_ticket)
		if not clean_ticket:
			_reject_validation("Enter a valid support ticket identifier.")
		self._scope_gateway.require_ticket_access(clean_ticket)
		ticket_record = self._helpdesk_gateway.read_ticket(clean_ticket)
		if (
			ticket_record is None
			or ticket_record.company != scope.company
			or normalize_site_name(ticket_record.site) != scope.site
		):
			_deny_access()
		return scope, ticket_record

	@staticmethod
	def _normalize_attachments(raw_attachments: object) -> tuple[str, ...]:
		if raw_attachments is None:
			return ()
		parsed_list: object = raw_attachments
		if isinstance(raw_attachments, str):
			trimmed = raw_attachments.strip()
			if not trimmed:
				return ()
			try:
				parsed_list = json.loads(trimmed)
			except ValueError:
				_reject_validation("Attachment list is not valid.")
		if not isinstance(parsed_list, (list, tuple)):
			_reject_validation("Attachment list is not valid.")
		if len(parsed_list) > MAX_ATTACHMENTS_PER_REPLY:
			_reject_validation("Attachment list is not valid.")
		normalized: list[str] = []
		seen_ids: set[str] = set()
		for raw_id in parsed_list:
			clean_id = _clean_identifier(raw_id)
			if not clean_id:
				_reject_validation("Attachment list is not valid.")
			if clean_id not in seen_ids:
				seen_ids.add(clean_id)
				normalized.append(clean_id)
		return tuple(normalized)

	@staticmethod
	def _page_number(raw_number: object, *, minimum: int, maximum: int | None = None) -> int:
		if isinstance(raw_number, bool):
			_reject_validation("Enter a valid ticket page.")
		if isinstance(raw_number, str) and raw_number.strip().isdigit():
			raw_number = int(raw_number.strip(), 10)
		if (
			not isinstance(raw_number, int)
			or raw_number < minimum
			or (maximum is not None and raw_number > maximum)
		):
			_reject_validation("Enter a valid ticket page.")
		return raw_number

	def list_tickets(
		self,
		*,
		start: object = 0,
		page_length: object = DEFAULT_TICKET_PAGE_LENGTH,
	) -> dict[str, object]:
		"""Return one page of the caller's readable company tickets on this site, newest first."""
		scope = self._scope_gateway.require_scope()
		if not bool(frappe.has_permission(TICKET_DOCTYPE, "read", user=scope.user)):
			_deny_access()
		first_row = self._page_number(start, minimum=0)
		row_count = self._page_number(page_length, minimum=1, maximum=MAX_TICKET_PAGE_LENGTH)
		# Read one extra row to tell the caller whether another page exists.
		records = self._helpdesk_gateway.list_tickets(scope=scope, start=first_row, limit=row_count + 1)
		owned = [
			record
			for record in records
			if record.company == scope.company and normalize_site_name(record.site) == scope.site
		]
		return {
			"tickets": [record.to_summary_dict() for record in owned[:row_count]],
			"start": first_row,
			"page_length": row_count,
			"has_more": len(records) > row_count,
		}

	def get_ticket(self, *, ticket: str) -> dict[str, object]:
		"""Return the owned company ticket with its customer and team messages."""
		_scope, ticket_record = self._require_owned_ticket(ticket)
		messages = self._helpdesk_gateway.list_messages(ticket_record.name)
		return {**ticket_record.to_dict(), "messages": [message.to_dict() for message in messages]}

	def add_reply(
		self,
		*,
		ticket: str,
		message: str,
		attachments: Sequence[str] | str | None = None,
		idempotency_key: str | None = None,
		request_payload: Mapping[str, object] | None = None,
	) -> dict[str, object]:
		scope, ticket_record = self._require_owned_ticket(ticket)
		if not isinstance(message, str) or "\x00" in message or not message.strip():
			_reject_validation("Enter a reply message.")
		clean_message = message.strip()
		if len(clean_message) > MAX_MESSAGE_LENGTH:
			_reject_validation("Reply message is too long.")

		attachment_ids = self._normalize_attachments(attachments)
		verified_attachments = (
			self._helpdesk_gateway.verify_private_attachments(ticket_record.name, attachment_ids)
			if attachment_ids
			else ()
		)

		effective_payload = (
			dict(request_payload)
			if request_payload is not None
			else {
				"ticket": ticket_record.name,
				"message": clean_message,
				"attachments": list(verified_attachments),
			}
		)

		def perform_reply() -> dict[str, object]:
			created = self._helpdesk_gateway.create_reply(
				scope=scope,
				ticket_name=ticket_record.name,
				message=clean_message,
				attachments=verified_attachments,
			)
			return created.to_dict()

		replied = self._idempotency_service.execute(
			organization=scope.site,
			account=scope.user,
			operation="platform_core.api.support.add_reply",
			key=idempotency_key,
			payload=effective_payload,
			action=perform_reply,
		)
		return dict(replied)  # type: ignore[arg-type]

	def upload_attachment_chunk(
		self,
		*,
		ticket: str,
		chunk_bytes: bytes,
		chunk_index: int = 0,
		chunk_count: int | None = None,
		total_size: int | None = None,
		file_name: str | None = None,
		upload_id: str | None = None,
		file_key: str | None = None,
		idempotency_key: str | None = None,
		request_payload: Mapping[str, object] | None = None,
	) -> dict[str, object]:
		scope, ticket_record = self._require_owned_ticket(ticket)
		if not isinstance(chunk_bytes, bytes) or not chunk_bytes:
			_reject_validation("Expected base64 chunk content or an uploaded chunk file.")

		clean_file_key: str | None = None
		if file_key is not None:
			clean_file_key = _clean_identifier(file_key)
			if not clean_file_key:
				_reject_validation("File key is not valid.")

		clean_upload_id: str | None = None
		if upload_id is not None:
			if not isinstance(upload_id, str) or not access_files.UPLOAD_ID_PATTERN.fullmatch(
				upload_id.strip()
			):
				_deny_access()
			clean_upload_id = upload_id.strip()

		chunk_digest = hashlib.sha256(chunk_bytes).hexdigest()
		effective_payload = (
			dict(request_payload)
			if request_payload is not None
			else {
				"ticket": ticket_record.name,
				"file_name": file_name,
				"chunk_index": chunk_index,
				"chunk_count": chunk_count,
				"total_size": total_size,
				"upload_id": clean_upload_id,
				"file_key": clean_file_key,
				"chunk_sha256": chunk_digest,
			}
		)

		def perform_chunk_upload() -> dict[str, object]:
			active_upload_id = clean_upload_id
			if active_upload_id is None and clean_file_key is not None and self._file_key_store is not None:
				active_upload_id = self._file_key_store.resolve_upload_id(
					scope=scope,
					ticket_name=ticket_record.name,
					file_key=clean_file_key,
				)

			if active_upload_id is not None and self._chunk_store is not None:
				existing_session = self._chunk_store.read_session(scope.site, active_upload_id)
				if existing_session is None:
					if clean_upload_id is not None:
						_deny_access()
					active_upload_id = None
				elif (
					not existing_session.is_private
					or existing_session.owner != scope.user
					or existing_session.attached_to_doctype != TICKET_DOCTYPE
					or existing_session.attached_to_name != ticket_record.name
				):
					_deny_access()

			if active_upload_id is None:
				resolved_count = 1 if chunk_count is None else chunk_count
				resolved_total = (
					len(chunk_bytes) if total_size is None and resolved_count == 1 else total_size
				)
				started = self._upload_service.start_upload(
					file_name=file_name or "",
					chunk_count=resolved_count,  # type: ignore[arg-type]
					total_size=resolved_total,  # type: ignore[arg-type]
					is_private=True,
					attached_to_doctype=TICKET_DOCTYPE,
					attached_to_name=ticket_record.name,
				)
				active_upload_id = started.upload_id
				if clean_file_key is not None and self._file_key_store is not None:
					self._file_key_store.bind_upload_id(
						scope=scope,
						ticket_name=ticket_record.name,
						file_key=clean_file_key,
						upload_id=active_upload_id,
					)

			progress = self._upload_service.store_chunk(
				upload_id=active_upload_id,
				chunk_index=chunk_index,
				content=chunk_bytes,
				chunk_company_site=scope.site,
			)
			summary: dict[str, object] = {
				"upload_id": progress.upload_id,
				"ticket": ticket_record.name,
				"chunk_index": chunk_index,
				"chunk_count": progress.chunk_count,
				"chunk_sha256": chunk_digest,
				"received_chunks": list(progress.received_chunks),
				"missing_chunks": list(progress.missing_chunks),
				"complete": progress.complete,
				"is_private": True,
			}
			if not progress.complete:
				return summary

			try:
				completed = self._upload_service.complete_upload(upload_id=active_upload_id)
			except BaseException:
				if self._chunk_store is not None:
					self._chunk_store.remove_session(scope.site, active_upload_id)
				if clean_file_key is not None and self._file_key_store is not None:
					self._file_key_store.remove_binding(
						scope=scope,
						ticket_name=ticket_record.name,
						file_key=clean_file_key,
					)
				raise

			if clean_file_key is not None and self._file_key_store is not None:
				self._file_key_store.remove_binding(
					scope=scope,
					ticket_name=ticket_record.name,
					file_key=clean_file_key,
				)
			if not completed.is_private:
				_deny_access()
			summary.update(
				{
					"file_id": completed.file_id,
					"file_name": completed.file_name,
					"file_url": completed.file_url,
					"file_size": completed.file_size,
					"content_hash": completed.content_hash,
					"attached_to_doctype": TICKET_DOCTYPE,
					"attached_to_name": ticket_record.name,
				}
			)
			return summary

		stored = self._idempotency_service.execute(
			organization=scope.site,
			account=scope.user,
			operation="platform_core.api.support.upload_attachment_chunk",
			key=idempotency_key,
			payload=effective_payload,
			action=perform_chunk_upload,
		)
		return dict(stored)  # type: ignore[arg-type]

	def update_ticket(
		self,
		*,
		ticket: str,
		version: str,
		subject: str | None = None,
		description: str | None = None,
		status: str | None = None,
	) -> dict[str, str]:
		scope, ticket_record = self._require_owned_ticket(ticket)
		if not isinstance(version, str) or not version.strip():
			_reject_validation("Enter the current ticket version.")
		clean_version = version.strip()

		changes: dict[str, str] = {}
		if subject is not None:
			if not isinstance(subject, str) or "\x00" in subject or not subject.strip():
				_reject_validation("Enter a valid ticket subject.")
			trimmed_subject = subject.strip()
			if len(trimmed_subject) > MAX_SUBJECT_LENGTH:
				_reject_validation("Enter a valid ticket subject.")
			changes["subject"] = trimmed_subject

		if description is not None:
			if not isinstance(description, str) or "\x00" in description or not description.strip():
				_reject_validation("Enter a valid ticket description.")
			trimmed_description = description.strip()
			if len(trimmed_description) > MAX_MESSAGE_LENGTH:
				_reject_validation("Enter a valid ticket description.")
			changes["description"] = trimmed_description

		if status is not None:
			if not isinstance(status, str) or status.strip() not in CUSTOMER_EDITABLE_STATUSES:
				_reject_validation("Ticket status must be Open or Closed.")
			changes["status"] = status.strip()

		if not changes:
			_reject_validation("Enter at least one ticket field to update.")

		return self._helpdesk_gateway.update_ticket_with_version(
			scope=scope,
			ticket_name=ticket_record.name,
			version=clean_version,
			changes=changes,
		)


def default_customer_support_service() -> CustomerSupportService:
	"""Construct `CustomerSupportService` wired to the active Frappe site adapters."""
	scope_gateway = FrappeSupportScopeGateway()
	helpdesk_gateway = FrappeHelpdeskTicketGateway()
	chunk_store = access_files.SiteDirectoryChunkStore()
	upload_access = SupportUploadAccessGateway(
		scope_gateway=scope_gateway,
		helpdesk_gateway=helpdesk_gateway,
	)
	upload_service = access_files.ResumableUploadService(
		access_gateway=upload_access,
		chunk_store=chunk_store,
		file_writer=access_files.FrappeAssembledFileWriter(),
	)
	return CustomerSupportService(
		scope_gateway=scope_gateway,
		helpdesk_gateway=helpdesk_gateway,
		upload_service=upload_service,
		idempotency_service=write_guard.site_write_idempotency_service(),
		chunk_store=chunk_store,
		file_key_store=DirectoryChunkUploadKeyStore(),
		locale_reader=FrappeCustomerLocaleReader(),
		queue_router=SupportQueueRouter(
			config_source=FileSupportQueueConfigLoader(),
			language_directory=ContractOpenLanguageDirectory(),
		),
		clock=SystemSupportClock(),
	)
