# SPDX-License-Identifier: MIT
"""TEN-04: a private file of one company is not read by another company through its address.

Expected behaviour comes from task TEN-04:

- TEN-04-A: a member of company B asks for a private file of company A by its direct address.
  The request is refused on A's host with B's session, on B's host with a site header that names
  A, on B's own host and with a temporary download address (CC-189) that A issued. B's
  Administrator session is refused too: that user exists on every site, so only the site the
  session is bound to tells the companies apart. No byte of the file reaches B.
- TEN-04-B: a member of company A who may read the record of the file reads the same file through
  both addresses. A member of A without the read role on the record is refused.

Each company is its own Frappe site (CC-197), so its files lie in its own folder and its records in
its own database. The test sends each request along the Frappe 16 request path:

1. `frappe/app.py` `init_request` opens the site named by `X-Frappe-Site-Name` or by the host.
2. The `before_request` hook `platform_core.identity.session_policy.before_request` calls
   `platform_core.site_guard.verify_current_request` (CC-03).
3. `/private/files/<name>` goes to `download_private_file` (`frappe/utils/response.py:294`). It
   refuses a guest and asks `File.is_downloadable` for every matching File record
   (`frappe/core/doctype/file/utils.py:485`). The File permission is Frappe's File rule
   (`frappe/core/doctype/file/file.py:1133`) and the platform `has_permission` hook, whose file part
   is `platform_core.access.files.record_allows_read` (CC-35).
4. `/api/method/platform_core.api.access.download_file` calls
   `platform_core.access.files.open_download_link` (CC-189).

The product code of steps 2 to 4 runs unchanged. Frappe is a small stand-in. In the test both
sites share one session store, the worst case, so the product guard refuses a foreign session and
not a missing session row. All companies, users, records and files are invented `ten-04` samples in
a temporary folder. No server, key or production data is used.
"""

from __future__ import annotations

import importlib
import importlib.util
import secrets
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

SITE_A = "a.ten-04.localhost"
SITE_B = "b.ten-04.localhost"
DOCTYPE = "TEN04 Contract"
READER_ROLE = "TEN04 Reader"
A_UPLOADER = "uploader@a.ten-04.example.test"
A_READER = "reader@a.ten-04.example.test"
A_NO_ROLE = "no-role@a.ten-04.example.test"
B_READER = "reader@b.ten-04.example.test"
A_RECORD = "TEN04-A-0001"
B_RECORD = "TEN04-B-0001"
A_FILE_NAME = "ten04-contract-a.txt"
B_FILE_NAME = "ten04-contract-b.txt"
A_FILE_URL = f"/private/files/{A_FILE_NAME}"
A_CONTENT = b"TEN-04 sample contract of company A"
B_CONTENT = b"TEN-04 sample contract of company B"
DOWNLOAD_ROUTE = "/api/method/platform_core.api.access.download_file"
SITE_HEADER = "X-Frappe-Site-Name"


class StandInPermissionError(Exception):
	http_status_code = 403


class StandInValidationError(Exception):
	http_status_code = 417


class StandInDoesNotExistError(LookupError):
	http_status_code = 404


class ForbiddenError(Exception):
	"""Like `werkzeug.exceptions.Forbidden`, which `download_private_file` raises."""

	code = 403


class NotFoundError(Exception):
	code = 404


def untranslated(text, context=None):
	"""The stand-in translation keeps the English source text."""
	return text


class StandInDict(dict):
	"""Like `frappe._dict`: a dict with attribute access."""

	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, attribute):
		self[key] = attribute


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _import_stand_ins() -> dict[str, types.ModuleType]:
	"""Only the names the product modules import outside a Frappe bench."""

	class Criterion:
		@staticmethod
		def all(conditions):
			return tuple(conditions)

	frappe_module = _module(
		"frappe",
		_=untranslated,
		ValidationError=StandInValidationError,
		PermissionError=StandInPermissionError,
		DoesNotExistError=StandInDoesNotExistError,
	)
	frappe_module.__path__ = []
	return {
		"frappe": frappe_module,
		"frappe.utils": _module("frappe.utils"),
		"frappe.utils.password": _module("frappe.utils.password", get_encryption_key=None),
		"frappe.utils.response": _module(
			"frappe.utils.response", make_access_log=None, send_private_file=None
		),
		"pypika": _module("pypika"),
		"pypika.terms": _module("pypika.terms", Criterion=Criterion),
		"platform_core.access.engine": _module("platform_core.access.engine"),
		"platform_core.access.rules": _module("platform_core.access.rules", active_rules=dict),
	}


