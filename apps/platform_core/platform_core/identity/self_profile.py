# SPDX-License-Identifier: MIT
"""The signed-in user's own profile and notification settings (CC-P245, G-99).

Contract: `contracts/platform_core-identity.openapi.yaml`, paths under `platform_core.api.profile`.

- The person comes only from the session. A body `user` that names another person gets 403.
- The profile update changes only the name, the profile image, the language and the time zone.
- The e-mail is Keycloak's. A body `email` is refused with 400 `EmailChangeNotAllowed`.
- Passwords and sessions stay in Keycloak. Every reply carries Keycloak's account page address.
"""

from collections.abc import Callable, Mapping
from zoneinfo import available_timezones

import frappe
from frappe import _
from frappe.desk.doctype.notification_settings.notification_settings import create_notification_settings

from platform_core.identity import site_settings
from platform_core.identity.exceptions import EmailChangeNotAllowed, InvalidInput, KeycloakSettingsMissing

# An unset switch counts as on, like Frappe's defaults.
from platform_core.locale_chain import is_open_language
from platform_core.notification_email import _is_flag_open, normalize_locale

CONTEXT = "platform_core.identity"
USER = "User"
LANGUAGE = "Language"
NOTIFICATION_SETTINGS = "Notification Settings"

PROFILE_FIELDS = ("first_name", "last_name", "user_image", "language", "time_zone")
EMAIL_FIELDS = frozenset({"email", "new_email"})
# The switches of Frappe's “Notification Settings” that a user may change for themselves.
NOTIFICATION_FIELDS = (
	"enabled",
	"enable_email_notifications",
	"enable_email_mention",
	"enable_email_assignment",
	"enable_email_threads_on_assigned_document",
	"enable_email_event_reminders",
	"enable_email_share",
)
NAME_LIMIT = 140
IMAGE_LIMIT = 1000
IMAGE_PREFIXES = ("/files/", "/private/files/")
# The transport adds `cmd`. It is never a field.
TRANSPORT_FIELDS = frozenset({"cmd"})


def keycloak_account_url(issuer: Callable[[], str]) -> str | None:
	"""Keycloak's own account page: passwords, sessions and second factors stay there.

	Without Keycloak settings the reply carries `null`. The profile itself still works.
	"""
	try:
		return f"{issuer().rstrip('/')}/account"
	except KeycloakSettingsMissing:
		if hasattr(frappe, "clear_last_message"):
			frappe.clear_last_message()
		return None


