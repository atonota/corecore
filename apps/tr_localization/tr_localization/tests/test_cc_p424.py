# SPDX-License-Identifier: MIT
"""CC-P424: cancel of a sent Nilvera invoice, called through the HTTP endpoint.

- CC-P424-A: a cancellable invoice is cancelled. Nilvera and ERPNext show the same state.
- CC-P424-B: an invoice past the cancel period is refused. Nothing changes and the reason is given.
- The other tests cover lost answers, repeated requests, queued webhooks and the protected fields.

The isolated "cc-p424" trial site and Nilvera are fakes. No request leaves the test.
"""

import copy
import html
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

from platform_core.sdk.locale_providers import (  # noqa: E402
    EInvoiceProvider,
    ProviderEntry,
    ProviderNotFoundError,
)

from tr_localization import e_invoice_status as status_module  # noqa: E402
from tr_localization import hooks  # noqa: E402


class TrialSite:
    """Sales Invoices of the "cc-p424" trial site with their GL entries."""

    def __init__(self):
        self.invoices = {
            "ACC-SINV-2026-00011": {
                "docstatus": 1,
                "custom_trl_einvoice_uuid": "uuid-open",
                "custom_trl_einvoice_type": "E-Archive",
                "custom_trl_einvoice_status": "Accepted",
                "company": "Trial A",
            },
            "ACC-SINV-2026-00012": {
                "docstatus": 1,
                "custom_trl_einvoice_uuid": "uuid-expired",
                "custom_trl_einvoice_type": "E-Archive",
                "custom_trl_einvoice_status": "Accepted",
                "company": "Trial A",
            },
        }
        self.gl_entries = [("ACC-SINV-2026-00011", 1180), ("ACC-SINV-2026-00012", 2360)]
        self.comments = []
        self.savepoints = {}
        self.committed = None
        self.after_commit = []
        self.webhooks_sent = []
        self.errors = []
        self.erp_refuses = False
        self.allowed = {"accounts@trial.test": {"Trial A"}}
        self.commit()

    def state(self):
        return copy.deepcopy((self.invoices, self.gl_entries, self.comments))

    def commit(self):
        self.committed = self.state()
        callbacks, self.after_commit = self.after_commit, []
        for callback in callbacks:
            callback()

    def rollback(self, save_point=None):
        """Like Frappe: only a full rollback drops the queued callbacks. None drops the webhook list."""
        state = self.savepoints[save_point] if save_point else self.committed
        self.invoices, self.gl_entries, self.comments = copy.deepcopy(state)
        if not save_point:
            self.after_commit = []


SITE = TrialSite()


class TrialDoc:
    def __init__(self, name):
        self.name = name

    def cancel(self):
        if SITE.erp_refuses:
            raise frappe.ValidationError("The accounting period is closed.")
        SITE.invoices[self.name]["docstatus"] = 2
        # ERPNext keeps the original entries and posts their reverse.
        for invoice, amount in list(SITE.gl_entries):
            if invoice == self.name:
                SITE.gl_entries.append((invoice, -amount))
        _queue_webhook(self.name, "on_cancel")

    def db_set(self, values):
        SITE.invoices[self.name].update(values)

    def add_comment(self, comment_type, text):
        SITE.comments.append((self.name, comment_type, text))


def _queue_webhook(name, event):
    """Same steps as frappe/integrations/doctype/webhook/__init__.py."""
    if not getattr(frappe.local, "_webhook_queue", None):
        frappe.local._webhook_queue = []
        SITE.after_commit.append(_flush_webhooks)
    frappe.local._webhook_queue.append((name, event))


def _flush_webhooks():
    SITE.webhooks_sent.extend(frappe.local._webhook_queue)
    del frappe.local._webhook_queue


def _throw(message, exc=None):
    raise (exc or frappe.ValidationError)(message)


