# SPDX-License-Identifier: MIT
"""CC-P423: Nilvera e-invoice status on the Sales Invoice record (parts 1 and 2 of 5).

- CC-P423-A: a rejected invoice shows the rejection reason on the record.
- CC-P423-B: the same status arriving twice updates the record once.
- Part 2: an authorized user reads the status through the endpoint; nobody else can; no job is scheduled.

The Nilvera answers are fakes of a separate "cc-p423" trial site. No request leaves the test.
"""

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from tr_localization import e_invoice_status as status_module  # noqa: E402

# Fake Nilvera answers for an accepted, a rejected and a pending invoice.
ACCEPTED = {"Status": "Approved"}
REJECTED = {"Status": "Rejected", "Reason": "Buyer tax number does not match."}
PENDING = {"Status": "Waiting"}


class TrialSalesInvoiceStore:
    """Sales Invoice records of the isolated "cc-p423" trial site."""

    def __init__(self, *names: str):
        self.records = {name: {field: None for field in status_module.STATUS_FIELDS} for name in names}
        self.writes: list[tuple[str, dict]] = []

    def read(self, invoice: str) -> dict | None:
        record = self.records.get(invoice)
        return dict(record) if record is not None else None

    def write(self, invoice: str, values: dict) -> None:
        self.writes.append((invoice, dict(values)))
        self.records[invoice].update(values)


