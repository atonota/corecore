# SPDX-License-Identifier: MIT
"""Module workspace visibility from plan capabilities.

Part of `platform_core.subscription` (CC-P505). Import the names from that module.
"""

# ruff: noqa: F821
# platform_core.subscription runs this file in its own namespace. Names that this file does not
# define or import come from subscription.py or from an earlier part in its _PARTS order.

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import uuid4

import frappe


@dataclass(frozen=True, slots=True)
class WorkspaceRecord:
	"""One shared workspace belonging to an installed module on the active site."""

	name: str
	module: str
	app: str
	standard: bool
	visible: bool


class WorkspaceVisibilityStore(Protocol):
	"""Persistence port reading and updating module workspace visibility on the current site."""

	def list_workspaces(self, app: str) -> Sequence[WorkspaceRecord]: ...

	def set_visibility(self, workspace: WorkspaceRecord, *, visible: bool) -> bool: ...

	def invalidate_navigation(self) -> None: ...


def _to_flag(raw_flag: object) -> bool:
	if isinstance(raw_flag, bool):
		return raw_flag
	if isinstance(raw_flag, (int, float)):
		return bool(int(raw_flag))
	if isinstance(raw_flag, str) and raw_flag.strip().isdigit():
		return bool(int(raw_flag.strip()))
	return bool(raw_flag)


class FrappeWorkspaceVisibilityStore:
	"""Reads and updates site-local module workspace visibility through Frappe's workspace layer."""

	def __init__(self, runtime: object = None) -> None:
		self._runtime = runtime

	def _active_runtime(self):
		return frappe if self._runtime is None else self._runtime

	@staticmethod
	def _custom_workspace_tools(active: object):
		if getattr(active, "__file__", None) is None:
			return None, None
		try:
			from frappe.desk.doctype.custom_workspace.custom_workspace import (
				get_customization,
				upsert_property_customization,
			)
		except ImportError:
			return None, None
		return get_customization, upsert_property_customization

	@staticmethod
	def _layer_visibility(active: object, workspace_name: str, get_customization) -> str | None:
		if callable(get_customization):
			customization = get_customization(workspace_name)
			if customization is not None:
				raw_vis = _read_row_field(customization, "visibility")
				return raw_vis if isinstance(raw_vis, str) else None
			return None
		database = getattr(active, "db", None)
		reader = getattr(database, "get_value", None)
		if callable(reader):
			stored_vis = reader("Custom Workspace", workspace_name, "visibility")
			return stored_vis if isinstance(stored_vis, str) else None
		return None

	def list_workspaces(self, app: str) -> Sequence[WorkspaceRecord]:
		if not isinstance(app, str) or not app or app in _CORE_MODULE_APPS:
			return ()
		active = self._active_runtime()
		query_all = getattr(active, "get_all", None)
		if not callable(query_all):
			return ()
		# list-limit: the module definitions of one installed application, fixed by its code.
		defined_modules = set(query_all("Module Def", filters={"app_name": app}, pluck="name") or ())
		if not defined_modules:
			return ()
		# list-limit: the shared workspaces of one installed application on this site.
		pages = query_all(
			"Workspace",
			filters={"public": 1, "module": ["in", sorted(defined_modules)]},
			fields=["name", "module", "is_hidden", "standard", "public"],
		)
		get_customization, _unused_upsert = self._custom_workspace_tools(active)
		records: list[WorkspaceRecord] = []
		for page in pages or ():
			page_name = _read_row_field(page, "name")
			module_name = _read_row_field(page, "module")
			if not isinstance(page_name, str) or not page_name or not isinstance(module_name, str):
				continue
			is_standard = _to_flag(_read_row_field(page, "standard"))
			base_hidden = _to_flag(_read_row_field(page, "is_hidden"))
			currently_visible = not base_hidden
			if is_standard:
				layer_vis = self._layer_visibility(active, page_name, get_customization)
				if layer_vis == "Hidden":
					currently_visible = False
				elif layer_vis == "Visible":
					currently_visible = True
			records.append(
				WorkspaceRecord(
					name=page_name,
					module=module_name,
					app=app,
					standard=is_standard,
					visible=currently_visible,
				)
			)
		return tuple(records)

	def set_visibility(self, workspace: WorkspaceRecord, *, visible: bool) -> bool:
		if workspace.visible == visible:
			return False
		active = self._active_runtime()
		target_visibility = "Visible" if visible else "Hidden"
		_unused_get, upsert_customization = self._custom_workspace_tools(active)
		if workspace.standard:
			if callable(upsert_customization):
				upsert_customization(workspace.name, visibility=target_visibility)
				return True
			database = getattr(active, "db", None)
			setter = getattr(database, "set_value", None)
			if callable(setter):
				setter("Custom Workspace", workspace.name, "visibility", target_visibility)
				return True
			return False
		database = getattr(active, "db", None)
		setter = getattr(database, "set_value", None)
		if not callable(setter):
			return False
		setter("Workspace", workspace.name, "is_hidden", 0 if visible else 1, update_modified=False)
		cache_service = getattr(active, "cache", None)
		delete_key = getattr(cache_service, "delete_key", None)
		if callable(delete_key):
			delete_key("bootinfo")
		return True

	def invalidate_navigation(self) -> None:
		active = self._active_runtime()
		cache_service = getattr(active, "cache", None)
		setter = getattr(cache_service, "set_value", None)
		if callable(setter):
			setter(_SHELL_PERMISSION_VERSION_KEY, uuid4().hex)
		local_ctx = getattr(active, "local", None)
		local_flags = getattr(local_ctx, "flags", None)
		if isinstance(local_flags, dict):
			local_flags.pop("platform_core_site_cache_changed", None)
		req_cache = getattr(local_ctx, "request_cache", None)
		if isinstance(req_cache, dict):
			req_cache.pop("get_workspaces", None)