frappe = types.ModuleType("frappe")
frappe.ValidationError = type("ValidationError", (Exception,), {})
frappe.PermissionError = type("PermissionError", (Exception,), {})
frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
frappe.whitelist = lambda **_kwargs: lambda function: function
frappe._ = lambda text: f"tr:{text}"
frappe.throw = _throw
frappe.local = types.SimpleNamespace()
frappe.get_traceback = lambda: str(sys.exc_info()[1])
frappe.log_error = lambda **values: SITE.errors.append(values["message"])
frappe.utils = types.ModuleType("frappe.utils")
frappe.utils.escape_html = html.escape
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
    savepoint=lambda name: SITE.savepoints.__setitem__(name, SITE.state()),
    rollback=lambda save_point=None: SITE.rollback(save_point),
    commit=lambda: SITE.commit(),
)


FRAPPE_MODULES = {"frappe": frappe, "frappe.utils": frappe.utils}


def _load_api():
    """Import the endpoint against the trial `frappe`, also on a bench that has the real one."""
    with patch.dict(sys.modules, FRAPPE_MODULES):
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
    cancel_calls: list = []
    # Faults of one test: "lost" answers, an "unreachable" service, a "waiting" answer or "no_status".
    fault = ""

    def invoice_status(self, tracking_id):
        if self.fault in ("unreachable", "no_status"):
            raise TimeoutError("status timeout")
        return {"tracking_id": tracking_id, "status": self.documents[tracking_id]}

    def cancel(self, tracking_id, *, reason):
        self.cancel_calls.append(tracking_id)
        if self.fault == "unreachable":
            raise TimeoutError("cancel timeout")
        if self.fault == "waiting":
            return {"tracking_id": tracking_id, "status": "Waiting"}
        if self.documents[tracking_id] == "Canceled":
            raise CancelRefusedError("422: The invoice is already cancelled.")
        if tracking_id == "uuid-expired":
            raise CancelRefusedError(EXPIRED_ANSWER)
        self.documents[tracking_id] = "Canceled"
        if self.fault == "lost":
            raise TimeoutError("cancel timeout")
        return {"tracking_id": tracking_id, "status": "Canceled"}