class TrialNilvera:
    """Fake Nilvera status API of the trial site. It answers per invoice and records the calls."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.calls: list[str] = []

    def fetch_status(self, invoice: str) -> dict:
        self.calls.append(invoice)
        return dict(self.answers[invoice])


def fake_frappe(user: str, *, roles=("Accounts User",), readable=()):
    """Smallest Frappe surface the endpoint uses, with the session of one trial user."""
    module = types.ModuleType("frappe")
    PermissionError = type("PermissionError", (Exception,), {})

    def throw(message, exc=Exception):
        raise exc(message)

    def only_for(allowed):
        if not set(allowed) & set(roles):
            raise PermissionError("Not permitted")

    module.PermissionError = PermissionError
    module.ValidationError = type("ValidationError", (Exception,), {})
    module.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
    module._ = lambda text: text
    module.whitelist = lambda **_options: lambda function: function
    module.throw = throw
    module.only_for = only_for
    module.session = types.SimpleNamespace(user=user)
    module.has_permission = lambda doctype, ptype="read", doc=None: doctype == "Sales Invoice" and doc in readable
    return module


class CCP423StatusTest(unittest.TestCase):
    def setUp(self):
        self.store = TrialSalesInvoiceStore("ACC-SINV-2026-00001", "ACC-SINV-2026-00002")

    def test_cc_p423_a_rejection_reason_is_written_to_the_record(self):
        changed = status_module.record_status_response("ACC-SINV-2026-00001", REJECTED, store=self.store)

        self.assertTrue(changed)
        record = self.store.records["ACC-SINV-2026-00001"]
        self.assertEqual(record[status_module.STATUS_FIELD], "Rejected")
        self.assertEqual(record[status_module.REASON_FIELD], "Buyer tax number does not match.")
        self.assertTrue(record[status_module.EVENT_KEY_FIELD])
        # A later acceptance clears the old reason, so the record never shows a stale rejection.
        status_module.record_status_response("ACC-SINV-2026-00001", ACCEPTED, store=self.store)
        self.assertEqual(record[status_module.STATUS_FIELD], "Accepted")
        self.assertEqual(record[status_module.REASON_FIELD], "")
        # A rejection without a reason is refused and leaves the record unchanged.
        with self.assertRaises(ValueError):
            status_module.record_status_response("ACC-SINV-2026-00002", {"Status": "Rejected"}, store=self.store)
        self.assertIsNone(self.store.records["ACC-SINV-2026-00002"][status_module.STATUS_FIELD])

    def test_cc_p423_b_same_status_twice_updates_the_record_once(self):
        first = status_module.record_status_response("ACC-SINV-2026-00002", PENDING, store=self.store)
        second = status_module.record_status_response("ACC-SINV-2026-00002", dict(PENDING), store=self.store)

        self.assertEqual((first, second), (True, False))
        self.assertEqual(len(self.store.writes), 1)
        self.assertEqual(self.store.records["ACC-SINV-2026-00002"][status_module.STATUS_FIELD], "Pending")
        # A new status is a new event and updates the record again.
        self.assertTrue(status_module.record_status_response("ACC-SINV-2026-00002", ACCEPTED, store=self.store))
        self.assertEqual(len(self.store.writes), 2)
        with self.assertRaises(LookupError):
            status_module.record_status_response("ACC-SINV-2026-09999", PENDING, store=self.store)

    def test_installer_adds_the_status_fields_to_submitted_sales_invoices(self):
        fields = status_module.status_field_definitions()

        expected = [*status_module.STATUS_FIELDS, status_module.UUID_FIELD]
        self.assertEqual([row["fieldname"] for row in fields], expected)
        for row in fields:
            self.assertEqual((row["allow_on_submit"], row["read_only"], row["no_copy"]), (1, 1, 1))
            self.assertTrue(row["description"])


class CCP423StatusReadTest(unittest.TestCase):
    """Part 2: the user asks; the endpoint reads Nilvera and writes through the same status service."""

    INVOICES = ("ACC-SINV-2026-00011", "ACC-SINV-2026-00012", "ACC-SINV-2026-00013")

    def setUp(self):
        self.store = TrialSalesInvoiceStore(*self.INVOICES)
        self.nilvera = TrialNilvera(dict(zip(self.INVOICES, (ACCEPTED, REJECTED, PENDING), strict=True)))

    def call(self, invoice: str, frappe_module):
        with patch.dict(sys.modules, {"frappe": frappe_module}):
            sys.modules.pop("tr_localization.api.e_invoice", None)
            api = importlib.import_module("tr_localization.api.e_invoice")
            try:
                with (
                    patch.object(api, "FrappeSalesInvoiceStatusStore", lambda: self.store),
                    patch.object(api, "NilveraStatusClient", lambda: self.nilvera),
                ):
                    return api.refresh_status(invoice)
            finally:
                sys.modules.pop("tr_localization.api.e_invoice", None)

    def test_cc_p423_authorized_user_reads_accepted_rejected_and_pending_answers(self):
        frappe_module = fake_frappe("accountant@cc-p423.example.test", readable=self.INVOICES)

        answers = [self.call(invoice, frappe_module) for invoice in self.INVOICES]

        self.assertEqual([answer["status"] for answer in answers], ["Accepted", "Rejected", "Pending"])
        self.assertEqual(answers[1]["rejection_reason"], "Buyer tax number does not match.")
        stored = [self.store.records[invoice][status_module.STATUS_FIELD] for invoice in self.INVOICES]
        self.assertEqual(stored, ["Accepted", "Rejected", "Pending"])
        reason = self.store.records["ACC-SINV-2026-00012"][status_module.REASON_FIELD]
        self.assertEqual(reason, "Buyer tax number does not match.")
        # Asking again while Nilvera still answers "pending" does not write the record again.
        again = self.call("ACC-SINV-2026-00013", frappe_module)
        self.assertEqual((again["status"], again["changed"]), ("Pending", False))
        self.assertEqual(len(self.store.writes), 3)

    def test_cc_p423_c_unauthorized_user_is_refused_before_nilvera_is_asked(self):
        invoice = "ACC-SINV-2026-00012"
        refused = (
            fake_frappe("Guest", roles=("Guest",)),
            fake_frappe("seller@cc-p423.example.test", roles=("Sales User",), readable=(invoice,)),
            # Accounts User of another company: Frappe's record permission hides this invoice.
            fake_frappe("other-company@cc-p423.example.test", readable=()),
        )
        for frappe_module in refused:
            with self.subTest(user=frappe_module.session.user), self.assertRaises(frappe_module.PermissionError):
                self.call(invoice, frappe_module)

        self.assertEqual(self.nilvera.calls, [])
        self.assertEqual(self.store.writes, [])
        self.assertIsNone(self.store.records[invoice][status_module.STATUS_FIELD])

    def test_cc_p423_status_read_adds_no_scheduler_events(self):
        hooks = ast.parse((APP_ROOT / "tr_localization" / "hooks.py").read_text(encoding="utf-8"))
        names = {target.id for node in ast.walk(hooks) if isinstance(node, ast.Assign) for target in node.targets
                 if isinstance(target, ast.Name)}

        self.assertNotIn("scheduler_events", names)
        self.assertIn("refresh_status", (APP_ROOT / "tr_localization" / "api" / "e_invoice.py").read_text())


if __name__ == "__main__":
    unittest.main()
