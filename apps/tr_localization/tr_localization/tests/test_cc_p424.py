# SPDX-License-Identifier: MIT
"""CC-P424: cancel of a sent Nilvera invoice, called through the HTTP endpoint.

- CC-P424-A: a cancellable invoice is cancelled. Nilvera and ERPNext show the same state.
- CC-P424-B: an invoice past the cancel period is refused. Nothing changes and the reason is given.

The isolated "cc-p424" trial site and Nilvera are fakes. No request leaves the test.
"""

import copy
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
for root in (APP_ROOT, APP_ROOT.parent / "platform_core"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from platform_core.sdk.locale_providers import EInvoiceProvider, ProviderEntry  # noqa: E402


class TrialSite:
    """Sales Invoices of the "cc-p424" trial site with their GL entries."""

    def __init__(self):
        self.invoices = {
            "ACC-SINV-2026-00011": {
                "docstatus": 1,
                "custom_trl_einvoice_uuid": "uuid-open",
                "company": "Trial A",
            },
            "ACC-SINV-2026-00012": {
                "docstatus": 1,
                "custom_trl_einvoice_uuid": "uuid-expired",
                "company": "Trial A",
            },
        }
        self.gl_entries = [("ACC-SINV-2026-00011", 1180), ("ACC-SINV-2026-00012", 2360)]
        self.savepoints = {}
        self.allowed = {"accounts@trial.test": {"Trial A"}}


SITE = TrialSite()


class TrialDoc:
    def __init__(self, name):
        self.name = name

    def cancel(self):
        SITE.invoices[self.name]["docstatus"] = 2
        # ERPNext keeps the original entries and posts their reverse.
        for invoice, amount in list(SITE.gl_entries):
            if invoice == self.name:
                SITE.gl_entries.append((invoice, -amount))

    def db_set(self, values):
        SITE.invoices[self.name].update(values)


def _throw(message, exc=None):
    raise (exc or frappe.ValidationError)(message)


def _rollback(save_point):
    SITE.invoices, SITE.gl_entries = copy.deepcopy(SITE.savepoints[save_point])


frappe = types.ModuleType("frappe")
frappe.ValidationError = type("ValidationError", (Exception,), {})
frappe.PermissionError = type("PermissionError", (Exception,), {})
frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
frappe.whitelist = lambda **_kwargs: lambda function: function
frappe._ = lambda text: f"tr:{text}"
frappe.throw = _throw
frappe.session = types.SimpleNamespace(user="accounts@trial.test")
frappe.get_doc = lambda _doctype, name: TrialDoc(name)
frappe.has_permission = lambda _doctype, ptype, doc: (
    ptype == "cancel" and SITE.invoices[doc]["company"] in SITE.allowed.get(frappe.session.user, ())
)
frappe.db = types.SimpleNamespace(
    exists=lambda _doctype, name: name in SITE.invoices,
    get_value=lambda _doctype, name, fields, **_kwargs: {
        field: SITE.invoices[name].get(field) for field in fields
    },
    savepoint=lambda name: SITE.savepoints.__setitem__(name, copy.deepcopy((SITE.invoices, SITE.gl_entries))),
    rollback=_rollback,
)


def _load_api():
    """Import the endpoint against the trial `frappe`, also on a bench that has the real one."""
    with patch.dict(sys.modules, {"frappe": frappe}):
        for name in ("tr_localization.api.e_invoice", "tr_localization.e_invoice_cancel"):
            sys.modules.pop(name, None)
        endpoint = importlib.import_module("tr_localization.api.e_invoice")
        return endpoint, sys.modules["tr_localization.e_invoice_cancel"].CancelRefusedError


api, CancelRefusedError = _load_api()

EXPIRED_ANSWER = "422: The cancel period of this invoice has ended."


class TrialNilveraEArchive(EInvoiceProvider):
    """Nilvera e-Archive answers: `PUT /Invoices/{UUID}/Cancel` gives 200 or a 422 business-rule refusal."""

    OPTIONAL_ACTIONS = frozenset({"cancel"})
    documents: dict = {}

    def cancel(self, tracking_id, *, reason):
        if tracking_id == "uuid-expired":
            raise CancelRefusedError(EXPIRED_ANSWER)
        self.documents[tracking_id] = "Canceled"
        return {"tracking_id": tracking_id, "status": "Canceled"}


class CCP424CancelTest(unittest.TestCase):
    def setUp(self):
        global SITE
        SITE = TrialSite()
        TrialNilveraEArchive.documents = {"uuid-open": "Succeed", "uuid-expired": "Succeed"}
        nilvera = TrialNilveraEArchive(
            ProviderEntry("e_invoice", "trial_nilvera", frozenset({"TR"}), "x.y"), "TR"
        )
        for patcher in (
            patch.object(api, "e_invoice_provider", return_value=nilvera),
            patch.dict(sys.modules, {"frappe": frappe}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_cc_p424_a_cancellable_invoice_is_cancelled_on_both_sides(self):
        answer = api.cancel_invoice("ACC-SINV-2026-00011", "Order withdrawn by the buyer.")

        self.assertTrue(answer["cancelled"])
        self.assertEqual(TrialNilveraEArchive.documents["uuid-open"], "Canceled")
        record = SITE.invoices["ACC-SINV-2026-00011"]
        self.assertEqual((record["docstatus"], record["custom_trl_einvoice_status"]), (2, "Cancelled"))
        # The ledger keeps the original entry and gains its reverse; nothing is deleted.
        self.assertEqual(
            [gl for gl in SITE.gl_entries if gl[0] == "ACC-SINV-2026-00011"],
            [("ACC-SINV-2026-00011", 1180), ("ACC-SINV-2026-00011", -1180)],
        )

    def test_cc_p424_b_expired_invoice_is_refused_with_the_reason(self):
        before = copy.deepcopy((SITE.invoices, SITE.gl_entries))

        answer = api.cancel_invoice("ACC-SINV-2026-00012", "Order withdrawn by the buyer.")

        self.assertFalse(answer["cancelled"])
        self.assertEqual(answer["provider_reason"], EXPIRED_ANSWER)
        self.assertEqual(answer["message"], "tr:Nilvera refused to cancel the invoice.")
        self.assertIn("return invoice (Credit Note)", answer["guidance"])
        self.assertEqual((SITE.invoices, SITE.gl_entries), before)
        self.assertEqual(TrialNilveraEArchive.documents["uuid-expired"], "Succeed")

    def test_unsent_invoice_and_other_company_user_are_refused(self):
        SITE.invoices["ACC-SINV-2026-00011"]["custom_trl_einvoice_uuid"] = None
        answer = api.cancel_invoice("ACC-SINV-2026-00011", "Wrong buyer.")
        self.assertEqual((answer["cancelled"], SITE.invoices["ACC-SINV-2026-00011"]["docstatus"]), (False, 1))
        with patch.object(frappe, "session", types.SimpleNamespace(user="sales@trial-b.test")):
            with self.assertRaises(frappe.PermissionError):
                api.cancel_invoice("ACC-SINV-2026-00012", "Wrong buyer.")
        with self.assertRaises(frappe.ValidationError):
            api.cancel_invoice("ACC-SINV-2026-00012", "  ")
        self.assertEqual(SITE.invoices["ACC-SINV-2026-00012"]["docstatus"], 1)


if __name__ == "__main__":
    unittest.main()
