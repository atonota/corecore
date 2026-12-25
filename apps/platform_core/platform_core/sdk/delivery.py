# SPDX-License-Identifier: MIT
"""Delivery package of one organization: its records and their attachments in one archive (CC-29).

Each company has its own Frappe site. The site setting `keycloak_organization_id` names the company.
The caller names the organization. The package is built only when that name equals the site's own
organization. Another organization's data lives on another site, so it can never enter the package.

The records come from the DocTypes of the modules that are installed and enabled on the site
(`Registry.apps`). The attachments are the stored `File` rows attached to exactly these records. A
file is read from this site's own file folder. A file with the same name on another site is a
different file and is never read.

A package is complete or it is not built:

- Records and files are read with the caller's own rights (`frappe.get_list`), so the record rules
  of `platform_core.access` apply. When the caller cannot read every record or every attachment,
  the package is refused (`PackageRefusedError`). It never leaves records out silently.
- Child table rows enter only with a parent record that is in the package.
- A stored file that cannot be read stops the package (`PackageIncompleteError`).
- Attachment content above `MAX_CONTENT_BYTES` stops the package too, so one request cannot fill
  the worker's memory.

The archive holds:

- `manifest.json`: the organization, the record and file counts per DocType, the totals and one
  entry per file with its size and SHA-256 checksum,
- `records/<DocType>.json`: every record of the DocType,
- `files/<file id>/<file name>`: the stored content of each attachment.

Out of scope: the package is answered directly. No download link and no `File` record is created.
Internal site backups never enter the package. Links to remote files are not stored attachments, so
they are left out.
"""

from __future__ import annotations

import datetime
import decimal
import hashlib
import io
import json
import re
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

PACKAGE_FORMAT = "corecore.delivery/1"
MANIFEST = "manifest.json"
STORED_FILE_PREFIXES = ("/files/", "/private/files/")
# Sum of the attachment bytes in one package. The archive is built in memory.
MAX_CONTENT_BYTES = 256 * 1024 * 1024
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
_UNSAFE_NAME = re.compile(r"[^\w.\- ]+", re.UNICODE)


class PackageRefusedError(Exception):
	"""The caller may not receive the package. The message never names an organization."""


class PackageIncompleteError(Exception):
	"""The package cannot hold every record and attachment, so it is not built."""


@dataclass(frozen=True, slots=True)
class Attachment:
	"""One stored file attached to one record."""

	file_id: str
	file_name: str
	doctype: str
	record: str
	content: bytes


@dataclass(frozen=True, slots=True)
class PackageDocType:
	name: str
	is_child_table: bool


class SiteSource:
	"""Reads the current Frappe site. Every query stays on this site's own database and file folder."""

	def __init__(self, user: str):
		self._user = user

	def organization(self) -> str:
		from platform_core.identity.site_membership import site_organization

		return site_organization()

	def doctypes(self) -> tuple[PackageDocType, ...]:
		"""DocTypes of the enabled modules. A missing read right refuses the whole package."""
		import frappe

		from platform_core.sdk import Registry

		apps = Registry.current().apps()
		if not apps:
			return ()
		# list-limit: the module definitions of the enabled apps are a small settings table.
		modules = frappe.get_all("Module Def", filters={"app_name": ("in", apps)}, pluck="name")
		if not modules:
			return ()
		# list-limit: the DocTypes of the enabled modules are a small settings table.
		rows = frappe.get_all(
			"DocType",
			filters={"module": ("in", modules), "issingle": 0, "is_virtual": 0},
			fields=["name", "istable"],
			order_by="name asc",
		)
		found = tuple(PackageDocType(row.name, bool(row.istable)) for row in rows)
		for doctype in found:
			# A child table has no permission rows of its own. Its rows follow a readable parent.
			if not doctype.is_child_table and not frappe.has_permission(
				doctype.name, "read", user=self._user
			):
				raise PackageRefusedError(doctype.name)
		return found

	def records(self, doctype: str) -> list[dict]:
		"""Every record of the DocType, read with the caller's rights. A hidden record refuses."""
		import frappe

		# list-limit: the delivery package must hold every record. A limit would drop records silently.
		rows = frappe.get_list(doctype, fields=["*"], order_by="name asc", user=self._user)
		if len(rows) != frappe.db.count(doctype):
			raise PackageRefusedError(doctype)
		return [dict(row) for row in rows]

	def child_records(self, doctype: str, parents: Mapping[str, frozenset[str]]) -> list[dict]:
		"""Rows of a child table whose parent record is in the package."""
		import frappe

		# list-limit: the delivery package must hold every child row of the selected records.
		rows = frappe.get_all(doctype, fields=["*"], order_by="name asc")
		return [dict(row) for row in rows if str(row.get("parent")) in parents.get(row.get("parenttype"), ())]

	def attachments(self, doctype: str, names: frozenset[str]) -> list[Attachment]:
		"""Stored files of the records. A file the caller cannot read refuses the package."""
		import frappe

		if not names:
			return []
		filters = {"attached_to_doctype": doctype, "is_folder": 0}
		fields = ["name", "file_name", "file_url", "attached_to_name"]
		# The record names are matched here, so a large DocType never builds a huge SQL list.
		# list-limit: the delivery package must hold every attachment of the selected records.
		rows = frappe.get_all("File", filters=filters, fields=fields, order_by="name asc")
		wanted = [
			row
			for row in rows
			if row.attached_to_name in names and str(row.file_url or "").startswith(STORED_FILE_PREFIXES)
		]
		if not wanted:
			return []
		# list-limit: the File rule of platform_core.access must allow every selected attachment.
		readable = set(frappe.get_list("File", filters=filters, pluck="name", user=self._user))
		if any(row.name not in readable for row in wanted):
			raise PackageRefusedError("File")
		found = []
		for row in wanted:
			try:
				# No encoding list keeps the stored bytes. Frappe would decode a text file otherwise
				# (frappe/core/doctype/file/file.py, File.get_content, version-16 lines 808-844).
				content = frappe.get_doc("File", row.name).get_content(encodings=())
			except OSError as error:
				raise PackageIncompleteError(row.name) from error
			found.append(
				Attachment(
					file_id=row.name,
					file_name=row.file_name or row.name,
					doctype=doctype,
					record=row.attached_to_name,
					content=content.encode("utf-8") if isinstance(content, str) else bytes(content),
				)
			)
		return found


