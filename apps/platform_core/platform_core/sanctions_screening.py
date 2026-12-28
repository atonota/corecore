# SPDX-License-Identifier: MIT
"""Sanctions and export control list screening contract, fake provider and purchase gate (CC-P295).

Before a purchase record or frozen tax invoice is created, the buyer's billing country,
organisation name and payment country pass through a `SanctionsScreeningProvider`:

- Match (`matched=True`): purchase stops with HTTP 422 and code `SANCTIONS_MATCH`.
- Silent, failing or unconfigured provider: purchase stops with HTTP 503 and code
  `SCREENING_UNAVAILABLE`.
- Clear (`matched=False`): purchase continues as today.

Every screening outcome appends an immutable `Activity Log` audit entry through `AuditHistory`
without storing the organisation name or any other personal data. No external OFAC, EU or UN
list is downloaded here; `FakeSanctionsScreeningProvider` holds only in-memory test or trial
entries supplied through its constructor or isolated trial site settings.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from platform_core.audit_history import (
	AUDIT_LOG_DOCTYPE,
	AuditActorContext,
	AuditEntry,
	AuditEvent,
	AuditHistory,
)
from platform_core.private_countries import is_private_country

TRANSLATION_CONTEXT = "platform_core.sanctions_screening"
DEFAULT_REFERENCE_DOCTYPE = "Purchase Screening"
COUNTRY_CODE_PATTERN = re.compile(r"^[A-Z]{2}$")

SANCTIONS_MATCH_CODE = "SANCTIONS_MATCH"
SCREENING_UNAVAILABLE_CODE = "SCREENING_UNAVAILABLE"
SCREENING_CLEAR_CODE = "CLEAR"
INVALID_SCREENING_INPUT_CODE = "INVALID_SCREENING_INPUT"

# Optional site settings for isolated trial sites (for example "cc-p295").
SANCTIONS_PROVIDER_KEY = "sanctions_screening_provider"
FAKE_BLOCKED_ORGANIZATIONS_KEY = "sanctions_fake_blocked_organizations"
FAKE_BLOCKED_COUNTRIES_KEY = "sanctions_fake_blocked_countries"
FAKE_UNAVAILABLE_KEY = "sanctions_fake_unavailable"

_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")


def _normalize_name(raw_name: str) -> str:
	return " ".join(raw_name.split()).casefold()


def _resolve_runtime(runtime: Any = None) -> Any | None:
	if runtime is not None:
		return runtime
	try:
		import frappe as active_frappe
	except ModuleNotFoundError:
		return None
	return active_frappe


def _translate(runtime: Any | None, message: str) -> str:
	translator = getattr(runtime, "_", None) if runtime is not None else None
	if not callable(translator):
		return message
	try:
		return str(translator(message, context=TRANSLATION_CONTEXT))
	except TypeError:
		return str(translator(message))


def _commit_audit_if_needed(runtime: Any | None) -> None:
	if runtime is None:
		return
	flags = getattr(runtime, "flags", None)
	if any(getattr(flags, flag_name, False) for flag_name in _MAINTENANCE_FLAGS):
		return
	commit_fn = getattr(getattr(runtime, "db", None), "commit", None)
	if callable(commit_fn):
		commit_fn()


@dataclass(frozen=True, slots=True)
class SanctionsScreeningInput:
	"""Purchase screening input carrying billing country, organisation name and payment country."""

	billing_country: str
	organization_name: str
	payment_country: str


@dataclass(frozen=True, slots=True)
class SanctionsScreeningOutcome:
	"""Screening decision returned by a provider without echoing personal data."""

	matched: bool
	provider_name: str = ""


@dataclass(frozen=True, slots=True)
class SanctionsScreeningReceipt:
	"""Verified screening clearance receipt and its PII-free audit entry."""

	code: str
	billing_country: str
	payment_country: str
	provider_name: str
	audit_entry: AuditEntry


@runtime_checkable
class SanctionsScreeningProvider(Protocol):
	"""Interface for sanctions and export control list screening providers."""

	def screen(self, screening_input: SanctionsScreeningInput) -> SanctionsScreeningOutcome:
		"""Screen billing country, organisation name and payment country."""


class SanctionsScreeningError(Exception):
	"""Base class for purchase refusals raised by the sanctions screening gate."""

	code = SCREENING_UNAVAILABLE_CODE
	http_status_code = 503
	billing_country = ""
	payment_country = ""

	def __init__(
		self,
		message: str = "",
		*,
		billing_country: str = "",
		payment_country: str = "",
	) -> None:
		super().__init__(message)
		if billing_country:
			self.billing_country = billing_country
		if payment_country:
			self.payment_country = payment_country


class SanctionsMatchError(SanctionsScreeningError):
	"""Purchase blocked because the screening provider reported a sanctions or export match."""

	code = SANCTIONS_MATCH_CODE
	http_status_code = 422


class ScreeningUnavailableError(SanctionsScreeningError):
	"""Purchase blocked because the screening provider is unconfigured or did not answer."""

	code = SCREENING_UNAVAILABLE_CODE
	http_status_code = 503


class ScreeningInputError(SanctionsScreeningError):
	"""Purchase blocked because billing country, organisation name or payment country is missing."""

	code = INVALID_SCREENING_INPUT_CODE
	http_status_code = 422


class FakeSanctionsScreeningProvider:
	"""In-memory fake screening provider for unit tests and isolated trial sites.

	Never downloads OFAC, EU or UN lists and never sends outbound network requests.
	"""

	provider_name = "fake"

	def __init__(
		self,
		blocked_organizations: Iterable[str] = (),
		*,
		blocked_countries: Iterable[str] = (),
		unavailable: bool = False,
		silent_organizations: Iterable[str] = (),
	) -> None:
		self._blocked_organizations = {
			_normalize_name(entry)
			for entry in blocked_organizations
			if isinstance(entry, str) and entry.strip()
		}
		self._blocked_countries = {
			entry.strip().upper() for entry in blocked_countries if isinstance(entry, str) and entry.strip()
		}
		self._unavailable = bool(unavailable)
		self._silent_organizations = {
			_normalize_name(entry)
			for entry in silent_organizations
			if isinstance(entry, str) and entry.strip()
		}
		self.calls: list[SanctionsScreeningInput] = []

	def screen(self, screening_input: SanctionsScreeningInput) -> SanctionsScreeningOutcome:
		self.calls.append(screening_input)
		normalized_org = _normalize_name(screening_input.organization_name)
		if self._unavailable or normalized_org in self._silent_organizations:
			raise TimeoutError("Sanctions screening provider did not answer.")
		country_matched = (
			screening_input.billing_country in self._blocked_countries
			or screening_input.payment_country in self._blocked_countries
		)
		matched = normalized_org in self._blocked_organizations or country_matched
		return SanctionsScreeningOutcome(matched=matched, provider_name=self.provider_name)


class InMemoryScreeningAuditStore:
	"""Append-only in-memory audit store used when no site database runtime is active."""

	def __init__(self) -> None:
		self._entries: dict[str, dict[str, Any]] = {}

	def exists(self, doctype: str, entry_id: str) -> bool:
		return doctype == AUDIT_LOG_DOCTYPE and entry_id in self._entries

	def append_record(self, record: dict[str, Any]) -> str:
		entry_id = str(record["name"])
		self._entries[entry_id] = dict(record)
		return entry_id

	def records(self) -> list[dict[str, Any]]:
		return [dict(stored) for stored in self._entries.values()]


class StaticScreeningAuditContext:
	"""Fallback actor context when screening runs outside an interactive web session."""

	def __init__(self, site: str = "local", organization: str = "", actor: str = "system") -> None:
		self._context = AuditActorContext(site=site, organization=organization, actor=actor)

	def current(self) -> AuditActorContext:
		return self._context


class _FallbackAuditRuntime:
	"""Minimal runtime object for `AuditHistory` when Frappe is not installed."""

	ValidationError = ValueError
	PermissionError = PermissionError


def _has_signed_in_session(runtime: Any | None) -> bool:
	if runtime is None or not callable(getattr(runtime, "get_doc", None)):
		return False
	local_ctx = getattr(runtime, "local", None)
	session = getattr(local_ctx, "session", None) or getattr(runtime, "session", None)
	if isinstance(session, Mapping):
		raw_user = session.get("user")
	else:
		raw_user = getattr(session, "user", None)
	return isinstance(raw_user, str) and bool(raw_user.strip()) and raw_user.strip() != "Guest"


def has_configured_screening_provider(runtime: Any = None) -> bool:
	"""Return True when the active site configuration names a sanctions screening provider."""
	active_runtime = _resolve_runtime(runtime)
	conf = getattr(active_runtime, "conf", None) if active_runtime is not None else None
	if not isinstance(conf, Mapping):
		return False
	configured = conf.get(SANCTIONS_PROVIDER_KEY)
	return isinstance(configured, str) and bool(configured.strip())


def screening_provider_from_settings(runtime: Any = None) -> SanctionsScreeningProvider | None:
	"""Build the screening provider configured on the active site, or None when unset."""
	active_runtime = _resolve_runtime(runtime)
	conf = getattr(active_runtime, "conf", None) if active_runtime is not None else None
	if not isinstance(conf, Mapping):
		return None
	selected = conf.get(SANCTIONS_PROVIDER_KEY)
	if selected == "fake":
		raw_orgs = conf.get(FAKE_BLOCKED_ORGANIZATIONS_KEY) or ()
		raw_countries = conf.get(FAKE_BLOCKED_COUNTRIES_KEY) or ()
		blocked_orgs = raw_orgs if isinstance(raw_orgs, Iterable) and not isinstance(raw_orgs, str) else ()
		blocked_countries = (
			raw_countries
			if isinstance(raw_countries, Iterable) and not isinstance(raw_countries, str)
			else ()
		)
		return FakeSanctionsScreeningProvider(
			blocked_organizations=blocked_orgs,
			blocked_countries=blocked_countries,
			unavailable=bool(conf.get(FAKE_UNAVAILABLE_KEY)),
		)
	return None


class SanctionsScreeningGate:
	"""Constructor-injected purchase screening gate with PII-free audit logging (CC-P295)."""

	def __init__(
		self,
		provider: SanctionsScreeningProvider | None = None,
		*,
		provider_resolver: Callable[[], SanctionsScreeningProvider | None] | None = None,
		audit_history: AuditHistory | None = None,
		runtime: Any = None,
	) -> None:
		self._provider = provider
		self._runtime = runtime
		self._provider_resolver = provider_resolver
		self._audit_history = audit_history
		self._fallback_store = InMemoryScreeningAuditStore()

	@classmethod
	def from_settings(
		cls,
		*,
		audit_history: AuditHistory | None = None,
		runtime: Any = None,
	) -> SanctionsScreeningGate:
		return cls(
			provider=None,
			provider_resolver=lambda: screening_provider_from_settings(runtime),
			audit_history=audit_history,
			runtime=runtime,
		)

	def _active_runtime(self) -> Any | None:
		return _resolve_runtime(self._runtime)

	def _active_provider(self) -> SanctionsScreeningProvider | None:
		if self._provider is not None:
			return self._provider
		if self._provider_resolver is not None:
			return self._provider_resolver()
		return screening_provider_from_settings(self._runtime)

	def _active_audit_history(self, active_runtime: Any | None) -> AuditHistory:
		if self._audit_history is not None:
			return self._audit_history
		if _has_signed_in_session(active_runtime):
			return AuditHistory(runtime=active_runtime)
		return AuditHistory(
			store=self._fallback_store,
			site_context=StaticScreeningAuditContext(),
			runtime=_FallbackAuditRuntime,
		)

	def fallback_audit_records(self) -> list[dict[str, Any]]:
		"""Audit rows recorded in memory when no authenticated site runtime was present."""
		return self._fallback_store.records()

	def _validate_input(
		self,
		screening_input: SanctionsScreeningInput,
		active_runtime: Any | None,
	) -> SanctionsScreeningInput:
		if not isinstance(screening_input, SanctionsScreeningInput):
			self._refuse(
				ScreeningInputError,
				active_runtime,
				billing_country="",
				payment_country="",
				message="Enter the billing country and organisation name and payment country before you buy.",
			)
		billing_country = (
			screening_input.billing_country.strip()
			if isinstance(screening_input.billing_country, str)
			else ""
		)
		organization_name = (
			screening_input.organization_name.strip()
			if isinstance(screening_input.organization_name, str)
			else ""
		)
		payment_country = (
			screening_input.payment_country.strip()
			if isinstance(screening_input.payment_country, str)
			else ""
		)
		# A provider could answer "clear" for a private code that it does not know (D-20).
		valid_billing = bool(COUNTRY_CODE_PATTERN.fullmatch(billing_country)) and not is_private_country(
			billing_country
		)
		valid_payment = bool(COUNTRY_CODE_PATTERN.fullmatch(payment_country)) and not is_private_country(
			payment_country
		)
		if not valid_billing or not valid_payment or not organization_name:
			self._refuse(
				ScreeningInputError,
				active_runtime,
				billing_country=billing_country if valid_billing else "",
				payment_country=payment_country if valid_payment else "",
				message="Enter the billing country and organisation name and payment country before you buy.",
			)
		return SanctionsScreeningInput(
			billing_country=billing_country,
			organization_name=organization_name,
			payment_country=payment_country,
		)

	def _append_audit(
		self,
		active_runtime: Any | None,
		*,
		decision_code: str,
		billing_country: str,
		payment_country: str,
		provider_name: str,
		reference_doctype: str,
		reference_name: str,
	) -> AuditEntry:
		audit_status = "Success" if decision_code == SCREENING_CLEAR_CODE else "Failed"
		# Only jurisdiction codes, provider identifier and screening decision are persisted.
		content_json = json.dumps(
			{
				"billing_country": billing_country,
				"code": decision_code,
				"payment_country": payment_country,
				"provider": provider_name,
			},
			sort_keys=True,
		)
		audit_entry = self._active_audit_history(active_runtime).append(
			AuditEvent(
				subject=f"Sanctions screening: {decision_code}",
				reference_doctype=reference_doctype or DEFAULT_REFERENCE_DOCTYPE,
				reference_name=reference_name,
				status=audit_status,
				content=content_json,
			)
		)
		if audit_status == "Failed":
			_commit_audit_if_needed(active_runtime)
		return audit_entry

	def _refuse(
		self,
		error_class: type[SanctionsScreeningError],
		active_runtime: Any | None,
		*,
		billing_country: str,
		payment_country: str,
		message: str,
	) -> None:
		translated = _translate(active_runtime, message)
		local_ctx = getattr(active_runtime, "local", None) if active_runtime is not None else None
		local_response = getattr(local_ctx, "response", None)
		if isinstance(local_response, dict):
			local_response["http_status_code"] = error_class.http_status_code
			local_response["screening_error"] = {
				"code": error_class.code,
				"billing_country": billing_country,
				"payment_country": payment_country,
			}

		bound_attrs: dict[str, Any] = {
			"code": error_class.code,
			"http_status_code": error_class.http_status_code,
			"billing_country": billing_country,
			"payment_country": payment_country,
		}
		validation_base = (
			getattr(active_runtime, "ValidationError", None) if active_runtime is not None else None
		)
		if (
			error_class.http_status_code == 422
			and isinstance(validation_base, type)
			and issubclass(validation_base, BaseException)
			and not issubclass(error_class, validation_base)
		):
			raised_class: type[SanctionsScreeningError] = type(
				error_class.__name__,
				(error_class, validation_base),
				bound_attrs,
			)
		else:
			raised_class = type(error_class.__name__, (error_class,), bound_attrs)

		throw_fn = getattr(active_runtime, "throw", None) if active_runtime is not None else None
		if callable(throw_fn):
			throw_fn(translated, raised_class)
		raise raised_class(
			translated,
			billing_country=billing_country,
			payment_country=payment_country,
		)

	def require_clear(
		self,
		screening_input: SanctionsScreeningInput,
		*,
		reference_doctype: str = DEFAULT_REFERENCE_DOCTYPE,
		reference_name: str = "",
	) -> SanctionsScreeningReceipt:
		"""Run sanctions screening and record a PII-free audit entry, or refuse the purchase."""
		active_runtime = self._active_runtime()
		cleaned_input = self._validate_input(screening_input, active_runtime)
		active_provider = self._active_provider()
		if active_provider is None:
			self._append_audit(
				active_runtime,
				decision_code=SCREENING_UNAVAILABLE_CODE,
				billing_country=cleaned_input.billing_country,
				payment_country=cleaned_input.payment_country,
				provider_name="unconfigured",
				reference_doctype=reference_doctype,
				reference_name=reference_name,
			)
			self._refuse(
				ScreeningUnavailableError,
				active_runtime,
				billing_country=cleaned_input.billing_country,
				payment_country=cleaned_input.payment_country,
				message="The sanctions screening service did not answer. Try again later.",
			)

		declared_provider_name = str(getattr(active_provider, "provider_name", "") or "configured")
		try:
			outcome = active_provider.screen(cleaned_input)
		except Exception:
			log_error_fn = getattr(active_runtime, "log_error", None) if active_runtime is not None else None
			if callable(log_error_fn):
				# Never include the exception text or traceback: upstream errors may echo buyer names.
				log_error_fn(
					title="Sanctions screening service did not answer",
					message=SCREENING_UNAVAILABLE_CODE,
				)
			self._append_audit(
				active_runtime,
				decision_code=SCREENING_UNAVAILABLE_CODE,
				billing_country=cleaned_input.billing_country,
				payment_country=cleaned_input.payment_country,
				provider_name=declared_provider_name,
				reference_doctype=reference_doctype,
				reference_name=reference_name,
			)
			self._refuse(
				ScreeningUnavailableError,
				active_runtime,
				billing_country=cleaned_input.billing_country,
				payment_country=cleaned_input.payment_country,
				message="The sanctions screening service did not answer. Try again later.",
			)

		if not isinstance(outcome, SanctionsScreeningOutcome):
			self._append_audit(
				active_runtime,
				decision_code=SCREENING_UNAVAILABLE_CODE,
				billing_country=cleaned_input.billing_country,
				payment_country=cleaned_input.payment_country,
				provider_name=declared_provider_name,
				reference_doctype=reference_doctype,
				reference_name=reference_name,
			)
			self._refuse(
				ScreeningUnavailableError,
				active_runtime,
				billing_country=cleaned_input.billing_country,
				payment_country=cleaned_input.payment_country,
				message="The sanctions screening service did not answer. Try again later.",
			)

		resolved_provider_name = outcome.provider_name or declared_provider_name
		if outcome.matched:
			self._append_audit(
				active_runtime,
				decision_code=SANCTIONS_MATCH_CODE,
				billing_country=cleaned_input.billing_country,
				payment_country=cleaned_input.payment_country,
				provider_name=resolved_provider_name,
				reference_doctype=reference_doctype,
				reference_name=reference_name,
			)
			self._refuse(
				SanctionsMatchError,
				active_runtime,
				billing_country=cleaned_input.billing_country,
				payment_country=cleaned_input.payment_country,
				message="This purchase cannot continue due to sanctions and export control screening.",
			)

		audit_entry = self._append_audit(
			active_runtime,
			decision_code=SCREENING_CLEAR_CODE,
			billing_country=cleaned_input.billing_country,
			payment_country=cleaned_input.payment_country,
			provider_name=resolved_provider_name,
			reference_doctype=reference_doctype,
			reference_name=reference_name,
		)
		return SanctionsScreeningReceipt(
			code=SCREENING_CLEAR_CODE,
			billing_country=cleaned_input.billing_country,
			payment_country=cleaned_input.payment_country,
			provider_name=resolved_provider_name,
			audit_entry=audit_entry,
		)


class PurchaseGate:
	"""Purchase entry service combining the open-market check and sanctions screening (CC-P295)."""

	def __init__(
		self,
		*,
		screening_gate: SanctionsScreeningGate | None = None,
		market_checker: Callable[[str | None], str] | None = None,
		runtime: Any = None,
	) -> None:
		self._runtime = runtime
		self._screening_gate = (
			SanctionsScreeningGate.from_settings(runtime=runtime)
			if screening_gate is None
			else screening_gate
		)
		self._market_checker = market_checker

	def _active_market_checker(self) -> Callable[[str | None], str]:
		if self._market_checker is not None:
			return self._market_checker
		from platform_core.market_gate import require_open_market

		return require_open_market

	def create_purchase(
		self,
		doctype: str,
		fields: Mapping[str, Any],
		*,
		market: str | None,
		billing_country: str,
		organization_name: str,
		payment_country: str,
	) -> Any:
		"""Create a purchase record only when the market is open and sanctions screening clears."""
		self._active_market_checker()(market)
		self._screening_gate.require_clear(
			SanctionsScreeningInput(
				billing_country=billing_country,
				organization_name=organization_name,
				payment_country=payment_country,
			),
			reference_doctype=doctype,
		)
		active_runtime = _resolve_runtime(self._runtime)
		if active_runtime is None or not callable(getattr(active_runtime, "get_doc", None)):
			raise RuntimeError("PurchaseGate requires an active site runtime to create records.")
		return active_runtime.get_doc({**fields, "doctype": doctype}).insert()
