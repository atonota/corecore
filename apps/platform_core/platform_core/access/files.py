"""The file list on governed document types (G-121).

A private file is read through the record it is attached to. Frappe's `File` hook asks the
record (`frappe/core/doctype/file/file.py:1108`), so the single file and its download already
follow the rule. Frappe's list condition for `File` looks only at the document type of the
record (`file.py:1128`). A user who may read the type would see every attachment of it in the
file list: the file name and the name of the record it belongs to.

The engine adds one condition to the file list. A file attached to a governed document type is
listed only if its record passes the list rule of the user. Other files are left to Frappe.

A private file attached to a record is opened only for a user who may read the record (CC-35).
Frappe lets the owner of a file, and anyone the file is shared with, read it without asking the
record (`frappe/core/doctype/file/file.py`, `has_permission`). So the record is asked again on
every download and on every read of the file document. Public files are left to Frappe.

A temporary download address opens one private file for one minute (CC-189). The address carries
the file, the record the file is attached to, the member and the end time, signed with the site
key. Every read checks the signature, the end time, the member, the record of the file and the
record permission again. At the end time the address is closed for good. Nothing is stored, so
no scheduled job is needed to clean up old addresses.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import time
from urllib.parse import quote

import frappe
from frappe import _
from frappe.utils.password import get_encryption_key
from frappe.utils.response import make_access_log, send_private_file
from pypika.terms import Criterion

from platform_core.access import engine, rules

FILE = "File"


def record_allows_read(file, user: str | None = None) -> bool:
	"""May the user read the record a private file is attached to? `True` if the rule does not apply."""
	if not file.get("is_private"):
		return True
	doctype, name = file.get("attached_to_doctype"), file.get("attached_to_name")
	if not doctype or not name:
		return True
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	try:
		return bool(frappe.has_permission(doctype, "read", doc=name, user=user))
	except frappe.DoesNotExistError:
		# The record was deleted. Nobody can read it, so nobody gets its private file.
		frappe.clear_last_message()
		return False


def list_criterion(user: str) -> Criterion | None:
	"""The condition for the file list. Returns `None` if no document type is governed."""
	governed = sorted(rules.active_rules())
	if not governed:
		return None
	file = frappe.qb.DocType(FILE)
	conditions = []
	for doctype in governed:
		table = frappe.qb.DocType(doctype)
		visible = frappe.qb.from_(table).select(table.name).where(engine.list_criterion(doctype, user))
		conditions.append(
			file.attached_to_doctype.isnull()
			| (file.attached_to_doctype != doctype)
			| file.attached_to_name.isin(visible)
		)
	return Criterion.all(conditions)


DOWNLOAD_LIFETIME_SECONDS = 60
DOWNLOAD_METHOD = "platform_core.api.access.download_file"
# The signing key is derived from the site key, so it is used for nothing else.
DOWNLOAD_KEY_PURPOSE = b"platform_core.access.files.download_link"
TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{1,1024}\.[A-Za-z0-9_-]{43}")
DOWNLOAD_HEADERS = {
	"Cache-Control": "private, no-store",
	"Referrer-Policy": "no-referrer",
	"X-Robots-Tag": "noindex, nofollow",
}
UNAVAILABLE = "This download address is not valid."
EXPIRED = "This download address has expired."


def _now() -> int:
	return int(time.time())


def _encode(payload: dict) -> str:
	text = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
	return base64.urlsafe_b64encode(text).rstrip(b"=").decode("ascii")


def _decode(body: str) -> dict:
	return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _signature(body: str) -> str:
	key = hmac.new(str(get_encryption_key()).encode(), DOWNLOAD_KEY_PURPOSE, hashlib.sha256).digest()
	digest = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
	return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _refuse(message: str = UNAVAILABLE):
	frappe.throw(_(message), frappe.PermissionError)


def _load_file(name: str):
	try:
		return frappe.get_doc(FILE, name)
	except frappe.DoesNotExistError:
		frappe.clear_last_message()
		return None


def _member() -> str:
	user = frappe.session.user
	if not user or user == "Guest":
		_refuse()
	return user


def issue_download_link(file_name: str) -> dict:
	"""Make a one-minute download address for a private file of a record the member may read."""
	user = _member()
	file = _load_file(file_name) if isinstance(file_name, str) and file_name else None
	if (
		not file
		or not file.get("is_private")
		or not file.get("attached_to_doctype")
		or not file.get("attached_to_name")
		or not file.is_downloadable()
	):
		_refuse()
	expires_at = _now() + DOWNLOAD_LIFETIME_SECONDS
	body = _encode(
		{
			"file": file.name,
			"doctype": file.attached_to_doctype,
			"record": file.attached_to_name,
			"user": user,
			"exp": expires_at,
		}
	)
	token = f"{body}.{_signature(body)}"
	return {
		"path": f"/api/method/{DOWNLOAD_METHOD}?token={quote(token)}",
		"expires_at": expires_at,
		"expires_in": DOWNLOAD_LIFETIME_SECONDS,
	}


def _verified_payload(token: object) -> dict:
	if not isinstance(token, str) or not TOKEN_SHAPE.fullmatch(token):
		_refuse()
	body, signature = token.split(".")
	if not hmac.compare_digest(_signature(body), signature):
		_refuse()
	try:
		payload = _decode(body)
	except ValueError:
		_refuse()
	if not isinstance(payload, dict) or type(payload.get("exp")) is not int:
		_refuse()
	return payload


def open_download_link(token: object):
	"""Send the file of a temporary download address. Every read checks the whole right again."""
	payload = _verified_payload(token)
	# The time limit is checked on every read. At the end time the address is closed.
	if _now() >= payload["exp"]:
		_refuse(EXPIRED)
	user = _member()
	if not hmac.compare_digest(str(payload.get("user")), user):
		_refuse()
	file = _load_file(str(payload.get("file")))
	if (
		not file
		or not file.get("is_private")
		or file.get("attached_to_doctype") != payload.get("doctype")
		or file.get("attached_to_name") != payload.get("record")
		or not str(file.get("file_url") or "").startswith("/private/")
		# The record permission and the closed report rule are asked again (CC-35).
		or not file.is_downloadable()
	):
		_refuse()
	make_access_log(doctype=FILE, document=file.name, file_type=os.path.splitext(file.file_url)[-1][1:])
	response = send_private_file(file.file_url.split("/private", 1)[1], filename=file.file_name)
	response.headers.update(DOWNLOAD_HEADERS)
	return response
