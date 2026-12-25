# SPDX-License-Identifier: MIT
"""Delivery package of one organization: its records and their attachments in one archive (CC-29).

Each company has its own Frappe site. The site setting `keycloak_organization_id` names the company.
The caller names the organization. The package is built only when that name equals the site's own
organization. Another organization's data lives on another site, so it can never enter the package.

The records come from the DocTypes of the modules that are installed and enabled on the site
(`Registry.apps`). The attachments are the stored `File` rows attached to exactly these records. A
file is read from this site's own file folder. A file with the same name on another site is a
different file and is never read.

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
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
_UNSAFE_NAME = re.compile(r"[^\w.\- ]+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class Attachment:
	"""One stored file attached to one record."""

	file_id: str
	file_name: str
	doctype: str
	record: str
	content: bytes


class SiteSource:
	"""Reads the current Frappe site. Every query stays on this site's own database and file folder."""

	def __init__(self, user: str):
		self._user = user

	def organization(self) -> str:
		from platform_core.identity.site_membership import site_organization

		return site_organization()

	def doctypes(self) -> tuple[str, ...]:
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
		for row in rows:
			# A child table has no permission rows of its own. Its parent DocType is checked.
			if not row.istable and not frappe.has_permission(row.name, "read", user=self._user):
				raise PermissionError(row.name)
		return tuple(row.name for row in rows)

	def records(self, doctype: str) -> list[dict]:
		import frappe

		# list-limit: the delivery package must hold every record. A limit would drop records silently.
		return [dict(row) for row in frappe.get_all(doctype, fields=["*"], order_by="name asc")]

	def attachments(self, doctype: str, names: frozenset[str]) -> list[Attachment]:
		import frappe

		if not names:
			return []
		# The record names are matched here, so a large DocType never builds a huge SQL list.
		# list-limit: the delivery package must hold every attachment of the selected records.
		rows = frappe.get_all(
			"File",
			filters={"attached_to_doctype": doctype, "is_folder": 0},
			fields=["name", "file_name", "file_url", "attached_to_name"],
			order_by="name asc",
		)
		found = []
		for row in rows:
			if row.attached_to_name not in names or not str(row.file_url or "").startswith(
				STORED_FILE_PREFIXES
			):
				continue
			# No encoding list keeps the stored bytes. Frappe would decode a text file otherwise
			# (frappe/core/doctype/file/file.py, File.get_content, version-16 lines 808-844).
			content = frappe.get_doc("File", row.name).get_content(encodings=())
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

	def __init__(self, source):
		self._source = source

	def build(self, organization: str) -> bytes:
		"""Return the archive bytes. Another organization's name raises `PermissionError`."""
		requested = organization.strip() if isinstance(organization, str) else ""
		own = self._source.organization()
		if not requested or not own or requested != own:
			raise PermissionError("organization")

		doctype_entries, file_entries, parts = [], [], {}
		for doctype in self._source.doctypes():
			records = self._source.records(doctype)
			names = frozenset(str(record["name"]) for record in records)
			attachments = [
				attachment
				for attachment in self._source.attachments(doctype, names)
				if attachment.doctype == doctype and attachment.record in names
			]
			record_path = f"records/{_safe_name(doctype)}.json"
			parts[record_path] = _json(records)
			doctype_entries.append(
				{
					"doctype": doctype,
					"path": record_path,
					"record_count": len(records),
					"file_count": len(attachments),
				}
			)
			for attachment in attachments:
				file_path = f"files/{_safe_name(attachment.file_id)}/{_safe_name(attachment.file_name)}"
				if file_path in parts:
					raise ValueError(f"duplicate package path: {file_path}")
				parts[file_path] = attachment.content
				file_entries.append(
					{
						"path": file_path,
						"file_id": attachment.file_id,
						"file_name": attachment.file_name,
						"doctype": doctype,
						"record": attachment.record,
						"size": len(attachment.content),
						"sha256": hashlib.sha256(attachment.content).hexdigest(),
					}
				)

		manifest = {
			"format": PACKAGE_FORMAT,
			"organization": own,
			"record_count": sum(entry["record_count"] for entry in doctype_entries),
			"file_count": len(file_entries),
			"doctypes": doctype_entries,
			"files": file_entries,
		}
		return _archive({MANIFEST: _json(manifest), **parts})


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