class CCP424CancelTest(unittest.TestCase):
    def setUp(self):
        global SITE
        SITE = TrialSite()
        TrialNilveraEArchive.documents = {"uuid-open": "Succeed", "uuid-expired": "Succeed"}
        TrialNilveraEArchive.cancel_calls = []
        TrialNilveraEArchive.fault = ""
        frappe.local = types.SimpleNamespace()
        nilvera = TrialNilveraEArchive(
            ProviderEntry("e_invoice", "trial_nilvera", frozenset({"TR"}), "x.y"), "TR"
        )
        for patcher in (
            patch.object(api, "e_invoice_provider", return_value=nilvera),
            patch.dict(sys.modules, FRAPPE_MODULES),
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
        before = SITE.state()

        answer = api.cancel_invoice("ACC-SINV-2026-00012", "Order withdrawn by the buyer.")

        self.assertFalse(answer["cancelled"])
        self.assertEqual(
            answer["message"],
            "tr:Nilvera refused to cancel the invoice. The cancel period may have ended.",
        )
        # Nilvera's own text stays in the Error Log.
        self.assertNotIn(EXPIRED_ANSWER, str(answer))
        self.assertIn(EXPIRED_ANSWER, SITE.errors)
        self.assertIn("return invoice (Credit Note)", answer["guidance"])
        self.assertEqual(SITE.state(), before)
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

    def cancel(self, invoice="ACC-SINV-2026-00011", reason="Order withdrawn by the buyer."):
        """One HTTP request: Frappe commits after an answer and rolls back after an error."""
        frappe.local = types.SimpleNamespace()
        try:
            answer = api.cancel_invoice(invoice, reason)
        except Exception:
            SITE.rollback()
            raise
        SITE.commit()
        return answer

    def assert_state(self, docstatus, status, invoice="ACC-SINV-2026-00011"):
        record = SITE.invoices[invoice]
        self.assertEqual((record["docstatus"], record["custom_trl_einvoice_status"]), (docstatus, status))

    def test_lost_cancel_answer_is_settled_by_the_status_query(self):
        TrialNilveraEArchive.fault = "lost"
        self.assertTrue(self.cancel()["cancelled"])
        self.assert_state(2, "Cancelled")

    def test_unreachable_nilvera_leaves_a_mark_and_the_retry_completes(self):
        TrialNilveraEArchive.fault = "unreachable"
        answer = self.cancel()
        self.assertEqual((answer["cancelled"], answer["status"]), (False, "Cancel Pending"))
        self.assertEqual(answer["guidance"], "")
        self.assert_state(1, "Cancel Pending")
        self.assertEqual(SITE.webhooks_sent, [])

        # Nilvera did cancel it. The retry learns that from the status and sends no second cancel.
        TrialNilveraEArchive.fault = ""
        TrialNilveraEArchive.documents["uuid-open"] = "Canceled"
        self.assertTrue(self.cancel()["cancelled"])
        self.assert_state(2, "Cancelled")
        self.assertEqual(TrialNilveraEArchive.cancel_calls, ["uuid-open"])

    def test_retry_sends_the_cancel_again_when_nilvera_did_not_process_it(self):
        TrialNilveraEArchive.fault = "unreachable"
        self.cancel()
        TrialNilveraEArchive.fault = ""
        self.assertTrue(self.cancel()["cancelled"])
        self.assertEqual(TrialNilveraEArchive.documents["uuid-open"], "Canceled")

    def test_failed_commit_after_the_cancel_is_settled_by_a_retry(self):
        api.cancel_invoice("ACC-SINV-2026-00011", "Order withdrawn by the buyer.")
        SITE.rollback()  # The final commit of the request failed.
        self.assert_state(1, "Cancel Pending")

        self.assertTrue(self.cancel()["cancelled"])
        self.assert_state(2, "Cancelled")

    def test_already_cancelled_refusal_completes_the_record(self):
        TrialNilveraEArchive.documents["uuid-open"] = "Canceled"
        self.assertTrue(self.cancel()["cancelled"])
        self.assert_state(2, "Cancelled")

    def test_refusal_without_a_status_gives_no_return_advice(self):
        TrialNilveraEArchive.fault = "no_status"
        answer = self.cancel("ACC-SINV-2026-00012")
        self.assertEqual((answer["status"], answer["guidance"]), ("Cancel Pending", ""))
        self.assert_state(1, "Cancel Pending", "ACC-SINV-2026-00012")

    def test_answer_without_a_cancelled_status_is_not_a_cancel(self):
        TrialNilveraEArchive.fault = "waiting"
        answer = self.cancel()
        self.assertEqual((answer["cancelled"], answer["status"]), (False, "Cancel Pending"))
        self.assert_state(1, "Cancel Pending")

    def test_refused_cancel_sends_no_webhook(self):
        self.cancel("ACC-SINV-2026-00012")
        self.assertEqual(SITE.webhooks_sent, [])
        # A later event of the same request still leaves, and only that one.
        frappe.local = types.SimpleNamespace()
        api.cancel_invoice("ACC-SINV-2026-00012", "Order withdrawn by the buyer.")
        _queue_webhook("ACC-SINV-2026-00012", "on_change")
        SITE.commit()
        self.assertEqual(SITE.webhooks_sent, [("ACC-SINV-2026-00012", "on_change")])

    def test_completed_cancel_sends_its_webhook_and_keeps_the_reason(self):
        self.cancel(reason="Wrong <b>buyer</b>.")
        self.assertEqual(SITE.webhooks_sent, [("ACC-SINV-2026-00011", "on_cancel")])
        text = "tr:The e-invoice was cancelled at Nilvera. Reason: Wrong &lt;b&gt;buyer&lt;/b&gt;."
        self.assertEqual(SITE.comments, [("ACC-SINV-2026-00011", "Info", text)])

    def test_erp_refusal_keeps_the_invoice_and_calls_no_provider(self):
        SITE.erp_refuses = True
        with self.assertRaises(frappe.ValidationError):
            self.cancel()
        self.assert_state(1, "Accepted")
        self.assertEqual(TrialNilveraEArchive.cancel_calls, [])

    def test_repeated_request_succeeds_and_a_draft_gets_no_return_advice(self):
        self.cancel()
        self.assertTrue(self.cancel()["cancelled"])
        self.assertEqual(TrialNilveraEArchive.cancel_calls, ["uuid-open"])
        SITE.invoices["ACC-SINV-2026-00012"]["docstatus"] = 0
        answer = self.cancel("ACC-SINV-2026-00012")
        self.assertEqual((answer["cancelled"], answer["guidance"]), (False, ""))

    def test_desk_cancelled_invoice_is_also_cancelled_at_nilvera(self):
        SITE.invoices["ACC-SINV-2026-00011"]["docstatus"] = 2
        self.assertTrue(self.cancel()["cancelled"])
        self.assertEqual(TrialNilveraEArchive.documents["uuid-open"], "Canceled")
        self.assertEqual(SITE.gl_entries[2:], [])

    def test_only_an_e_archive_document_is_sent_to_cancel(self):
        for document_type, advised in (("E-Invoice", True), (None, False)):
            with self.subTest(document_type=document_type):
                SITE.invoices["ACC-SINV-2026-00011"]["custom_trl_einvoice_type"] = document_type
                answer = self.cancel()
                self.assertEqual((answer["cancelled"], bool(answer["guidance"])), (False, advised))
                self.assert_state(1, "Accepted")
        self.assertEqual(TrialNilveraEArchive.cancel_calls, [])


class ProviderSetupTest(unittest.TestCase):
    def test_site_without_a_provider_gets_a_clear_error(self):
        missing = ProviderNotFoundError("e_invoice", "TR")
        with (
            patch("platform_core.sdk.locale_providers.provider_for", side_effect=missing),
            self.assertRaisesRegex(frappe.ValidationError, "No e-invoice service is set up"),
        ):
            api.e_invoice_provider()


class TrialForm:
    """A Sales Invoice as Frappe hands it to the `validate` hook."""

    def __init__(self, stored, **changes):
        self.stored = stored
        self.values = {**(stored or {}), **changes}

    def is_new(self):
        return self.stored is None

    def get_doc_before_save(self):
        return self.stored

    def get(self, field):
        return self.values.get(field)

    def set(self, field, value):
        self.values[field] = value


class ProtectedFieldsTest(unittest.TestCase):
    """The UUID decides which Nilvera document is cancelled, so a user must not write it."""

    def setUp(self):
        patcher = patch.dict(sys.modules, FRAPPE_MODULES)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_fields_are_locked_after_submission_and_the_uuid_is_unique(self):
        fields = {row["fieldname"]: row for row in status_module.status_field_definitions()}
        for row in fields.values():
            # An explicit 0 also corrects the field on installed sites.
            self.assertEqual((row["allow_on_submit"], row["no_copy"]), (0, 1))
        self.assertEqual(fields["custom_trl_einvoice_uuid"]["unique"], 1)

    def test_draft_change_by_hand_is_refused(self):
        stored = {"custom_trl_einvoice_uuid": None, "custom_trl_einvoice_status": ""}
        for field in status_module.STATUS_FIELDS:
            with self.subTest(field=field), self.assertRaises(frappe.ValidationError):
                status_module.protect_system_fields(TrialForm(stored, **{field: "uuid-other-company"}))
        # None and an empty text are the same empty field.
        status_module.protect_system_fields(TrialForm(stored, custom_trl_einvoice_status=None, remarks="x"))

    def test_new_or_copied_invoice_starts_without_the_values(self):
        form = TrialForm(None, custom_trl_einvoice_uuid="uuid-other-company", remarks="x")
        status_module.protect_system_fields(form)
        self.assertIsNone(form.get("custom_trl_einvoice_uuid"))
        self.assertEqual(form.get("remarks"), "x")

    def test_hook_runs_the_check_on_sales_invoices(self):
        # Frappe skips `validate` when a save sends docstatus 2, but it still writes every field.
        for event in ("validate", "before_cancel"):
            with self.subTest(event=event):
                self.assertEqual(
                    hooks.doc_events["Sales Invoice"].get(event),
                    "tr_localization.e_invoice_status.protect_system_fields",
                )

    def test_a_cancel_by_hand_cannot_bring_another_uuid(self):
        stored = {"docstatus": 1, "custom_trl_einvoice_uuid": "uuid-open"}
        check = getattr(status_module, hooks.doc_events["Sales Invoice"]["before_cancel"].rpartition(".")[2])
        with self.assertRaises(frappe.ValidationError):
            check(TrialForm(stored, docstatus=2, custom_trl_einvoice_uuid="uuid-other-company"))
        check(TrialForm(stored, docstatus=2))


if __name__ == "__main__":
    unittest.main()