class ModuleWorkspaceVisibilityService:
	"""Synchronize site-local module workspace visibility from plan capabilities (CC-P253)."""

	def __init__(
		self,
		gate: SubscriptionGate,
		store: WorkspaceVisibilityStore,
	) -> None:
		if gate is None or not callable(getattr(gate, "workspace_visible", None)):
			raise MissingServiceError(
				"ModuleWorkspaceVisibilityService needs a SubscriptionGate with workspace_visible()."
			)
		if store is None or not (
			callable(getattr(store, "list_workspaces", None))
			and callable(getattr(store, "set_visibility", None))
			and callable(getattr(store, "invalidate_navigation", None))
		):
			raise MissingServiceError(
				"ModuleWorkspaceVisibilityService needs a WorkspaceVisibilityStore."
			)
		self._gate = gate
		self._store = store

	def sync_app(self, app: str) -> dict[str, bool]:
		"""Apply plan-capability visibility to every shared workspace of `app` on this site."""
		if not isinstance(app, str) or app not in _settings():
			return {}
		workspaces = self._store.list_workspaces(app)
		if not workspaces:
			return {}
		decisions: dict[str, bool] = {}
		changed = False
		for workspace in workspaces:
			visible = bool(self._gate.workspace_visible(app, workspace.name))
			decisions[workspace.name] = visible
			if self._store.set_visibility(workspace, visible=visible):
				changed = True
		if changed:
			self._store.invalidate_navigation()
		return decisions

	def sync_all(self) -> dict[str, dict[str, bool]]:
		"""Synchronize workspace visibility for every subscription-managed app on this site."""
		outcomes: dict[str, dict[str, bool]] = {}
		for app in tuple(_settings()):
			app_decisions = self.sync_app(app)
			if app_decisions:
				outcomes[app] = app_decisions
		return outcomes


def workspace_visibility_service() -> ModuleWorkspaceVisibilityService:
	"""Build the production workspace visibility service with the subscription gate and site store."""
	return ModuleWorkspaceVisibilityService(
		subscription_gate(),
		FrappeWorkspaceVisibilityStore(),
	)


def _sync_managed_workspaces(app: str | None = None) -> dict[str, dict[str, bool]]:
	if getattr(_WORKSPACE_SYNC_STATE, "active", False):
		return {}
	_WORKSPACE_SYNC_STATE.active = True
	try:
		service = workspace_visibility_service()
		if app is not None:
			decisions = service.sync_app(app)
			return {app: decisions} if decisions else {}
		return service.sync_all()
	finally:
		_WORKSPACE_SYNC_STATE.active = False


def sync_module_workspaces(app: str | None = None) -> dict[str, dict[str, bool]]:
	"""Synchronize module workspace visibility on the current site from plan capabilities."""
	return _sync_managed_workspaces(app)


def managed_subscription_apps() -> frozenset[str]:
	"""Return application names configured under `platform_subscriptions` on the current site."""
	return frozenset(app for app in _settings() if isinstance(app, str) and app not in _CORE_MODULE_APPS)


def module_workspace_visible(app: str, workspace: str | None = None) -> bool:
	"""Return whether `app`'s workspace is visible on the current site under its active plan."""
	return subscription_gate().workspace_visible(app, workspace)


def module_endpoints_open(app: str, action: str | None = None) -> bool:
	"""Return whether `app`'s endpoints are authorized under its active plan, independent of UI visibility."""
	return subscription_gate().module_open(app, action)
