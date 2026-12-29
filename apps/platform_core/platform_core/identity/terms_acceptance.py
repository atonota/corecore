"""Terms acceptance record: terms version and shown language (AJA-1781, AJA-1733).

The record shape is `contracts/terms_acceptance.schema.json` (AJA-1776). The open languages come
from `contracts/locales.json`. This module keeps no language list of its own.

- A new acceptance writes a new `PLT Terms Acceptance` record. An old record is never changed
  or deleted, so it keeps showing the version that the user accepted.
- `shown_locale` is the language of the text on the screen. The account language of the user is a
  separate value and never fills this field.
- The client names the version it showed. A version that is not a published `PLT Terms Version`
  is refused with HTTP 422, and no record is written.
- The same user accepts the same version only once. A second acceptance returns the first record
  (CC-P215). The row lock on the published version keeps two parallel requests from writing twice.

CC-P215 endpoints and gate:

- `current_terms` (GET) returns the current version of the terms of use for the signed-in user.
- `accept_terms` (POST) writes the acceptance. The subject comes only from the session.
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
from platform_core.identity.exceptions import IdentityLinkMissing, KeycloakSettingsMissing

ACCEPTANCE_DOCTYPE = "PLT Terms Acceptance"
VERSION_DOCTYPE = "PLT Terms Version"
SCHEMA_NAME = "terms_acceptance.schema.json"
LOCALES_NAME = "locales.json"
LOCALE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
FIELDS = ("terms_id", "terms_version", "shown_locale", "user", "accepted_at")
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
	"""The acceptance names an unknown text, an unknown version or a closed language."""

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


def publish_version(terms_id: str, terms_version: str):
	"""Publish a version of a binding text. Publishing the same version again returns the old record."""
	values = {"terms_id": _text(terms_id), "terms_version": _text(terms_version)}
	if not values["terms_id"] or not values["terms_version"]:
		_refuse(_("Enter the terms id and the terms version.", context="platform_core.identity"))
	name = frappe.db.exists(VERSION_DOCTYPE, values)
	if name:
		return frappe.get_doc(VERSION_DOCTYPE, name)
	# ignore-permissions: server-side helper with no endpoint; the DocType grants only read, so the insert skips the role check.
	return frappe.get_doc({"doctype": VERSION_DOCTYPE, **values}).insert(ignore_permissions=True)


def accept(terms_id: Any, terms_version: Any, shown_locale: Any, subject: Any):
	"""Write a new acceptance record. Raise TermsAcceptanceRefused for an unknown version or language."""
	terms_id, terms_version, subject = _text(terms_id), _text(terms_version), _text(subject)
	if not subject:
		_refuse(_("The user who accepted the terms is missing.", context="platform_core.identity"))
	if not isinstance(shown_locale, str) or not LOCALE.match(shown_locale):
		_refuse(_("The language of the shown terms is not valid.", context="platform_core.identity"))
	if shown_locale.split("-")[0] not in terms_languages():
		_refuse(_("The terms are not offered in this language.", context="platform_core.identity"))
	# The row lock on the published version makes parallel acceptances of it wait for each other.
	version = terms_id and frappe.db.get_value(
		VERSION_DOCTYPE, {"terms_id": terms_id, "terms_version": terms_version}, "name", for_update=True
	)
	if not version:
		_refuse(_("This terms version is not published.", context="platform_core.identity"))
	existing = frappe.db.get_value(
		ACCEPTANCE_DOCTYPE, {"terms_id": terms_id, "terms_version": terms_version, "user": subject}, "name"
	)
	if existing:
		# CC-P215-C: the same user accepts the same version once. The first record stays as it is.
		return frappe.get_doc(ACCEPTANCE_DOCTYPE, existing)
	accepted_at = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
	# ignore-permissions: subject, language and published version are checked above; the endpoint takes the subject from the session.
	return frappe.get_doc(
		{
			"doctype": ACCEPTANCE_DOCTYPE,
			"terms_id": terms_id,
			"terms_version": terms_version,
			"shown_locale": shown_locale,
			"user": subject,
			"accepted_at": accepted_at,
		}
	).insert(ignore_permissions=True)


def record(name: str) -> dict[str, str]:
	"""An acceptance in the shape of `contracts/terms_acceptance.schema.json`."""
	row = frappe.db.get_value(ACCEPTANCE_DOCTYPE, name, FIELDS, as_dict=True)
	if not row:
		raise frappe.DoesNotExistError(name)
	return {"acceptance_id": name, **{field: row[field] for field in FIELDS}}


def current_version(terms_id: str = CURRENT_TERMS_ID) -> str | None:
	"""The newest published version of a binding text. None when no version is published."""
	rows = frappe.get_all(
		VERSION_DOCTYPE,
		filters={"terms_id": terms_id},
		fields=["terms_version"],
		order_by="creation desc",
		limit=1,
	)
	return rows[0]["terms_version"] if rows else None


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


def has_accepted(subjects: list[str], terms_version: str, terms_id: str = CURRENT_TERMS_ID) -> bool:
	if not subjects:
		return False
	return bool(
		frappe.db.exists(
			ACCEPTANCE_DOCTYPE,
			{"terms_id": terms_id, "terms_version": terms_version, "user": ("in", subjects)},
		)
	)


def _status(user: str) -> dict[str, Any]:
	version = current_version()
	# Without a published version nothing is held, so the links are not read.
	subjects = linked_subjects(user) if version else []
	accepted = bool(version) and has_accepted(subjects, version)
	return {
		"terms_id": CURRENT_TERMS_ID,
		"terms_version": version,
		"accepted": accepted,
		# The gate holds only a linked user, and only while a version is published.
		"required": bool(version and subjects) and not accepted,
	}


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


# The caller reads only its own state. The user comes from the session, never from a parameter.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def current_terms() -> dict[str, Any]:
	"""The current terms version and whether the signed-in user accepted it (CC-P215)."""
	return _status(_require_user())


# The subject comes from the session and its identity link. A `user` parameter is not taken.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def accept_terms(terms_version: str, shown_locale: str, terms_id: str | None = None) -> dict[str, Any]:
	"""Accept a published version for the signed-in user. A second call returns the first record."""
	user = _require_user()
	subject = _session_subject(user)
	row = accept(terms_id or CURRENT_TERMS_ID, terms_version, shown_locale, subject)
	return {**record(row.name), **_status(user)}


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
