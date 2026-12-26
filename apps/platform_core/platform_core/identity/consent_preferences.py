# SPDX-License-Identifier: MIT
"""Measurement consent: save, read and withdraw it, and gate every vendor event on it (CC-P216).

The consent screen is not in this repository. It calls the endpoints below. The record shape is
`contracts/consent_preference.schema.json` and the endpoints are in
`contracts/platform_core-identity.openapi.yaml` (G-154).

- One `PLT Consent Preference` record keeps four purposes apart: performance, product analytics,
  advertising measurement and personalization. A purpose is closed until the person opens it.
- A signed-in user has one record, found by the session user. A visitor without a session gets a
  random `consent_id` and sends it back. A visitor never reaches the record of a signed-in user.
- Every change writes one entry through the append-only audit history (CC-204). The entry holds the
  record name and the four values, never an IP address or a browser name.
- `MeasurementGate` reads the record before any vendor call. A closed purpose sends nothing.

`ConsentPreferences` and `MeasurementGate` take their collaborators through the constructor. The
endpoints build them with the Frappe adapters of this module.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from platform_core.audit_history import AuditActorContext, AuditEvent, AuditHistory, FrappeAuditSiteContext

DOCTYPE = "PLT Consent Preference"
PURPOSES = ("performance", "product_analytics", "advertising_measurement", "personalization")
CONSENT_ID = re.compile(r"^[A-Za-z0-9_-]{22,64}$")
EVENT_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
EVENT_FIELDS = frozenset({"name", "properties"})
MAX_EVENT_PROPERTIES = 20
MAX_PROPERTY_TEXT = 200
VENDOR_SETTING = "measurement_vendor_urls"
VENDOR_TIMEOUT_SECONDS = 5
GUEST = "Guest"
CONTEXT = "platform_core.identity"
RECORD_FIELDS = ("name", "consent_id", "user", *PURPOSES, "updated_at", "withdrawn_at")


def _now() -> str:
	return datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


def _new_consent_id() -> str:
	return secrets.token_urlsafe(24)


def _refuse(message: str) -> None:
	"""Refuse with a message that the caller already translated. Frappe answers with 417."""
	frappe.throw(message, frappe.ValidationError)


def vendor_request(method: str, url: str, **options):
	"""Send one request to a vendor address. The address is checked by `safe_fetch` (G-146)."""
	from platform_core.net import safe_fetch

	return safe_fetch.request(method, url, **options)


def clean_purposes(preferences: Any) -> dict[str, bool]:
	"""The four purposes as true or false. A purpose that is not named is closed."""
	if isinstance(preferences, str):
		try:
			preferences = json.loads(preferences)
		except ValueError:
			preferences = None
	if not isinstance(preferences, dict):
		_refuse(_("Send the consent choices as an object.", context=CONTEXT))
	if set(preferences) - set(PURPOSES):
		_refuse(_("A consent purpose is not known.", context=CONTEXT))
	if any(not isinstance(choice, bool) for choice in preferences.values()):
		_refuse(_("A consent choice must be true or false.", context=CONTEXT))
	return {purpose: preferences.get(purpose, False) for purpose in PURPOSES}


def clean_purpose(purpose: Any) -> str:
	if not isinstance(purpose, str) or purpose not in PURPOSES:
		_refuse(_("A consent purpose is not known.", context=CONTEXT))
	return purpose


def clean_event(event: Any) -> dict[str, Any]:
	"""The event with a name and at most 20 plain properties. Any other shape is refused."""
	if isinstance(event, str):
		try:
			event = json.loads(event)
		except ValueError:
			event = None
	if not isinstance(event, dict) or set(event) - EVENT_FIELDS:
		_refuse(_("The measurement event is not valid.", context=CONTEXT))
	name = event.get("name")
	if not isinstance(name, str) or not EVENT_NAME.match(name):
		_refuse(_("The measurement event is not valid.", context=CONTEXT))
	properties = event.get("properties", {})
	if not isinstance(properties, dict) or len(properties) > MAX_EVENT_PROPERTIES:
		_refuse(_("The measurement event is not valid.", context=CONTEXT))
	for property_name, property_content in properties.items():
		plain = (
			property_content is None
			or isinstance(property_content, (bool, int, float))
			or (isinstance(property_content, str) and len(property_content) <= MAX_PROPERTY_TEXT)
		)
		if not isinstance(property_name, str) or not EVENT_NAME.match(property_name) or not plain:
			_refuse(_("The measurement event is not valid.", context=CONTEXT))
	cleaned: dict[str, Any] = {"name": name}
	if "properties" in event:
		cleaned["properties"] = dict(properties)
	return cleaned


class FrappeConsentStore:
	"""Reads and writes `PLT Consent Preference` records of the current site."""

	def __init__(self, runtime: Any) -> None:
		self._runtime = runtime

	def _read(self, filters: dict[str, Any]) -> dict[str, Any] | None:
		row = self._runtime.db.get_value(DOCTYPE, filters, RECORD_FIELDS, as_dict=True)
		return dict(row) if row else None

	def find_for_user(self, user: str) -> dict[str, Any] | None:
		return self._read({"user": user})

	def find_for_visitor(self, consent_id: str) -> dict[str, Any] | None:
		row = self._read({"consent_id": consent_id})
		# A visitor never reaches the record of a signed-in user, even with its id.
		return row if row and not row.get("user") else None

	def write(self, name: str | None, values: dict[str, Any]) -> dict[str, Any]:
		if name:
			document = self._runtime.get_doc(DOCTYPE, name)
			for field, field_content in values.items():
				setattr(document, field, field_content)
			# ignore-permissions: visitors have no role; the record was found by the session user or by the visitor's own random id.
			document.save(ignore_permissions=True)
		else:
			# ignore-permissions: visitors have no role; the record gets a new random id and the session user only.
			document = self._runtime.get_doc({"doctype": DOCTYPE, **values}).insert(ignore_permissions=True)
		return {"name": document.name, **values}


class ConsentAuditContext:
	"""Audit context that also accepts a visitor without a session as the actor `Guest`."""

	def __init__(self, runtime: Any) -> None:
		self._runtime = runtime

	def current(self) -> AuditActorContext:
		session = getattr(self._runtime, "session", None)
		user = getattr(session, "user", None)
		if isinstance(user, str) and user.strip() and user.strip() != GUEST:
			# A signed-in user goes through the normal session binding check.
			return FrappeAuditSiteContext(self._runtime).current()
		site = getattr(getattr(self._runtime, "local", None), "site", "") or ""
		conf = getattr(self._runtime, "conf", None) or {}
		organization = conf.get("keycloak_organization_id") if isinstance(conf, dict) else ""
		return AuditActorContext(site=str(site), organization=str(organization or ""), actor=GUEST)


class ConsentPreferences:
	"""Save, read and withdraw the consent of the current person."""

	def __init__(
		self,
		*,
		store: Any,
		audit: Any,
		session_user: Callable[[], str],
		clock: Callable[[], str] = _now,
		id_factory: Callable[[], str] = _new_consent_id,
	) -> None:
		self._store = store
		self._audit = audit
		self._session_user = session_user
		self._clock = clock
		self._id_factory = id_factory

	def _user(self) -> str | None:
		user = self._session_user()
		return user if isinstance(user, str) and user and user != GUEST else None

	def _find(self, consent_id: Any) -> dict[str, Any] | None:
		user = self._user()
		if user:
			return self._store.find_for_user(user)
		if isinstance(consent_id, str) and CONSENT_ID.match(consent_id):
			return self._store.find_for_visitor(consent_id)
		return None

	@staticmethod
	def _answer(row: dict[str, Any] | None, consent_id: str) -> dict[str, Any]:
		if not row:
			return {
				"consent_id": consent_id,
				"has_record": False,
				"purposes": dict.fromkeys(PURPOSES, False),
				"updated_at": None,
				"withdrawn_at": None,
			}
		return {
			"consent_id": row["consent_id"],
			"has_record": True,
			"purposes": {purpose: bool(row.get(purpose)) for purpose in PURPOSES},
			"updated_at": row.get("updated_at") or None,
			"withdrawn_at": row.get("withdrawn_at") or None,
		}

	def _write(self, row: dict[str, Any] | None, purposes: dict[str, bool], action: str) -> dict[str, Any]:
		moment = self._clock()
		values: dict[str, Any] = {purpose: int(purposes[purpose]) for purpose in PURPOSES}
		values["updated_at"] = moment
		if action == "withdraw":
			values["withdrawn_at"] = moment
		elif any(purposes.values()):
			values["withdrawn_at"] = None
		if row:
			stored = self._store.write(row["name"], values)
			stored = {**row, **stored}
		else:
			values["consent_id"] = self._id_factory()
			user = self._user()
			if user:
				values["user"] = user
			stored = self._store.write(None, values)
		self._audit.append(
			AuditEvent(
				subject="Consent withdrawn" if action == "withdraw" else "Consent preferences saved",
				reference_doctype=DOCTYPE,
				reference_name=stored["name"],
				content=json.dumps({"action": action, "purposes": purposes}, sort_keys=True),
			)
		)
		return self._answer(stored, stored["consent_id"])

	def read(self, consent_id: Any = None) -> dict[str, Any]:
		row = self._find(consent_id)
		return self._answer(row, row["consent_id"] if row else self._id_factory())

	def save(self, consent_id: Any, preferences: Any) -> dict[str, Any]:
		purposes = clean_purposes(preferences)
		row = self._find(consent_id)
		if row and self._answer(row, row["consent_id"])["purposes"] == purposes:
			# The same choice again changes nothing, so it writes no audit entry.
			return self._answer(row, row["consent_id"])
		return self._write(row, purposes, "save")

	def withdraw(self, consent_id: Any = None) -> dict[str, Any]:
		return self._write(self._find(consent_id), dict.fromkeys(PURPOSES, False), "withdraw")

	def allows(self, consent_id: Any, purpose: str) -> bool:
		row = self._find(consent_id)
		return bool(row and row.get(purpose))


class VendorSender:
	"""Posts one event to the vendor address of its purpose, from the site configuration."""

	def __init__(self, runtime: Any, request: Callable[..., Any]) -> None:
		self._runtime = runtime
		self._request = request

	def _url(self, purpose: str) -> str | None:
		conf = getattr(self._runtime, "conf", None) or {}
		urls = conf.get(VENDOR_SETTING) if isinstance(conf, dict) else None
		url = urls.get(purpose) if isinstance(urls, dict) else None
		return url if isinstance(url, str) and url.startswith("https://") else None

	def send(self, purpose: str, event: dict[str, Any]) -> str:
		url = self._url(purpose)
		if url is None:
			return "no_vendor"
		try:
			response = self._request("POST", url, json=event, timeout=VENDOR_TIMEOUT_SECONDS)
		except Exception:
			return "vendor_error"
		status = getattr(response, "status_code", 0)
		return "sent" if isinstance(status, int) and 200 <= status < 300 else "vendor_error"


class MeasurementGate:
	"""Sends a measurement event to a vendor only when the person allowed its purpose."""

	def __init__(self, preferences: ConsentPreferences, sender: VendorSender) -> None:
		self._preferences = preferences
		self._sender = sender

	def measure(self, consent_id: Any, purpose: Any, event: Any) -> dict[str, Any]:
		purpose = clean_purpose(purpose)
		event = clean_event(event)
		if not self._preferences.allows(consent_id, purpose):
			return {"forwarded": False, "reason": "no_consent"}
		reason = self._sender.send(purpose, event)
		return {"forwarded": reason == "sent", "reason": reason}


def _session_user() -> str:
	return getattr(getattr(frappe, "session", None), "user", None) or GUEST


def _preferences() -> ConsentPreferences:
	# The audit history keeps its own clock: the Activity Log date column takes a datetime.
	audit = AuditHistory(runtime=frappe, site_context=ConsentAuditContext(frappe))
	return ConsentPreferences(store=FrappeConsentStore(frappe), audit=audit, session_user=_session_user)


# The consent screen calls these before sign-in too. Each person reaches only the own record.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=60, seconds=60)
def save_preferences(preferences=None, consent_id=None) -> dict:
	"""Save the four measurement purposes of the current person and write one audit entry."""
	return _preferences().save(consent_id, preferences)


@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60)
def get_preferences(consent_id=None) -> dict:
	"""Read the measurement purposes of the current person. Without a record every purpose is closed."""
	return _preferences().read(consent_id)


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=60, seconds=60)
def withdraw_consent(consent_id=None) -> dict:
	"""Close every measurement purpose of the current person in one step and write one audit entry."""
	return _preferences().withdraw(consent_id)


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=300, seconds=60)
def measure(purpose=None, event=None, consent_id=None) -> dict:
	"""Pass one measurement event to its vendor, only when the person allowed its purpose."""
	gate = MeasurementGate(_preferences(), VendorSender(frappe, vendor_request))
	return gate.measure(consent_id, purpose, event)
