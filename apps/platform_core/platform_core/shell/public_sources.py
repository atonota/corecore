# SPDX-License-Identifier: MIT
"""CC-P631 (PUBLIC-14): per-App registry of public page publication sources.

Each installed App declares its own sources in its `hooks.py` under `public_page_providers`, either
as `{"source_key": "dotted.factory"}` or as a list of dotted factories whose result has `source_key`.
Frappe 16 `frappe.get_hooks(hook, app_name=app)` reads one App's declarations, so the registry knows
which App owns each source. Sources of an App closed on the site (`closed_app_modules`, the same key
as `platform_core.shell.app_modules.CLOSED_KEY`) are left out and serve no content. When no App
declares a source, for example without ERPNext or a project App, the registry stays empty.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

import frappe

PUBLIC_PAGE_PROVIDER_HOOK = "public_page_providers"
CLOSED_APPS_CONFIG_KEY = "closed_app_modules"
ALWAYS_OPEN_APPS = frozenset({"frappe", "platform_core"})
SOURCE_KEY_SHAPE = re.compile(r"[a-z][a-z0-9_]{1,63}")


def closed_apps() -> frozenset[str]:
	"""Return the Apps closed on the active site. Core Apps are never closed."""
	configured = frappe.conf.get(CLOSED_APPS_CONFIG_KEY)
	if not isinstance(configured, list | tuple):
		return frozenset()
	return frozenset(app for app in configured if isinstance(app, str)) - ALWAYS_OPEN_APPS


def _load(dotted_path: object) -> object | None:
	if not isinstance(dotted_path, str):
		return None
	factory = frappe.get_attr(dotted_path)
	return factory() if callable(factory) else factory


def _app_declarations(app: str) -> list[tuple[str, object]]:
	"""Return `(source_key, provider)` pairs declared by one App, in declaration order."""
	configured = frappe.get_hooks(PUBLIC_PAGE_PROVIDER_HOOK, app_name=app)
	declared: list[tuple[str, object]] = []
	if isinstance(configured, Mapping):
		for source_key, target_spec in configured.items():
			path_list = [target_spec] if isinstance(target_spec, str) else list(target_spec or ())
			if isinstance(source_key, str) and SOURCE_KEY_SHAPE.fullmatch(source_key) and path_list:
				declared.append((source_key, _load(path_list[-1])))
	elif isinstance(configured, list | tuple):
		for dotted_path in configured:
			provider = _load(dotted_path)
			source_key = getattr(provider, "source_key", None)
			if isinstance(source_key, str) and SOURCE_KEY_SHAPE.fullmatch(source_key):
				declared.append((source_key, provider))
	return [(source_key, provider) for source_key, provider in declared if provider is not None]


def registered_public_sources() -> dict[str, object]:
	"""Return `source_key -> provider` for every open installed App. The first App to claim a key keeps it."""
	from platform_core import subscription

	closed = closed_apps()
	registry: dict[str, object] = {}
	for app in frappe.get_installed_apps():
		if app in closed or not subscription.module_endpoints_open(app):
			continue
		for source_key, provider in _app_declarations(app):
			registry.setdefault(source_key, provider)
	return registry
