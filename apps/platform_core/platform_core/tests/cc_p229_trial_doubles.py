# SPDX-License-Identifier: MIT
"""CC-P229: shared constants and in-memory doubles for the isolated support session trial sites."""

from __future__ import annotations

import copy
import io
import json
import types
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE.parents[2]
PRESS_PACKAGE = REPO_ROOT / "apps" / "press_tr" / "press_tr"
SUPPORT_SESSION_DOCTYPE = "PLT Support Session"
SUPPORT_SESSION_JSON = (
	PACKAGE / "identity" / "doctype" / "plt_support_session" / "plt_support_session.json"
)
PRESS_SUPPORT_CUSTOM_JSON = PRESS_PACKAGE / "press_identity" / "custom" / "support_access.json"

OPERATOR_USER = "destek.operator@cc-p229.example.test"
OPERATOR_ISSUER = "https://kimlik.cc-p229.example.test/realms/platform"
OPERATOR_SUBJECT = "00000000-0000-4000-8000-000000229a01"
KEYCLOAK_SESSION_ID = "00000000-0000-4000-8000-00000022951d"
CUSTOMER_OWNER = "musteri.sahip@cc-p229.example.test"
TENANT_ADMIN_USER = "yonetici@cc-p229.example.test"
SUPPORT_LOCAL_USER = "support-session@cc-p229.example.test"
APPROVED_SCOPE_RECORD = {"doctype": "ToDo", "name": "CC-P229-GOREV-1"}


def _build_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


class _AttrDict(dict):
	def __getattr__(self, key: str):
		return self.get(key)

	def __setattr__(self, key: str, assigned) -> None:
		self[key] = assigned


class _HttpReply(io.BytesIO):
	def __init__(self, body: dict, status: int = 200) -> None:
		super().__init__(json.dumps(body).encode("utf-8"))
		self.status = status

	def __enter__(self):
		return self

	def __exit__(self, *_unused) -> None:
		self.close()


class _TrialCache:
	"""Isolated site-scoped cache double supporting both Press and tenant operations."""

	def __init__(self, site_name: str) -> None:
		self._site_name = site_name
		self.entries: dict[str, object] = {}
		self.lifetimes: dict[str, int | None] = {}

	def make_key(self, raw_key: str) -> str:
		return f"{self._site_name}|{raw_key}"

	def set_value(self, raw_key: str, stored_value: object, expires_in_sec: int | None = None) -> None:
		scoped = self.make_key(raw_key)
		self.entries[scoped] = copy.deepcopy(stored_value)
		self.lifetimes[scoped] = expires_in_sec

	def get_value(self, raw_key: str, **_unused):
		scoped = self.make_key(raw_key)
		if scoped not in self.entries:
			return None
		return copy.deepcopy(self.entries[scoped])

	def delete_value(self, raw_key: str) -> None:
		scoped = self.make_key(raw_key)
		self.entries.pop(scoped, None)
		self.lifetimes.pop(scoped, None)

	def delete(self, *scoped_keys: str) -> int:
		removed = 0
		for scoped in scoped_keys:
			if self.entries.pop(scoped, None) is not None:
				self.lifetimes.pop(scoped, None)
				removed += 1
		return removed
