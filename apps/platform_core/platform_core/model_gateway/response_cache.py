# SPDX-License-Identifier: MIT
"""Reuse a model answer only for the same company and the same access (CC-152).

The cache is off by default. The site turns it on with `model_gateway_response_cache_seconds`.
A key holds the site, the user, the company and the access version of the user.
The access version changes when the roles, the company or the route rules change.
Then the old entries of the user are deleted before any read.
"""

import hashlib
import json

import frappe
from redis.exceptions import RedisError

SETTING = "model_gateway_response_cache_seconds"
MAX_SECONDS = 3600
PREFIX = "model_gateway:response:"
ROUTE_FIELDS = ("name", "enabled", "required_role", "data_policy", "modified")


def _digest(content):
	text = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
	return hashlib.sha256(text.encode()).hexdigest()


def lifetime():
	"""Return the entry lifetime in seconds. Zero or a wrong value turns the cache off."""
	configured = frappe.conf.get(SETTING, 0)
	if type(configured) is not int or not 0 <= configured <= MAX_SECONDS:
		return 0
	return configured


def company(user):
	"""Return the default company of the user, or an empty text."""
	return frappe.defaults.get_user_default("Company", user) or ""


def access_version(user, route):
	"""Return a digest of everything that grants this user the route."""
	return _digest(
		{
			"roles": sorted(set(frappe.get_roles(user))),
			"company": company(user),
			"route": {field: getattr(route, field, None) for field in ROUTE_FIELDS} if route else None,
		}
	)


class Slot:
	"""One cache place for one request of one user."""

	def __init__(self, route, request, provider_class=None):
		self.seconds = lifetime()
		if not self.enabled:
			return
		user = frappe.session.user
		self.owner = PREFIX + _digest({"site": frappe.local.site, "user": user})
		self.marker = self.owner + ":access"
		self.version = access_version(user, route)
		request_key = [request.messages, request.tools, request.schema, request.limit]
		request_task = getattr(request, "task", "completion")
		if request_task != "completion":
			request_key.append(request_task)
		self.key = ":".join(
			(
				self.owner,
				_digest({"company": company(user)}),
				self.version,
				_digest(
					{
						"route": getattr(route, "name", None),
						"provider": getattr(provider_class, "__qualname__", None),
						"request": request_key,
						# A spoken answer in de-CH is not the answer for ar-SA (CC-P321).
						"speech": [
							getattr(request, "speech_locale", None),
							getattr(request, "audio_output", False),
						],
					}
				),
			)
		)

	@property
	def enabled(self):
		return self.seconds > 0

	def read(self):
		"""Return the stored answer, or None. Entries of an old access version are deleted."""
		if not self.enabled:
			return None
		try:
			if frappe.cache.get_value(self.marker, use_local_cache=False) != self.version:
				frappe.cache.delete_keys(self.owner)
				frappe.cache.set_value(self.marker, self.version, expires_in_sec=self.seconds)
				return None
			entry = frappe.cache.get_value(self.key, use_local_cache=False)
		except RedisError:
			return None
		if not (isinstance(entry, dict) and entry.get("version") == self.version):
			return None
		answer = entry.get("answer")
		return dict(answer) if isinstance(answer, dict) else None

	def write(self, answer):
		if not self.enabled or not isinstance(answer, dict):
			return
		try:
			frappe.cache.set_value(self.marker, self.version, expires_in_sec=self.seconds)
			frappe.cache.set_value(
				self.key, {"version": self.version, "answer": dict(answer)}, expires_in_sec=self.seconds
			)
		except RedisError:
			pass
