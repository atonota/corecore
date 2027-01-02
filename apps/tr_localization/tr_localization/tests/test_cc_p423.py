# SPDX-License-Identifier: MIT
"""CC-P423: Nilvera e-invoice status on the Sales Invoice record (part 1 of 5).

- CC-P423-A: a rejected invoice shows the rejection reason on the record.
- CC-P423-B: the same status arriving twice updates the record once.

The Nilvera answers are fakes of a separate "cc-p423" trial site. No request leaves the test.
"""

import sys
import unittest
from pathlib import Path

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

    def test_late_answer_does_not_replace_a_cancel(self):
        name = "ACC-SINV-2026-00001"
        for held, answer, stored in (
            ("Cancelled", ACCEPTED, "Cancelled"),
            ("Cancel Pending", ACCEPTED, "Cancel Pending"),
            ("Cancel Pending", {"Status": "Canceled"}, "Cancelled"),
        ):
            with self.subTest(held=held, answer=answer):
                self.store.records[name][status_module.STATUS_FIELD] = held
                changed = status_module.record_status_response(name, answer, store=self.store)
                self.assertEqual(changed, held != stored)
                self.assertEqual(self.store.records[name][status_module.STATUS_FIELD], stored)

    def test_installer_adds_the_fields_to_sales_invoices(self):
        fields = status_module.status_field_definitions()

        self.assertEqual([row["fieldname"] for row in fields], list(status_module.STATUS_FIELDS))
        for row in fields:
            self.assertEqual((row["allow_on_submit"], row["read_only"], row["no_copy"]), (0, 1, 1))
            self.assertTrue(row["description"])


if __name__ == "__main__":
    unittest.main()
