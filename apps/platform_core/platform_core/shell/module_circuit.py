# SPDX-License-Identifier: MIT
"""HYB-ISO02: keep a module that keeps answering late away from the other modules.

CC-66 drops each late answer, but every new call would still wait the full time and hold a worker.
After LATE_LIMIT late answers in a row the module is paused for PAUSE_SECONDS. A paused module's
handler is not called. Other modules keep running. The state lives in the site cache, so each
tenant site has its own. The permission check runs before this gate on every call, so the first
call after the pause is authorized again. This does not isolate a crash inside the same process.
"""

import time

import frappe
from frappe import _

LATE_LIMIT = 3
PAUSE_SECONDS = 60
_PREFIX = "platform_core:module_circuit:"


class MonotonicClock:
	"""Production clock for time budgets (CC-66). It never goes back when the system time changes."""

	def seconds(self) -> float:
		return time.monotonic()


class ModuleTimeBudgetExceeded(frappe.ValidationError):
	"""A module action ran longer than its budget (CC-66). Its answer is not used."""

	http_status_code = 504


class ModuleUnavailable(frappe.ValidationError):
	"""The module is paused after late answers in a row. Its handler is not called."""

	http_status_code = 503


class ModuleCircuit:
	"""Count late answers per module in a cache with get_value, set_value and delete_value."""

	def __init__(self, cache) -> None:
		self._cache = cache

	def paused(self, app: str) -> bool:
		"""True while the module is paused. A cache error never blocks a call."""
		try:
			return self._cache.get_value(f"{_PREFIX}paused:{app}") == 1
		except Exception:
			return False

	def refuse_paused(self, app: str) -> None:
		"""Refuse a call to a paused module. The caller checks the permission before this."""
		if self.paused(app):
			raise ModuleUnavailable(_("The module is paused after late answers. Try again in a minute."))

	def late(self, app: str) -> None:
		"""Count one late answer. The last of LATE_LIMIT late answers in a row starts the pause."""
		key = f"{_PREFIX}late:{app}"
		try:
			count = int(self._cache.get_value(key) or 0) + 1
			if count < LATE_LIMIT:
				self._cache.set_value(key, count, expires_in_sec=PAUSE_SECONDS)
				return
			self._cache.set_value(f"{_PREFIX}paused:{app}", 1, expires_in_sec=PAUSE_SECONDS)
			self._cache.delete_value(key)
		except Exception:
			return

	def answered(self, app: str) -> None:
		"""An answer in time clears the count of late answers."""
		try:
			self._cache.delete_value(f"{_PREFIX}late:{app}")
		except Exception:
			return