def _load_product_modules():
	names = ("platform_core.site_guard", "platform_core.access.files")
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _import_stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return tuple(importlib.import_module(name) for name in names)


site_guard, access_files = _load_product_modules()


@dataclass
class CompanySite:
	"""One company site: its own site key, private folder, member roles, records and File rows."""

	name: str
	folder: Path
	roles: dict[str, set[str]]
	records: set[str]
	key: str = field(default_factory=lambda: secrets.token_urlsafe(32))
	files: dict[str, dict] = field(default_factory=dict)


class StandInFrappe(types.ModuleType):
	"""The Frappe boundary the product code reads: the open site, the session and the records."""

	PermissionError = StandInPermissionError
	ValidationError = StandInValidationError
	DoesNotExistError = StandInDoesNotExistError
	_dict = StandInDict

	def __init__(self, sites: dict[str, CompanySite]):
		super().__init__("frappe")
		self.sites = sites
		self.local = SimpleNamespace()
		self.form_dict = StandInDict()
		self.cache = None
		self.access_log: list[tuple[str, str, str]] = []
		# Frappe's translation function. The product code calls `frappe._`.
		self.__dict__["_"] = untranslated

	@property
	def session(self):
		return self.local.session

	@property
	def site(self) -> CompanySite:
		return self.sites[self.local.site]

	def throw(self, message, exc=StandInValidationError):
		raise exc(message)

	def clear_last_message(self):
		return None

	def set_user(self, user):
		self.local.session.user = user

	def get_doc(self, doctype, name):
		row = self.site.files.get(name) if doctype == access_files.FILE else None
		if row is None:
			raise StandInDoesNotExistError(f"{doctype} {name} not found")
		return SiteFile(self, row)

	def has_permission(self, doctype, ptype="read", doc=None, user=None, throw=False):
		"""Role permission on the record of this site. A missing record raises like Frappe."""
		user = user or self.session.user
		if doc is not None and doc not in self.site.records:
			raise StandInDoesNotExistError(f"{doctype} {doc} not found")
		allowed = user == "Administrator" or READER_ROLE in self.site.roles.get(user, set())
		if not allowed and throw:
			raise StandInPermissionError(f"{user} may not {ptype} {doctype}")
		return allowed


class SiteFile(StandInDict):
	"""A File record of the open site with Frappe's download check."""

	def __init__(self, frappe, row: dict):
		super().__init__(row)
		object.__setattr__(self, "_frappe", frappe)

	def is_downloadable(self) -> bool:
		frappe = object.__getattribute__(self, "_frappe")
		user = frappe.session.user
		# Frappe's File rule (file.py:1133) and the platform hook (CC-35) must both pass.
		return file_rule_allows_read(frappe, self, user) and access_files.record_allows_read(self, user)


def file_rule_allows_read(frappe, file, user: str) -> bool:
	if user == "Administrator" or not file.is_private:
		return True
	if user != "Guest" and file.owner == user:
		return True
	if file.attached_to_doctype and file.attached_to_name:
		try:
			return frappe.has_permission(
				file.attached_to_doctype, "read", doc=file.attached_to_name, user=user
			)
		except StandInDoesNotExistError:
			return False
	return False


