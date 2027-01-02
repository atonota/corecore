# SPDX-License-Identifier: MIT
"""CC-P422: a company sends its invoice to the Nilvera test environment.

- CC-P422-A: a test invoice is sent. The Nilvera test environment answers a tracking number.
- CC-P422-B: Nilvera does not answer. The invoice becomes "Unknown" and is not sent again by itself.
- CC-P422-C: a company asks to use another company's account. The request is refused.

The provider is chosen by the real registry from this app's `locale_providers` hook. The "cc-p422"
trial site and the HTTP answers are fakes. No request leaves the test.
"""

import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
for root in (APP_ROOT, APP_ROOT.parent / "platform_core"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from platform_core.sdk import locale_providers  # noqa: E402

from tr_localization import e_invoice_status as status_module  # noqa: E402
from tr_localization import hooks, nilvera  # noqa: E402

# Test keys of the two trial companies' Nilvera accounts. Frappe keeps Password fields encrypted.
KEYS = {"Trial A": "test-key-a", "Trial B": "test-key-b"}
MODEL = {"EInvoice": {"InvoiceInfo": {"InvoiceType": "SATIS"}, "InvoiceLines": []}}


class TrialSalesInvoiceStore:
    """Sales Invoices of the isolated "cc-p422" trial site."""

    def __init__(self):
        empty = dict.fromkeys(status_module.STATUS_FIELDS)
        self.records = {
            "ACC-SINV-2026-00021": {**empty, "company": "Trial A", "docstatus": 1},
            "ACC-SINV-2026-00022": {**empty, "company": "Trial B", "docstatus": 1},
        }

    def read(self, invoice):
        record = self.records.get(invoice)
        return dict(record) if record is not None else None

    def allowed(self, invoice):
        return self.records[invoice]["company"] == "Trial A"

    def write(self, invoice, values):
        self.records[invoice].update(values)


class FakeNilvera:
    """Answers of `https://apitest.nilvera.com/einvoice`. `silent` stands for a lost answer."""

    def __init__(self):
        self.calls = []
        self.silent = False

    def __call__(self, method, url, *, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": json.loads(body)})
        if self.silent:
            raise TimeoutError("timed out")
        uuid = json.loads(body)["EInvoice"]["InvoiceInfo"]["UUID"]
        return 200, json.dumps({"UUID": uuid, "InvoiceNumber": "TST2026000000001"}).encode()


class TrialSite:
    """The "cc-p422" site: a Turkish data region and the hooks of this app."""

    conf = {"tenant_data_region": "TR"}

    def get_hooks(self, name, default=None, app_name=None):
        return list(getattr(hooks, name, default or []))

    def get_attr(self, path):
        return getattr(nilvera, path.rsplit(".", 1)[1])


def trial_frappe():
    password = types.ModuleType("frappe.utils.password")
    password.get_decrypted_password = lambda doctype, name, field, raise_exception=True: (
        KEYS.get(name) if (doctype, field) == (nilvera.ACCOUNT_DOCTYPE, nilvera.KEY_FIELD) else None
    )
    frappe_utils = types.SimpleNamespace(password=password)
    return {"frappe": TrialSite(), "frappe.utils": frappe_utils, "frappe.utils.password": password}


class CCP422SendTest(unittest.TestCase):
    def setUp(self):
        self.store = TrialSalesInvoiceStore()
        self.http = FakeNilvera()
        patcher = patch.dict(sys.modules, trial_frappe())
        patcher.start()
        self.addCleanup(patcher.stop)
        http_patch = patch.object(nilvera, "http_request", self.http)
        http_patch.start()
        self.addCleanup(http_patch.stop)

    def send(self, invoice="ACC-SINV-2026-00021", **kwargs):
        return nilvera.send_sales_invoice(invoice, MODEL, store=self.store, **kwargs)

    def test_cc_p422_a_test_invoice_returns_a_tracking_number(self):
        answer = self.send()

        self.assertEqual(answer["status"], "Pending")
        self.assertTrue(answer["sent"])
        call = self.http.calls[0]
        self.assertEqual((call["method"], call["url"]), ("POST", "https://apitest.nilvera.com/einvoice/Send/Model"))
        self.assertEqual(call["headers"]["Authorization"], "Bearer test-key-a")
        self.assertEqual(answer["tracking_id"], call["body"]["EInvoice"]["InvoiceInfo"]["UUID"])
        record = self.store.records["ACC-SINV-2026-00021"]
        self.assertEqual(record[status_module.UUID_FIELD], answer["tracking_id"])
        self.assertEqual(record[status_module.TYPE_FIELD], "E-Invoice")
        # The key is sent only in the header. It is neither answered nor written to the record.
        self.assertNotIn("test-key-a", json.dumps([answer, record, call["body"]]))
        # A second request answers the stored document and sends nothing.
        self.assertEqual(self.send()["tracking_id"], answer["tracking_id"])
        self.assertEqual(len(self.http.calls), 1)

    def test_cc_p422_b_lost_answer_is_unknown_and_not_sent_again(self):
        self.http.silent = True

        answer = self.send()

        self.assertEqual((answer["status"], answer["sent"]), ("Unknown", False))
        self.assertEqual(self.store.records["ACC-SINV-2026-00021"][status_module.STATUS_FIELD], "Unknown")
        self.assertIn("Unknown", status_module.STATUSES)
        self.http.silent = False
        self.assertEqual(self.send()["status"], "Unknown")
        self.assertEqual(len(self.http.calls), 1)

    def test_cc_p422_c_another_company_account_is_refused(self):
        with self.assertRaises(nilvera.AccountMismatchError):
            self.send(account_company="Trial B")
        with self.assertRaises(PermissionError):
            self.send("ACC-SINV-2026-00022")
        # The provider refuses it too when a caller bypasses the service.
        provider = locale_providers.provider_for("e_invoice")
        with self.assertRaises(nilvera.AccountMismatchError):
            provider.send_invoice(
                invoice_key="x", document={"company": "Trial A", "account_company": "Trial B", "model": MODEL}
            )
        self.assertEqual(self.http.calls, [])
        self.assertIsNone(self.store.records["ACC-SINV-2026-00021"][status_module.STATUS_FIELD])

    def test_provider_is_registered_for_turkey_and_uses_only_the_test_environment(self):
        provider = locale_providers.provider_for("e_invoice")

        self.assertIsInstance(provider, nilvera.NilveraEInvoiceProvider)
        self.assertEqual(provider.region, "TR")
        self.assertFalse(provider.supports("cancel"))
        self.assertNotIn("api.nilvera.com", nilvera.BASE_URL.replace("apitest.", ""))
        doctype = APP_ROOT / "tr_localization/turkey_localization/doctype/trl_nilvera_account/trl_nilvera_account.json"
        fields = {field["fieldname"]: field for field in json.loads(doctype.read_text())["fields"]}
        self.assertEqual(fields[nilvera.KEY_FIELD]["fieldtype"], "Password")
        self.assertEqual(fields["company"]["unique"], 1)


if __name__ == "__main__":
    unittest.main()
