# SPDX-License-Identifier: MIT
"""CC-P211: a submitted Sales Invoice goes out as e-Fatura or e-Arsiv through the fake provider.

The tests start where the product starts. The submit path is the ``doc_events`` hook in
``hooks.py``. The retry path is the whitelisted ``retry_e_documents`` method. ``frappe`` is a
stub module, so no bench runs here. Every company, customer and number is made-up sample data.

- CC-P211-A: a registered customer with a tax number gets an e-Fatura and the ETTN is written.
- CC-P211-B: a customer that is not registered gets an e-Arsiv document.
- CC-P211-C: a provider error keeps the invoice queued and one retry sends it once.
- CC-P211-D: the cancel of an invoice with a sent e-document is refused and nothing changes.
- CC-P211-E: once the provider shows the e-document cancelled or rejected the invoice may be cancelled.
- CC-P211-F: a user change of the ETTN is refused by the server.
- CC-P211-G: the provider gets the document but the connection drops before the answer. The
  retry sends the same ETTN and the provider keeps one document.

``frappe.db.commit`` runs the after-commit callbacks like Frappe does, so a test submits an
invoice with ``on_submit`` followed by ``commit``.
"""

import importlib
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from press_tr_finance import hooks  # noqa: E402
from press_tr_finance.e_document.provider import FakeProvider, ProviderError  # noqa: E402

PREFIX = "custom_ptf_"


class PermissionDenied(Exception):
	pass


class Refused(Exception):
	pass


class Record(SimpleNamespace):
	"""A document with ``get``, ``db_set`` and ``check_permission`` like ``frappe.model.Document``."""

	def __init__(self, allowed=("read", "submit"), **values):
		super().__init__(**values)
		self.allowed = set(allowed)
		self.db_set_calls = []
		self.before_save = None

	def get(self, key, default=None):
		return getattr(self, key, default)

	def db_set(self, values, field_value=None):
		if not isinstance(values, dict):
			values = {values: field_value}
		self.db_set_calls.append(dict(values))
		vars(self).update(values)

	def get_doc_before_save(self):
		return self.before_save

	def fields(self):
		return {key: stored for key, stored in vars(self).items() if key.startswith(PREFIX)}

	def check_permission(self, ptype):
		if ptype not in self.allowed:
			raise PermissionDenied(ptype)