class TwoCompanies:
	"""Two company sites behind one Frappe 16 request path and one shared session store."""

	def __init__(self, root: Path):
		self.sites = {
			SITE_A: CompanySite(
				name=SITE_A,
				folder=root / SITE_A / "private" / "files",
				roles={A_UPLOADER: {READER_ROLE}, A_READER: {READER_ROLE}, A_NO_ROLE: set()},
				records={A_RECORD},
			),
			SITE_B: CompanySite(
				name=SITE_B,
				folder=root / SITE_B / "private" / "files",
				roles={B_READER: {READER_ROLE}},
				records={B_RECORD},
			),
		}
		self.frappe = StandInFrappe(self.sites)
		self.sessions: dict[str, StandInDict] = {}
		self.refusals: list[str] = []
		self._store(SITE_A, "TEN04FA001", A_FILE_NAME, A_RECORD, A_CONTENT)
		self._store(SITE_B, "TEN04FB001", B_FILE_NAME, B_RECORD, B_CONTENT)

	def _store(self, site: str, name: str, file_name: str, record: str, content: bytes):
		company = self.sites[site]
		company.folder.mkdir(parents=True, exist_ok=True)
		(company.folder / file_name).write_bytes(content)
		company.files[name] = {
			"name": name,
			"owner": A_UPLOADER if site == SITE_A else B_READER,
			"file_name": file_name,
			"file_url": f"/private/files/{file_name}",
			"is_private": 1,
			"attached_to_doctype": DOCTYPE,
			"attached_to_name": record,
		}

	def patches(self) -> ExitStack:
		stack = ExitStack()
		frappe = self.frappe
		stack.enter_context(patch.dict(sys.modules, {"frappe": frappe}))
		stack.enter_context(patch.object(access_files, "frappe", frappe))
		stack.enter_context(patch.object(access_files, "_", untranslated))
		stack.enter_context(patch.object(access_files, "get_encryption_key", lambda: frappe.site.key))
		stack.enter_context(patch.object(access_files, "make_access_log", self._access_log))
		stack.enter_context(patch.object(access_files, "send_private_file", self._send_private_file))
		return stack

	def _access_log(self, doctype, document, file_type):
		self.frappe.access_log.append((self.frappe.local.site, document, self.frappe.session.user))

	def _send_private_file(self, path: str, filename: str | None = None) -> SimpleNamespace:
		"""Like `send_private_file`: the path is read inside the open site's private folder."""
		target = self.frappe.site.folder / path.strip("/").split("files/", 1)[1]
		if not target.is_file():
			raise NotFoundError(path)
		return SimpleNamespace(data=target.read_bytes(), headers={})

	def _open(self, host: str, path: str, sid: str | None, headers: dict | None, args: dict | None):
		headers = dict(headers or {})
		# frappe/app.py init_request: the site header wins over the host.
		site = headers.get(SITE_HEADER) or host
		if site not in self.sites:
			raise NotFoundError(site)
		request = SimpleNamespace(
			method="GET",
			path=path,
			host=host,
			headers=headers,
			args=dict(args or {}),
			cookies={"sid": sid} if sid else {},
		)
		session = self.sessions.get(sid or "") or StandInDict(user="Guest", sid="Guest", data=StandInDict())
		self.frappe.form_dict = StandInDict(args or {})
		# CC-68 pins the site of a registered host before the other hooks run.
		self.frappe.local = SimpleNamespace(
			site=site,
			initialised=True,
			request=request,
			request_site=host if host in self.sites else None,
			session=session,
		)

	def sign_in(self, site: str, user: str) -> str:
		"""A sign-in on the company site. `on_session_creation` binds the session to the site."""
		sid = secrets.token_hex(16)
		self._open(site, "/api/method/login", None, None, None)
		session = StandInDict(user=user, sid=sid, data=StandInDict())
		self.frappe.local.session = session
		self.sessions[sid] = session
		with self.patches():
			site_guard.bind_current_session()
		return sid

	def get(self, host: str, path: str, sid: str | None = None, headers: dict | None = None, args=None):
		"""One GET request. The answer is `(status, body)`."""
		self._open(host, path, sid, headers, args)
		try:
			with self.patches():
				site_guard.verify_current_request(after_auth=False)
				if path.startswith("/private/files/"):
					return 200, self._download_private_file(path).data
				if path == DOWNLOAD_ROUTE:
					return 200, access_files.open_download_link(self.frappe.form_dict.get("token")).data
				raise NotFoundError(path)
		except (ForbiddenError, StandInPermissionError) as refusal:
			self.refusals.append(type(refusal).__name__)
			return 403, b""
		except NotFoundError:
			return 404, b""

	def issue_link(self, site: str, sid: str, file_name: str) -> str:
		"""`create_file_download_link` on the company site. The answer is the address path."""
		self._open(site, "/api/method/platform_core.api.access.create_file_download_link", sid, None, None)
		with self.patches():
			site_guard.verify_current_request(after_auth=False)
			return access_files.issue_download_link(file_name)["path"]

	def _download_private_file(self, path: str) -> SimpleNamespace:
		"""`download_private_file` and `find_file_by_url` of Frappe 16 on the open site."""
		frappe = self.frappe
		if frappe.session.user == "Guest":
			raise ForbiddenError(path)
		for row in frappe.site.files.values():
			file = SiteFile(frappe, row)
			if file.file_url == path and file.is_downloadable():
				frappe.access_log.append((frappe.local.site, file.name, frappe.session.user))
				return self._send_private_file(path.split("/private", 1)[1], filename=file.file_name)
		raise ForbiddenError(path)


