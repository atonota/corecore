# SPDX-License-Identifier: MIT
"""Authorization regression checks for the Nilvera status read; real HTTP checks remain a separate site gate."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from tr_localization.api.e_invoice import refresh_status


class EInvoiceStatusAuthorizationTest(unittest.TestCase):
    def test_refresh_status_guest_denied(self):
        with (
            patch.object(frappe, "session", SimpleNamespace(user="Guest")),
            patch.object(frappe, "get_roles", return_value=["Guest"]),
            patch.object(frappe, "has_permission", return_value=False),
            patch("tr_localization.api.e_invoice.NilveraStatusClient") as client,
            patch("tr_localization.api.e_invoice.EInvoiceStatusService") as service,
            self.assertRaises(frappe.PermissionError),
        ):
            refresh_status("ACC-SINV-CC-P423-0001")
        client.assert_not_called()
        service.assert_not_called()

    def test_refresh_status_foreign_data_denied(self):
        # The user holds an accounts role, but the invoice belongs to a company outside
        # the user's permissions, so the record check refuses it before Nilvera is asked.
        with (
            patch.object(frappe, "session", SimpleNamespace(user="restricted@example.test")),
            patch.object(frappe, "only_for"),
            patch.object(frappe, "has_permission", return_value=False) as has_permission,
            patch("tr_localization.api.e_invoice.NilveraStatusClient") as client,
            patch("tr_localization.api.e_invoice.EInvoiceStatusService") as service,
            self.assertRaises(frappe.PermissionError),
        ):
            refresh_status("ACC-SINV-OTHER-0001")
        has_permission.assert_called_once_with("Sales Invoice", ptype="read", doc="ACC-SINV-OTHER-0001")
        client.assert_not_called()
        service.assert_not_called()