class DeliveryPackage:
	"""Builds the delivery archive of the source's own organization."""

	def __init__(self, source, max_content_bytes: int = MAX_CONTENT_BYTES):
		self._source = source
		self._max_content_bytes = max_content_bytes

	def build(self, organization: str) -> bytes:
		"""Return the archive bytes. Another organization's name raises `PackageRefusedError`."""
		requested = organization.strip() if isinstance(organization, str) else ""
		own = self._source.organization()
		if not requested or not own or requested != own:
			raise PackageRefusedError("organization")

		doctypes = self._source.doctypes()
		parents = [doctype.name for doctype in doctypes if not doctype.is_child_table]
		children = [doctype.name for doctype in doctypes if doctype.is_child_table]
		selected: dict[str, frozenset[str]] = {}
		doctype_entries, file_entries, parts = [], [], {}
		content_bytes = 0
		for doctype in parents:
			records = self._source.records(doctype)
			names = frozenset(str(record["name"]) for record in records)
			selected[doctype] = names
			attachments = [
				attachment
				for attachment in self._source.attachments(doctype, names)
				if attachment.doctype == doctype and attachment.record in names
			]
			doctype_entries.append(self._add_records(parts, doctype, records, len(attachments)))
			for attachment in attachments:
				content_bytes += len(attachment.content)
				if content_bytes > self._max_content_bytes:
					raise PackageIncompleteError("size")
				file_entries.append(_add_file(parts, attachment))
		for doctype in children:
			records = self._source.child_records(doctype, selected)
			doctype_entries.append(self._add_records(parts, doctype, records, 0))

		doctype_entries.sort(key=lambda entry: entry["doctype"])
		manifest = {
			"format": PACKAGE_FORMAT,
			"organization": own,
			"record_count": sum(entry["record_count"] for entry in doctype_entries),
			"file_count": len(file_entries),
			"doctypes": doctype_entries,
			"files": file_entries,
		}
		return _archive({MANIFEST: _json(manifest), **parts})

	@staticmethod
	def _add_records(parts: dict, doctype: str, records: list[dict], file_count: int) -> dict:
		record_path = f"records/{_safe_name(doctype)}.json"
		parts[record_path] = _json(records)
		return {
			"doctype": doctype,
			"path": record_path,
			"record_count": len(records),
			"file_count": file_count,
		}


def _add_file(parts: dict, attachment: Attachment) -> dict:
	file_path = f"files/{_safe_name(attachment.file_id)}/{_safe_name(attachment.file_name)}"
	if file_path in parts:
		raise PackageIncompleteError(f"duplicate package path: {file_path}")
	parts[file_path] = attachment.content
	return {
		"path": file_path,
		"file_id": attachment.file_id,
		"file_name": attachment.file_name,
		"doctype": attachment.doctype,
		"record": attachment.record,
		"size": len(attachment.content),
		"sha256": hashlib.sha256(attachment.content).hexdigest(),
	}


def package_file_name(organization: str) -> str:
	return f"{_safe_name(organization)}-delivery.zip"


def _safe_name(text: str) -> str:
	"""A single path part. Folder marks and leading dots are removed, so no part leaves its folder."""
	cleaned = _UNSAFE_NAME.sub("_", str(text)).strip(" .")
	return cleaned or "_"


def _plain(cell):
	"""JSON text for a record cell that JSON has no type for."""
	if isinstance(cell, (datetime.date, datetime.time, datetime.timedelta, decimal.Decimal)):
		return str(cell)
	if isinstance(cell, bytes):
		return cell.decode("utf-8", "replace")
	raise TypeError(type(cell).__name__)


def _json(document: Mapping | Iterable) -> bytes:
	return json.dumps(document, ensure_ascii=False, indent=1, sort_keys=True, default=_plain).encode("utf-8")


def _archive(parts: Mapping[str, bytes]) -> bytes:
	out = io.BytesIO()
	with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
		for name, body in parts.items():
			part = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
			part.compress_type = zipfile.ZIP_DEFLATED
			archive.writestr(part, body)
	return out.getvalue()