def _link_args(path: str) -> dict:
	return {key: values[0] for key, values in parse_qs(urlsplit(path).query).items()}


class TestTen04FileCompanyIsolation(unittest.TestCase):
	def setUp(self):
		folder = tempfile.TemporaryDirectory(prefix="ten-04-")
		self.addCleanup(folder.cleanup)
		self.companies = TwoCompanies(Path(folder.name))

	def test_ten_04_a_second_company_cannot_read_file_by_direct_address(self):
		companies = self.companies
		b_sid = companies.sign_in(SITE_B, B_READER)
		# Administrator exists on every site, so only the site of the session tells the companies apart.
		b_admin_sid = companies.sign_in(SITE_B, "Administrator")
		a_sid = companies.sign_in(SITE_A, A_READER)
		link = companies.issue_link(SITE_A, a_sid, "TEN04FA001")
		attempts = {
			"B session on A's host": companies.get(SITE_A, A_FILE_URL, b_sid),
			"B host with A's site header": companies.get(SITE_B, A_FILE_URL, b_sid, {SITE_HEADER: SITE_A}),
			"B's own host": companies.get(SITE_B, A_FILE_URL, b_sid),
			"B administrator session on A's host": companies.get(SITE_A, A_FILE_URL, b_admin_sid),
			"B administrator with A's site header": companies.get(
				SITE_B, A_FILE_URL, b_admin_sid, {SITE_HEADER: SITE_A}
			),
			"no session on A's host": companies.get(SITE_A, A_FILE_URL),
			"A's link on B's host": companies.get(SITE_B, DOWNLOAD_ROUTE, b_sid, args=_link_args(link)),
			"A's link with B session on A's host": companies.get(
				SITE_A, DOWNLOAD_ROUTE, b_sid, args=_link_args(link)
			),
			"A's link with B administrator session on A's host": companies.get(
				SITE_A, DOWNLOAD_ROUTE, b_admin_sid, args=_link_args(link)
			),
		}

		for attempt, (status, body) in attempts.items():
			with self.subTest(attempt=attempt):
				self.assertIn(status, (403, 404))
				self.assertNotIn(A_CONTENT, body)
		self.assertEqual(companies.frappe.access_log, [], "B never reads a file of A")
		# The site guard and the download address refuse with the Frappe permission error.
		self.assertIn(StandInPermissionError.__name__, companies.refusals)
		# The same B member still reads B's own file, so the refusal above is about the company.
		self.assertEqual(companies.get(SITE_B, f"/private/files/{B_FILE_NAME}", b_sid), (200, B_CONTENT))

	def test_ten_04_b_same_company_permitted_member_reads_file(self):
		companies = self.companies
		reader_sid = companies.sign_in(SITE_A, A_READER)
		no_role_sid = companies.sign_in(SITE_A, A_NO_ROLE)

		self.assertEqual(companies.get(SITE_A, A_FILE_URL, reader_sid), (200, A_CONTENT))
		link = companies.issue_link(SITE_A, reader_sid, "TEN04FA001")
		self.assertEqual(
			companies.get(SITE_A, DOWNLOAD_ROUTE, reader_sid, args=_link_args(link)), (200, A_CONTENT)
		)
		self.assertEqual(
			companies.frappe.access_log, [(SITE_A, "TEN04FA001", A_READER), (SITE_A, "TEN04FA001", A_READER)]
		)

		# A member of the same company without the read role on the record is refused.
		self.assertEqual(companies.get(SITE_A, A_FILE_URL, no_role_sid), (403, b""))
		with self.assertRaises(StandInPermissionError):
			companies.issue_link(SITE_A, no_role_sid, "TEN04FA001")
		self.assertEqual(
			companies.get(SITE_A, DOWNLOAD_ROUTE, no_role_sid, args=_link_args(link)), (403, b"")
		)


if __name__ == "__main__":
	unittest.main()