class EDocumentTests(unittest.TestCase):
	def setUp(self):
		self.customer = Record(name="Sample Buyer Ltd", tax_id="1234567890")
		setattr(self.customer, PREFIX + "e_invoice_registered", 1)
		self.company = Record(name="Example Operations Ltd")
		self.invoice = Record(
			doctype="Sales Invoice",
			name="ACC-SINV-SAMPLE-1",
			docstatus=1,
			company=self.company.name,
			customer=self.customer.name,
		)
		self.conf = {"press_tr_finance_provider": "fake", "developer_mode": 1}
		self.others = []
		self.files = []
		self.user = "accountant@example.test"
		self.provider = FakeProvider(lambda html: b"%PDF-test " + html.encode())
		self.enterContext(patch.dict(sys.modules, self.stub_modules()))
		for name in [m for m in sys.modules if m.startswith("press_tr_finance.") and "provider" not in m]:
			sys.modules.pop(name)
		self.provider_class = Mock(return_value=self.provider)

	def stub_modules(self):
		test = self
		frappe = ModuleType("frappe")
		frappe.__path__ = []
		frappe.PermissionError = PermissionDenied
		frappe.ValidationError = Refused
		frappe.conf = self.conf

		class Session:
			@property
			def user(self):
				return test.user

		frappe.session = Session()
		frappe._ = lambda text: text
		frappe.whitelist = lambda **kwargs: lambda function: function

		def throw(message, exc=Exception):
			raise exc(message)

		def get_doc(doctype, name, for_update=False):
			test.locks.append((doctype, name, for_update))
			if doctype == "Sales Invoice":
				return test.sales_invoice(name)
			return {"Customer": test.customer, "Company": test.company}[doctype]

		def get_list(doctype, filters, pluck, order_by, limit):
			test.list_limits.append(limit)

			def matches(row, key, expected):
				if isinstance(expected, list) and expected[0] == "in":
					return row.get(key) in expected[1]
				return row.get(key) == expected

			return [
				getattr(row, pluck)
				for row in [test.invoice, *test.others]
				if all(matches(row, key, expected) for key, expected in filters.items())
			]

		class AfterCommit:
			def add(self, callback):
				test.after_commit.append(callback)

		def commit():
			test.committed.append(test.invoice.fields())
			while test.after_commit:
				test.after_commit.pop(0)()

		def get_value(doctype, name, fieldname, as_dict=False, for_update=False):
			test.locks.append((doctype, name, for_update))
			row = {"Sales Invoice": test.sales_invoice(name)}[doctype]
			if isinstance(fieldname, str):
				return row.get(fieldname)
			return {field: row.get(field) for field in fieldname}

		frappe.db = SimpleNamespace(
			after_commit=AfterCommit(), commit=commit, get_value=get_value, rollback=lambda: None
		)
		frappe.log_error = lambda *args, **kwargs: test.errors.append((args, kwargs))
		frappe.throw = throw
		frappe.get_doc = get_doc
		frappe.get_list = get_list
		frappe.has_permission = lambda doctype, ptype, name=None: ptype in test.invoice.allowed
		self.locks = []
		self.list_limits = []
		self.after_commit = []
		self.committed = []
		self.errors = []

		file_manager = ModuleType("frappe.utils.file_manager")

		def save_file(fname, content, dt, dn, is_private=0):
			test.files.append((fname, content, dt, dn, is_private))
			return SimpleNamespace(file_url=f"/private/files/{fname}")

		file_manager.save_file = save_file
		pdf = ModuleType("frappe.utils.pdf")
		pdf.get_pdf = lambda html: b"%PDF"
		utils_package = ModuleType("frappe.utils")
		utils_package.__path__ = []
		return {
			"frappe": frappe,
			"frappe.utils": utils_package,
			"frappe.utils.file_manager": file_manager,
			"frappe.utils.pdf": pdf,
		}

	def sales_invoice(self, name):
		return next(row for row in [self.invoice, *self.others] if row.name == name)

	def hook(self, event):
		path = hooks.doc_events["Sales Invoice"][event]
		module, function = path.rsplit(".", 1)
		loaded = importlib.import_module(module)
		self.enterContext(patch.object(loaded, "FakeProvider", self.provider_class))
		return getattr(loaded, function)

	def submit(self):
		"""Submit the invoice: the hook runs in the transaction, then the transaction commits."""
		self.hook("on_submit")(self.invoice, "on_submit")
		sys.modules["frappe"].db.commit()

	def retry_endpoint(self):
		self.hook("on_submit")
		return importlib.import_module("press_tr_finance.api.e_document").retry_e_documents

	def field(self, name):
		return self.invoice.get(PREFIX + name)

	def test_cc_p211_a_registered_customer_receives_e_invoice(self):
		self.submit()
		ettn = self.field("ettn")
		self.assertRegex(ettn, r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}$")
		self.assertEqual(self.provider.sent[ettn].kind, "E-Invoice")
		self.assertEqual(self.provider.sent[ettn].tax_id, "1234567890")
		self.assertEqual(self.field("e_document_type"), "E-Invoice")
		self.assertEqual(self.field("e_document_status"), "Sent")
		self.assertEqual(self.field("e_document_xml"), f"/private/files/{ettn}.xml")
		self.assertEqual(self.field("e_document_pdf"), f"/private/files/{ettn}.pdf")
		xml, pdf = self.files
		self.assertIn(f"<ettn>{ettn}</ettn>".encode(), xml[1])
		self.assertTrue(pdf[1].startswith(b"%PDF"))
		for saved in self.files:
			self.assertEqual(saved[2:], ("Sales Invoice", "ACC-SINV-SAMPLE-1", 1))

	def test_cc_p211_b_unregistered_customer_receives_e_archive(self):
		setattr(self.customer, PREFIX + "e_invoice_registered", 0)
		self.submit()
		self.assertEqual(self.provider.sent[self.field("ettn")].kind, "E-Archive")
		self.assertEqual(self.field("e_document_type"), "E-Archive")

	def test_registered_customer_without_tax_number_receives_e_archive(self):
		self.customer.tax_id = ""
		self.submit()
		self.assertEqual(self.provider.sent[self.field("ettn")].kind, "E-Archive")

	def test_personal_number_is_not_a_company_tax_number(self):
		self.customer.tax_id = "12345678901"
		self.submit()
		self.assertEqual(self.provider.sent[self.field("ettn")].kind, "E-Archive")

	def test_cc_p211_c_failed_send_stays_queued_and_retry_sends_once(self):
		self.provider.fail = True
		self.submit()
		ettn = self.field("ettn")
		self.assertEqual(self.field("e_document_status"), "Pending")
		self.assertEqual(self.field("e_document_type"), "E-Invoice")
		self.assertEqual(self.provider.sent, {})
		self.assertEqual(self.files, [])

		self.provider.fail = False
		retry = self.retry_endpoint()
		with patch.object(self.provider, "send", wraps=self.provider.send) as send:
			self.assertEqual(retry(), {"ACC-SINV-SAMPLE-1": "Sent"})
			self.assertEqual(retry(invoice="ACC-SINV-SAMPLE-1"), {"ACC-SINV-SAMPLE-1": "Skipped"})
			self.assertEqual(retry(), {})
			send.assert_called_once()
		self.assertEqual(list(self.provider.sent), [ettn])
		self.assertEqual(self.field("ettn"), ettn)
		self.assertEqual(self.field("e_document_status"), "Sent")
		self.assertIn(("Sales Invoice", "ACC-SINV-SAMPLE-1", True), self.locks)
		self.assertEqual(set(self.list_limits), {100})

	def test_retry_while_provider_still_fails_keeps_queue(self):
		self.provider.fail = True
		self.submit()
		ettn = self.field("ettn")
		self.assertEqual(self.retry_endpoint()(), {"ACC-SINV-SAMPLE-1": "Pending"})
		self.assertEqual(self.field("ettn"), ettn)

	def test_guest_cannot_retry(self):
		retry = self.retry_endpoint()
		self.user = "Guest"
		with self.assertRaises(PermissionDenied):
			retry(invoice="ACC-SINV-SAMPLE-1")
		self.assertEqual(self.locks, [])

	def test_retry_needs_submit_and_company_permission(self):
		self.provider.fail = True
		self.submit()
		self.provider.fail = False
		retry = self.retry_endpoint()
		self.company.allowed = set()
		with self.assertRaises(PermissionDenied):
			retry(invoice="ACC-SINV-SAMPLE-1")
		self.company.allowed = {"read"}
		self.invoice.allowed = {"read"}
		for call in (retry, lambda: retry(invoice="ACC-SINV-SAMPLE-1")):
			with self.assertRaises(PermissionDenied):
				call()
		self.assertEqual(self.provider.sent, {})

	def test_cancelled_invoice_is_not_retried(self):
		self.provider.fail = True
		self.submit()
		self.provider.fail = False
		self.invoice.docstatus = 2
		self.assertEqual(self.retry_endpoint()(invoice="ACC-SINV-SAMPLE-1"), {"ACC-SINV-SAMPLE-1": "Skipped"})
		self.assertEqual(self.provider.sent, {})

	def test_site_without_provider_sends_nothing(self):
		self.conf.clear()
		self.submit()
		self.assertEqual(self.invoice.db_set_calls, [])
		self.provider_class.assert_not_called()

	def cancel(self):
		"""Cancel like Frappe: ``before_cancel`` may refuse, ``on_cancel`` runs after the change."""
		self.hook("before_cancel")(self.invoice, "before_cancel")
		self.invoice.docstatus = 2
		self.hook("on_cancel")(self.invoice, "on_cancel")

	def user_save(self, event, **changes):
		"""Save the invoice as a user through the form or the REST API with ``changes``."""
		self.invoice.before_save = Record(**self.invoice.fields())
		vars(self.invoice).update({PREFIX + key: changed for key, changed in changes.items()})
		self.hook(event)(self.invoice, event)

	def test_cc_p211_d_cancel_of_sent_e_invoice_is_refused(self):
		self.submit()
		ettn = self.field("ettn")
		fields = self.invoice.fields()
		with self.assertRaisesRegex(Refused, "was sent. Cancel or reject it at the provider first"):
			self.cancel()
		self.assertEqual(self.invoice.docstatus, 1)
		self.assertEqual(self.invoice.fields(), fields)
		self.assertEqual(self.provider.status(ettn), "Sent")
		self.assertEqual(list(self.provider.sent), [ettn])
		self.assertIn(("Sales Invoice", "ACC-SINV-SAMPLE-1", True), self.locks)

	def test_cancel_is_refused_while_the_send_has_no_result(self):
		self.submit()
		self.invoice.db_set(PREFIX + "e_document_status", "Sending")
		with self.assertRaisesRegex(Refused, "being sent or its result is not known yet"):
			self.cancel()
		self.assertEqual(self.invoice.docstatus, 1)

	def test_cc_p211_e_cancel_is_allowed_after_provider_cancels_or_rejects(self):
		for resolve, status in ((self.provider.cancel, "Cancelled"), (self.provider.reject, "Rejected")):
			with self.subTest(status=status):
				self.invoice = Record(
					doctype="Sales Invoice",
					name=f"ACC-SINV-SAMPLE-{status}",
					docstatus=1,
					company=self.company.name,
					customer=self.customer.name,
				)
				self.submit()
				resolve(self.field("ettn"))
				self.cancel()
				self.assertEqual(self.invoice.docstatus, 2)
				self.assertEqual(self.field("e_document_status"), status)

	def test_unsent_invoice_cancel_drops_it_from_the_queue(self):
		self.provider.fail = True
		self.submit()
		self.cancel()
		self.assertEqual(self.invoice.docstatus, 2)
		self.assertEqual(self.field("e_document_status"), "Dropped")
		self.provider.fail = False
		self.assertEqual(self.retry_endpoint()(), {})
		self.assertEqual(self.provider.received, [])

	def test_cc_p211_f_user_change_of_ettn_is_refused(self):
		self.submit()
		for event in ("before_update_after_submit", "validate"):
			with self.subTest(event=event):
				with self.assertRaisesRegex(Refused, "set by the system"):
					self.user_save(event, ettn="00000000-0000-4000-8000-000000000000")
				self.invoice.custom_ptf_ettn = self.invoice.before_save.custom_ptf_ettn

	def test_user_can_not_set_e_document_fields_on_a_new_invoice_or_change_the_status(self):
		with self.assertRaisesRegex(Refused, "set by the system"):
			self.invoice.before_save = None
			self.invoice.custom_ptf_ettn = "00000000-0000-4000-8000-000000000000"
			self.hook("validate")(self.invoice, "validate")
		del self.invoice.custom_ptf_ettn
		self.hook("validate")(self.invoice, "validate")
		self.submit()
		with self.assertRaisesRegex(Refused, "set by the system"):
			self.user_save("before_update_after_submit", e_document_status="Cancelled")

	def test_save_without_e_document_change_is_allowed(self):
		self.submit()
		self.user_save("before_update_after_submit")
		self.invoice.remarks = "Paid by bank transfer"
		self.user_save("validate")

	def test_e_document_fields_are_read_only_and_not_editable_after_submit(self):
		custom_field = ModuleType("frappe.custom.doctype.custom_field.custom_field")
		custom_field.create_custom_fields = Mock()
		packages = {}
		for name in ("frappe.custom", "frappe.custom.doctype", "frappe.custom.doctype.custom_field"):
			packages[name] = ModuleType(name)
			packages[name].__path__ = []
		self.enterContext(patch.dict(sys.modules, {**packages, custom_field.__name__: custom_field}))
		install = importlib.import_module("press_tr_finance.install")
		fields = {field["fieldname"]: field for field in install.CUSTOM_FIELDS["Sales Invoice"]}
		for name in ("ettn", "e_document_type", "e_document_status", "e_document_xml", "e_document_pdf"):
			self.assertEqual(fields[PREFIX + name]["read_only"], 1)
			self.assertEqual(fields[PREFIX + name]["no_copy"], 1)
			self.assertEqual(fields[PREFIX + name]["allow_on_submit"], 0)

	def test_cc_p211_g_dropped_connection_retry_keeps_ettn_and_one_document(self):
		send = self.provider.send
		seen_committed = []

		def receive_then_drop(document):
			seen_committed.append(self.committed[-1])
			send(document)
			raise ConnectionResetError("connection lost before the answer")

		with patch.object(self.provider, "send", side_effect=receive_then_drop):
			self.submit()
		ettn = self.field("ettn")
		# The ETTN was committed before the provider got the document.
		self.assertEqual(seen_committed[0][PREFIX + "ettn"], ettn)
		self.assertEqual(seen_committed[0][PREFIX + "e_document_status"], "Sending")
		self.assertEqual(self.field("e_document_status"), "Sending")
		self.assertEqual(len(self.errors), 1)

		self.assertEqual(self.retry_endpoint()(), {"ACC-SINV-SAMPLE-1": "Sent"})
		self.assertEqual(self.provider.received, [ettn, ettn])
		self.assertEqual(list(self.provider.sent), [ettn])
		self.assertEqual(self.field("ettn"), ettn)
		self.assertEqual(self.field("e_document_xml"), f"/private/files/{ettn}.xml")

	def test_ettn_is_committed_before_the_first_send(self):
		committed_at_send = []
		send = self.provider.send

		def record(document):
			committed_at_send.append(self.committed[-1])
			return send(document)

		with patch.object(self.provider, "send", side_effect=record):
			self.submit()
		self.assertEqual(committed_at_send[0][PREFIX + "ettn"], self.field("ettn"))
		self.assertEqual(self.field("e_document_status"), "Sent")

	def drop_connection_on_send(self):
		send = self.provider.send

		def receive_then_drop(document):
			send(document)
			raise ConnectionResetError("connection lost before the answer")

		with patch.object(self.provider, "send", side_effect=receive_then_drop):
			self.submit()

	def test_refused_retry_after_a_send_without_result_keeps_sending_and_blocks_cancel(self):
		self.drop_connection_on_send()
		self.provider.fail = True
		self.assertEqual(self.retry_endpoint()(), {"ACC-SINV-SAMPLE-1": "Sending"})
		self.assertEqual(self.field("e_document_status"), "Sending")
		with self.assertRaisesRegex(Refused, "being sent or its result is not known yet"):
			self.cancel()
		self.assertEqual(self.invoice.docstatus, 1)

	def test_status_or_pdf_error_after_a_successful_send_keeps_sending(self):
		for method in ("status", "pdf"):
			with self.subTest(method=method):
				self.invoice = Record(
					doctype="Sales Invoice",
					name=f"ACC-SINV-SAMPLE-{method}",
					docstatus=1,
					company=self.company.name,
					customer=self.customer.name,
				)
				failure = ProviderError("provider is busy")
				with patch.object(self.provider, method, side_effect=failure):
					self.submit()
				self.assertIn(self.field("ettn"), self.provider.sent)
				self.assertEqual(self.field("e_document_status"), "Sending")
				with self.assertRaisesRegex(Refused, "being sent or its result is not known yet"):
					self.cancel()
				self.assertEqual(self.invoice.docstatus, 1)

	def test_refused_send_does_not_overwrite_a_parallel_send_result(self):
		self.provider.fail = True
		self.submit()
		self.provider.fail = False
		retry = self.retry_endpoint()
		send = self.provider.send

		def parallel_send_then_refuse(document):
			# A second retry runs while this one waits for the provider and succeeds.
			with patch.object(self.provider, "send", side_effect=send):
				self.assertEqual(retry(invoice="ACC-SINV-SAMPLE-1"), {"ACC-SINV-SAMPLE-1": "Sent"})
			raise ProviderError("duplicate request")

		with patch.object(self.provider, "send", side_effect=parallel_send_then_refuse):
			retry(invoice="ACC-SINV-SAMPLE-1")
		self.assertEqual(self.field("e_document_status"), "Sent")
		self.assertEqual(list(self.provider.sent), [self.field("ettn")])
		with self.assertRaisesRegex(Refused, "was sent"):
			self.cancel()

	def test_fake_provider_runs_only_on_a_developer_or_trial_site(self):
		del self.conf["developer_mode"]
		self.submit()
		self.provider_class.assert_not_called()
		self.assertEqual(self.invoice.db_set_calls, [])
		self.conf["press_tr_finance_trial_site"] = 1
		self.submit()
		self.assertEqual(self.field("e_document_status"), "Sent")

	def test_return_invoice_is_refused_with_a_clear_error(self):
		self.invoice.is_return = 1
		with self.assertRaisesRegex(Refused, "return invoice"):
			self.submit()
		self.assertEqual(self.invoice.db_set_calls, [])
		self.assertEqual(self.provider.received, [])

	def test_queue_reports_a_failing_invoice_and_retries_the_rest(self):
		self.provider.fail = True
		self.submit()
		blocked = self.invoice
		self.invoice = Record(
			doctype="Sales Invoice",
			name="ACC-SINV-SAMPLE-2",
			docstatus=1,
			company="Other Company Ltd",
			customer=self.customer.name,
		)
		self.submit()
		self.others = [blocked]
		self.provider.fail = False
		retry = self.retry_endpoint()
		get_doc = sys.modules["frappe"].get_doc

		def company_denied(doctype, name, for_update=False):
			if doctype == "Company" and self.locks[-1][1] == blocked.name:
				raise PermissionDenied("read")
			return get_doc(doctype, name, for_update)

		with patch.object(sys.modules["frappe"], "get_doc", side_effect=company_denied):
			retried = retry()
		self.assertEqual(retried, {"ACC-SINV-SAMPLE-2": "Sent", blocked.name: "Failed"})
		self.assertEqual(blocked.get(PREFIX + "e_document_status"), "Pending")
		self.assertEqual(len(self.errors), 1)


if __name__ == "__main__":
	unittest.main()
