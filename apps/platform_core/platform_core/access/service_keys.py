# SPDX-License-Identifier: MIT
"""Per-key REST permissions, bounded by the site service account and its issuing manager."""

import json
import re
import secrets
from hashlib import sha256

import frappe
from frappe.api import API_URL_MAP, v1, v2
from frappe.utils import cint, now_datetime

from platform_core.access import tenant_admin
from platform_core.access.service_scope import ServiceAccountScope, current_scope, operation_code
from platform_core.audit_history import AuditEvent, append_audit_event

KEY = "PLT Service Key"
PUBLIC_FIELDS = ("name", "owner", "creation", "service_user", "operations", "revoked_at")


def _enabled(user):
	return (
		isinstance(user, str)
		and user not in ("", "Guest", "Administrator")
		and frappe.db.get_value("User", user, "enabled")
	)


def _deny():
	raise frappe.PermissionError


def _audit(subject, name):
	append_audit_event(AuditEvent(subject=subject, reference_doctype=KEY, reference_name=name))


class ServiceKeys:
	def __init__(self, scope: ServiceAccountScope):
		self.scope = scope

	def _check(self, service_user, issuer, operation):
		if not isinstance(operation, str) or not self.scope.allows(service_user, operation):
			_deny()
		doctype, _separator, action = operation.rpartition(":")
		if not doctype or action not in {"read", "write", "delete"} or doctype == KEY:
			_deny()
		for user in (issuer, service_user):
			if not frappe.has_permission(doctype, action, user=user):
				_deny()
		meta = frappe.get_meta(doctype)
		if meta.istable or meta.issingle:
			_deny()
		# REST returns the document after a write too. Do not expose fields hidden from the issuer.
		for permission in {"read", "write"} if action == "write" else {"read"}:
			if not set(meta.get_permlevel_access(permission, user=service_user)).issubset(
				meta.get_permlevel_access(permission, user=issuer)
			):
				_deny()
		return doctype, action

	def create(self, service_user, operations):
		tenant_admin.require_manager()
		if not isinstance(operations, list) or not operations or not _enabled(service_user):
			_deny()
		for operation in operations:
			self._check(service_user, frappe.session.user, operation)
		secret = secrets.token_urlsafe(32)
		key = frappe.get_doc(
			doctype=KEY,
			service_user=service_user,
			operations=json.dumps(sorted(set(operations))),
			token_hash=sha256(secret.encode()).hexdigest(),
		)
		# ignore-permissions: Only this manager-checked path inserts the private credential row.
		key.insert(ignore_permissions=True)
		_audit("Service key created", key.name)
		frappe.local.response_headers["Cache-Control"] = "no-store"
		return {"name": key.name, "secret": secret}

	def list_keys(self, start):
		tenant_admin.require_manager()
		if start < 0:
			raise frappe.ValidationError
		rows = frappe.get_all(
			KEY, fields=list(PUBLIC_FIELDS), order_by="creation desc, name desc", offset=start, limit=100
		)
		for row in rows:
			row.operations = json.loads(row.operations)
		return rows

	def revoke(self, key_id):
		tenant_admin.require_manager()
		if not isinstance(key_id, str) or not key_id.strip():
			raise frappe.DoesNotExistError
		key = frappe.db.get_value(KEY, key_id, ["name", "revoked_at"], as_dict=True, for_update=True)
		if not key:
			raise frappe.DoesNotExistError
		if not key.revoked_at:
			frappe.db.set_value(KEY, key.name, "revoked_at", now_datetime())
			_audit("Service key revoked", key.name)
		return {"name": key.name}

	def authenticate(self, request, secret):
		if frappe.session.user not in ("", "Guest") or not re.fullmatch(r"[A-Za-z0-9_-]{43}", secret):
			raise frappe.AuthenticationError
		key = frappe.db.get_value(
			KEY, {"token_hash": sha256(secret.encode()).hexdigest()}, list(PUBLIC_FIELDS), as_dict=True
		)
		if not key or key.revoked_at or not _enabled(key.service_user):
			raise frappe.AuthenticationError
		if key.owner != "Administrator" and (
			not _enabled(key.owner)
			or not set(frappe.get_roles(key.owner)) & {"System Manager", tenant_admin.ROLE}
		):
			raise frappe.AuthenticationError
		form = frappe.local.form_dict
		operation = operation_code(request, form)
		if form.get("cmd") or operation not in json.loads(key.operations):
			_deny()
		doctype, action = self._check(key.service_user, key.owner, operation)
		endpoint, args = API_URL_MAP.bind_to_environ(request.environ).match()
		if endpoint in (v1.document_list, v2.document_list):
			# Intersect the two users' record permissions. Never accept a client override of this filter.
			if set(form) - {"limit", "start", "limit_start", "limit_page_length"}:
				_deny()
			start = cint(form.get("start", form.get("limit_start")))
			limit = cint(form.get("limit", form.get("limit_page_length", 20)))
			if start < 0 or not 1 <= limit <= 100:
				_deny()
			names = frappe.get_list(doctype, pluck="name", user=key.owner, offset=start, limit=limit)
			form.clear()
			form.limit = limit
			form.filters = json.dumps([["name", "in", names]])
		elif args.get("name"):
			doc = frappe.get_doc(doctype, args["name"])
			if not doc.has_permission(action, user=key.owner):
				_deny()
			if action == "write":
				if not doc.has_permission("read", user=key.owner):
					_deny()
				# Both API versions must update only the record checked above.
				changes = v1.get_request_form_data() if endpoint is v1.update_doc else form
				if not isinstance(changes, dict) or set(changes) - set(
					doc.meta.get_permitted_fieldnames(user=key.owner, permission_type="write")
				):
					_deny()
		else:
			_deny()
		frappe.set_user(key.service_user)
		frappe.local.form_dict = form


def site_keys():
	return ServiceKeys(current_scope())


def authenticate_request():
	request = getattr(frappe.local, "request", None)
	if request is None or request.method == "OPTIONS":
		return
	scheme, _separator, secret = request.headers.get("Authorization", "").partition(" ")
	if scheme.lower() == "servicekey":
		site_keys().authenticate(request, secret)
