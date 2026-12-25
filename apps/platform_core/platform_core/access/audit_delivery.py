# SPDX-License-Identifier: MIT
"""Ordered, at-least-once delivery of the current site's Permission Log."""

import json
from pathlib import Path

FIELDS = ("name", "creation", "for_doctype", "status")
BATCH_SIZE = 10


class AuditDelivery:
	def __init__(self, site, transport):
		self.site = site
		self.transport = transport
		self.cursor = Path(site.get_site_path("private", "audit_delivery.json"))

	def _read(self, filters, limit):
		return self.site.get_list(
			"Permission Log",
			fields=list(FIELDS),
			filters=filters,
			order_by="creation asc, name asc",
			limit=limit,
		)

	def _pending(self):
		if not self.cursor.exists():
			return self._read({}, BATCH_SIZE)
		created, name = json.loads(self.cursor.read_text(encoding="utf-8"))
		rows = self._read({"creation": ["=", created], "name": [">", name]}, BATCH_SIZE)
		if len(rows) < BATCH_SIZE:
			rows.extend(self._read({"creation": [">", created]}, BATCH_SIZE - len(rows)))
		return rows

	def deliver(self):
		url = self.site.conf.get("audit_delivery_url")
		if not url:
			return {"delivered": 0, "failed": True}
		delivered = 0
		for row in self._pending():
			event = {field: row[field] for field in FIELDS}
			event["creation"] = str(row["creation"])
			try:
				response = self.transport.request("POST", url, json=event, timeout=5, max_bytes=65536)
			except self.transport.FetchError:
				return {"delivered": delivered, "failed": True}
			if not 200 <= response.status_code < 300:
				return {"delivered": delivered, "failed": True}
			# Replace atomically. A crash before replacement can repeat the same event name.
			pending_cursor = self.cursor.with_suffix(".tmp")
			pending_cursor.write_text(json.dumps([event["creation"], event["name"]]), encoding="utf-8")
			pending_cursor.replace(self.cursor)
			delivered += 1
		return {"delivered": delivered, "failed": False}
