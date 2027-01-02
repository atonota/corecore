# SPDX-License-Identifier: MIT
"""Trial of Ask ALYF as a read-only ERPNext specialist (CC-P377).

Ask ALYF is a separate app (AGPL-3.0). It is installed with a pinned version on a trial site
only. None of its code is copied into this app. It speaks only the Responses format, so its
model calls go through `platform_core.model_gateway.api.complete_responses`.

The trial opens only when the `ask_alyf_trial` site setting names the current site, a pinned
version, the source address, the AGPL-3.0 license and the read-only mode. The write mode never
opens. When a check fails, the specialist switch is turned off and the reason is returned.
After every model call the gateway record (`PLT AI Usage Log`) must show the call. If it does
not, the specialist is closed and stays closed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from .errors import CONTEXT, ToolDenied
from .specialist_access import is_shared_account

SPECIALIST_NAME = "ask_alyf"
TRIAL_CONFIG_KEY = "ask_alyf_trial"
READ_ONLY_MODE = "read_only"
REQUIRED_LICENSE = "AGPL-3.0"
# Explicit read-only tool allowlist for the Ask ALYF trial. Unlisted tools are refused.
ASK_ALYF_READ_TOOLS = frozenset(
	{
		"get",
		"get_count",
		"get_doc",
		"get_document",
		"get_doctype_schema",
		"get_list",
		"get_meta",
		"get_single_value",
		"get_value",
		"has_permission",
		"list_documents",
		"plt_get_document",
		"plt_get_doctype_schema",
		"plt_get_proposal",
		"plt_list_documents",
		"plt_run_report",
		"plt_search_doctypes",
		"run_report",
		"search_doctypes",
	}
)
# A pinned version is exact. Ranges such as `^1.4` or `>=1.4` are refused.
PINNED_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
APP_NAME = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
ROUTE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,139}$")


class TrialClosed(ToolDenied):
	"""The trial specialist is closed. `code` names the reason."""


class SwitchStore(Protocol):
	def get_override(self, specialist_name: str) -> bool | None: ...

	def set_override(self, specialist_name: str, enabled: bool) -> None: ...


@dataclass(frozen=True)
class TrialSettings:
	"""The trial record: where Ask ALYF runs, which version and under which license."""

	site: str
	app: str
	version: str
	source_url: str
	license: str
	mode: str
	route: str

	@classmethod
	def parse(cls, raw: Any) -> TrialSettings | None:
		"""Return the settings, or None when a value is missing or not allowed."""
		if not isinstance(raw, Mapping):
			return None
		fields = {field_name: raw.get(field_name) for field_name in cls.__dataclass_fields__}
		if not all(isinstance(field_text, str) and field_text.strip() for field_text in fields.values()):
			return None
		settings = cls(**{field_name: field_text.strip() for field_name, field_text in fields.items()})
		if (
			not PINNED_VERSION.match(settings.version)
			or not APP_NAME.match(settings.app)
			or not ROUTE_NAME.match(settings.route)
			or not settings.source_url.startswith("https://")
			or settings.license != REQUIRED_LICENSE
		):
			return None
		return settings


def _message(code: str) -> str:
	from frappe import _

	if code == "invalid_trial_settings":
		return _("The Ask ALYF trial record is missing or incomplete, so the specialist stays closed.", context=CONTEXT)
	if code == "not_trial_site":
		return _("Ask ALYF runs only on its trial site, so the specialist stays closed.", context=CONTEXT)
	if code == "write_mode_not_allowed":
		return _("Only the read-only mode of Ask ALYF can be opened, so the specialist stays closed.", context=CONTEXT)
	if code == "connection_unavailable":
		return _("Ask ALYF is not installed on this site, so the specialist stays closed.", context=CONTEXT)
	if code == "version_mismatch":
		return _(
			"The installed Ask ALYF version differs from the pinned version, so the specialist stays closed.",
			context=CONTEXT,
		)
	if code == "specialist_disabled":
		return _("The Ask ALYF specialist is switched off.", context=CONTEXT)
	return _(
		"The model call did not appear in the gateway record, so the Ask ALYF specialist was closed.",
		context=CONTEXT,
	)


def _site_settings() -> Any:
	import frappe

	return frappe.conf.get(TRIAL_CONFIG_KEY)


def _current_site() -> str | None:
	import frappe

	return getattr(frappe.local, "site", None)


def _current_user() -> str | None:
	import frappe

	return getattr(getattr(frappe, "session", None), "user", None)


def _installed_app_version(app: str) -> str | None:
	import importlib

	import frappe

	if app not in frappe.get_installed_apps():
		return None
	return getattr(importlib.import_module(app), "__version__", None)


def _usage_names_since(since: datetime) -> list[str]:
	from platform_core.model_gateway import api

	return api.recorded_calls_since(since)


def _now() -> datetime:
	from frappe.utils import now_datetime

	return now_datetime()


def _gateway_responses(route: str, body: Mapping[str, Any]) -> dict[str, Any]:
	from platform_core.model_gateway import api

	# Cached answers have no new usage record. This trial verifies one for each request.
	return api.complete_responses(
		route, body, read_only=True, allowed_tools=ASK_ALYF_READ_TOOLS, require_new_usage=True
	)


def _site_switch_store() -> SwitchStore:
	from .specialists import SiteConfigSpecialistSwitchStore

	return SiteConfigSpecialistSwitchStore()


class AskAlyfTrial:
	"""Open, run and close the read-only Ask ALYF trial specialist."""

	def __init__(
		self,
		*,
		settings_reader: Callable[[], Any] = _site_settings,
		site_reader: Callable[[], str | None] = _current_site,
		user_reader: Callable[[], str | None] = _current_user,
		app_version_reader: Callable[[str], str | None] = _installed_app_version,
		responses_client: Callable[[str, Mapping[str, Any]], dict[str, Any]] = _gateway_responses,
		usage_reader: Callable[[datetime], list[str]] = _usage_names_since,
		clock: Callable[[], datetime] = _now,
		switch_store: SwitchStore | None = None,
	) -> None:
		self._settings_reader = settings_reader
		self._site_reader = site_reader
		self._user_reader = user_reader
		self._app_version_reader = app_version_reader
		self._usage_reader = usage_reader
		self._clock = clock
		self._switch_store = switch_store or _site_switch_store()
		self._responses_client = responses_client

	def status(self) -> dict[str, Any]:
		"""Return whether the trial is open, the reason when closed, and the trial record."""
		raw = self._settings_reader()
		settings = TrialSettings.parse(raw)
		code = self._closed_code(raw, settings)
		record = raw if isinstance(raw, Mapping) else {}
		return {
			"specialist": SPECIALIST_NAME,
			"open": code is None,
			"code": code,
			"reason": _message(code) if code is not None else None,
			"license": record.get("license"),
			"source_url": record.get("source_url"),
			"version": record.get("version"),
			"mode": record.get("mode"),
		}

	def complete(self, body: Mapping[str, Any]) -> dict[str, Any]:
		"""Run one Responses request of Ask ALYF through the gateway in read-only mode."""
		from frappe import _

		settings = self._open_settings()
		if is_shared_account(self._user_reader()):
			raise ToolDenied(
				"identity_not_propagated",
				_("A specialist must run as the signed-in user, not a shared account.", context=CONTEXT),
			)
		started_at = self._clock()
		answer = self._responses_client(settings.route, body)
		recorded = self._usage_reader(started_at)
		if not recorded:
			self._close()
			raise TrialClosed("gateway_record_missing", _message("gateway_record_missing"))
		answer["metadata"]["gateway_log"] = list(recorded)
		return answer

	def _open_settings(self) -> TrialSettings:
		raw = self._settings_reader()
		settings = TrialSettings.parse(raw)
		code = self._closed_code(raw, settings)
		if code is not None:
			if code != "specialist_disabled":
				self._close()
			raise TrialClosed(code, _message(code))
		return settings

	def _closed_code(self, raw: Any, settings: TrialSettings | None) -> str | None:
		if isinstance(raw, Mapping) and raw.get("mode") not in (None, READ_ONLY_MODE):
			return "write_mode_not_allowed"
		if settings is None:
			return "invalid_trial_settings"
		if settings.mode != READ_ONLY_MODE:
			return "write_mode_not_allowed"
		if settings.site != self._site_reader():
			return "not_trial_site"
		installed_version = self._app_version_reader(settings.app)
		if installed_version is None:
			return "connection_unavailable"
		if installed_version != settings.version:
			return "version_mismatch"
		if self._switch_store.get_override(SPECIALIST_NAME) is False:
			return "specialist_disabled"
		return None

	def _close(self) -> None:
		self._switch_store.set_override(SPECIALIST_NAME, False)


def complete(body: Mapping[str, Any]) -> dict[str, Any]:
	"""Entry point that the separately installed Ask ALYF app calls in process."""
	return AskAlyfTrial().complete(body)


__all__ = [
	"ASK_ALYF_READ_TOOLS",
	"READ_ONLY_MODE",
	"REQUIRED_LICENSE",
	"SPECIALIST_NAME",
	"TRIAL_CONFIG_KEY",
	"AskAlyfTrial",
	"TrialClosed",
	"TrialSettings",
	"complete",
]
