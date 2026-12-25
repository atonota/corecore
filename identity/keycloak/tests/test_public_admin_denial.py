# SPDX-License-Identifier: MIT
import runpy
import unittest
from unittest.mock import Mock, call

from helpers import DIRECTORY

check_public_admin = runpy.run_path(str(DIRECTORY / "bin" / "check_public_admin.py"))["check_public_admin"]


class PublicAdminDenialTests(unittest.TestCase):
    def test_checks_both_admin_routes(self):
        get_status = Mock(return_value=403)
        self.assertEqual(check_public_admin("https://login.example.test/", get_status), [])
        self.assertEqual(get_status.call_args_list, [
            call("https://login.example.test/admin"),
            call("https://login.example.test/admin/realms/platform"),
        ])

    def test_redirect_and_unauthorized_are_failures(self):
        get_status = Mock(side_effect=[302, 401])
        self.assertEqual(
            check_public_admin("https://login.example.test", get_status),
            ["/admin: HTTP 302", "/admin/realms/platform: HTTP 401"],
        )
