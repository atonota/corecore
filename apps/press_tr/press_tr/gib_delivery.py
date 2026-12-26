# SPDX-License-Identifier: AGPL-3.0
"""Opt-in background job. Site bindings own GİB envelope/report and HSM hardware details."""

from urllib.parse import urlsplit

import frappe
import requests

from press_tr.gib import DirectProvider, issue


def enqueue_invoice(doc, method=None):
	if not frappe.conf.get("press_tr_gib") or doc.status not in ("Paid", "Unpaid"):
		return
	if doc.currency != "TRY" or doc.type != "Subscription" or doc.get("gib_state"):
		return
	doc.check_permission("write")
	frappe.enqueue("press_tr.gib_delivery.deliver", name=doc.name, enqueue_after_commit=True)


class DirectClient:
	def __init__(self, binding, endpoints):
		self.binding = binding
		self.endpoints = endpoints

	def receiver(self, team):
		frappe.get_doc("Team", team).check_permission("read")
		return self.binding.receiver(team)

	def next_number(self, ettn, kind):
		return self.binding.next_number(ettn, kind)

	def reserve(self):
		# Only the background job commits. Keep the claim even if the response is lost.
		frappe.db.commit()

	def submit(self, kind, signed, ettn):
		url = self.endpoints[kind]
		parsed = urlsplit(url)
		if parsed.scheme != "https" or not parsed.hostname or parsed.username:
			raise ValueError("Invalid GİB address")
		# The e-Archive binding sends a report, the e-Invoice binding sends an envelope.
		headers, body = self.binding.envelope(kind, signed, ettn)
		try:
			response = requests.post(url, data=body, headers=headers, timeout=(5, 60), allow_redirects=False)
		except requests.Timeout as error:
			raise TimeoutError from error
		response.raise_for_status()
		return self.binding.receipt(kind, ettn, response.content)

	def status(self, ettn):
		return self.binding.status(ettn)

	def pdf(self, ettn):
		return self.binding.pdf(ettn)


def deliver(name):
	settings = frappe.conf["press_tr_gib"]
	invoice = frappe.get_doc("Invoice", name, for_update=True)
	invoice.check_permission("write")
	if frappe.local.site != settings["site"] or invoice.type != "Subscription":
		raise frappe.PermissionError
	issuer = settings["issuer"]
	if invoice.get("company") and invoice.company != issuer["name"]:
		raise frappe.PermissionError
	if not invoice.get("company"):
		# Press has a single seller per site.
		invoice.company = issuer["name"]
	mode = settings["mode"]
	if mode not in ("test", "live"):
		raise ValueError("Invalid GİB mode")
	endpoints = settings[mode]
	binding = frappe.get_attr(settings["binding"])(endpoints, issuer)
	signer = frappe.get_attr(settings["signer"])()
	return issue(
		DirectProvider(
			invoice,
			issuer,
			DirectClient(binding, endpoints),
			signer,
			settings["key"],
			settings["schema"],
			frappe.log_error,
		)
	)