class SelfProfile:
	"""Reads and changes the session user's own `User` and `Notification Settings` records."""

	def __init__(
		self,
		db,
		get_doc,
		issuer: Callable[[], str],
		create_notification_settings: Callable[[str], None],
		time_zones: Callable[[], set[str]] | None = None,
	):
		self._db = db
		self._get_doc = get_doc
		self._issuer = issuer
		self._create_notification_settings = create_notification_settings
		self._time_zones = time_zones or available_timezones

	# --- the guards every endpoint runs first ---

	@staticmethod
	def require_self(session_user: str, body: Mapping[str, object]) -> str:
		"""A `user` that names another person gets 403. The session always chooses the person."""
		named = body.get("user")
		if named not in (None, "") and named != session_user:
			frappe.throw(
				_("You can only read or change your own profile.", context=CONTEXT), frappe.PermissionError
			)
		return session_user

	@staticmethod
	def reject_unknown(body: Mapping[str, object], allowed: tuple[str, ...]) -> None:
		"""The e-mail gets its own 400. Any other unknown field gets 400 `InvalidInput`."""
		if EMAIL_FIELDS & set(body):
			frappe.throw(
				_(
					"The e-mail address cannot be changed here. Change it on the account page.",
					context=CONTEXT,
				),
				EmailChangeNotAllowed,
			)
		unknown = sorted(set(body) - set(allowed) - {"user"} - TRANSPORT_FIELDS)
		if unknown:
			frappe.throw(_("Unknown field: {0}", context=CONTEXT).format(", ".join(unknown)), InvalidInput)

	# --- profile ---

	def read_profile(self, user: str) -> dict:
		doc = self._get_doc(USER, user)
		return {
			"user": doc.name,
			"email": doc.email,
			"first_name": doc.first_name,
			"last_name": doc.last_name or None,
			"full_name": doc.full_name,
			"user_image": doc.user_image or None,
			# A closed language is not offered or accepted back, so the form starts empty (D-19).
			"language": doc.language if is_open_language(doc.language) else None,
			"time_zone": doc.time_zone or None,
			"account_url": keycloak_account_url(self._issuer),
		}

	def update_profile(self, user: str, changes: Mapping[str, object]) -> dict:
		values = {field: changes[field] for field in PROFILE_FIELDS if field in changes}
		if not values:
			frappe.throw(_("Send at least one profile field.", context=CONTEXT), InvalidInput)
		checked = {field: getattr(self, f"_check_{field}")(sent) for field, sent in values.items()}
		doc = self._get_doc(USER, user)
		for field, sent in checked.items():
			setattr(doc, field, sent)
		# ignore-permissions: `require_self` checked that the record is the session user's own. Frappe gives a
		# panel account no write right on `User`, and only the five checked profile fields are set.
		doc.save(ignore_permissions=True)  # nosemgrep: frappe-ignore-permissions
		return self.read_profile(user)

	@staticmethod
	def _check_first_name(first_name: object) -> str:
		if not isinstance(first_name, str) or not first_name.strip() or len(first_name.strip()) > NAME_LIMIT:
			frappe.throw(
				_("The first name is required and has at most 140 characters.", context=CONTEXT), InvalidInput
			)
		return first_name.strip()

	@staticmethod
	def _check_last_name(last_name: object) -> str:
		if last_name is None:
			return ""
		if not isinstance(last_name, str) or len(last_name.strip()) > NAME_LIMIT:
			frappe.throw(_("The last name has at most 140 characters.", context=CONTEXT), InvalidInput)
		return last_name.strip()

	@staticmethod
	def _check_user_image(image_path: object) -> str:
		if image_path in (None, ""):
			return ""
		if (
			not isinstance(image_path, str)
			or len(image_path) > IMAGE_LIMIT
			or not image_path.startswith(IMAGE_PREFIXES)
			or ".." in image_path
			or any(character.isspace() for character in image_path)
		):
			frappe.throw(
				_("The profile image must be a file uploaded to this site.", context=CONTEXT), InvalidInput
			)
		return image_path

	def _check_language(self, raw_language: object) -> str:
		language = normalize_locale(raw_language)
		if language is None or not self._db.exists(LANGUAGE, language):
			frappe.throw(_("This language is not open.", context=CONTEXT), InvalidInput)
		return language

	def _check_time_zone(self, zone_name: object) -> str:
		if not isinstance(zone_name, str) or zone_name not in self._time_zones():
			frappe.throw(_("This time zone is not known.", context=CONTEXT), InvalidInput)
		return zone_name

	# --- notification settings ---

	def read_notifications(self, user: str) -> dict:
		doc = self._notification_doc(user)
		reply = {field: _is_flag_open(getattr(doc, field, None)) for field in NOTIFICATION_FIELDS}
		reply["account_url"] = keycloak_account_url(self._issuer)
		return reply

	def update_notifications(self, user: str, changes: Mapping[str, object]) -> dict:
		values = {field: changes[field] for field in NOTIFICATION_FIELDS if field in changes}
		if not values:
			frappe.throw(_("Send at least one notification setting.", context=CONTEXT), InvalidInput)
		checked = {}
		for field, sent in values.items():
			flag = _strict_flag(sent)
			if flag is None:
				frappe.throw(_("A notification setting is true or false.", context=CONTEXT), InvalidInput)
			checked[field] = flag
		doc = self._notification_doc(user)
		for field, flag in checked.items():
			setattr(doc, field, int(flag))
		# Frappe's own rule lets a user write only their own settings (Notification Settings has_permission).
		doc.save()
		return self.read_notifications(user)

	def _notification_doc(self, user: str):
		if not self._db.exists(NOTIFICATION_SETTINGS, user):
			# Frappe creates the record lazily. A new user has none yet.
			self._create_notification_settings(user)
		return self._get_doc(NOTIFICATION_SETTINGS, user)


def _strict_flag(raw_flag: object) -> bool | None:
	if isinstance(raw_flag, bool):
		return raw_flag
	if raw_flag in (0, 1):
		return bool(raw_flag)
	if isinstance(raw_flag, str) and raw_flag.strip().lower() in {"0", "1", "true", "false"}:
		return raw_flag.strip().lower() in {"1", "true"}
	return None


def frappe_profile() -> SelfProfile:
	return SelfProfile(frappe.db, frappe.get_doc, site_settings.issuer, create_notification_settings)
