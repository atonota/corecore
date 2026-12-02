"""The upgrade step that sets the default locale of an existing platform realm (AJA-5038).

Keycloak's --import-realm skips a realm that already exists. An installation made before
AJA-1777 therefore keeps the default locale tr, while a new installation opens in English.
These tests start from such a realm and run the operator command against a fake Admin API.
Keycloak is not needed.
"""

import copy
import http.client
import io
import json
import runpy
import unittest
import urllib.error
from urllib.parse import urlsplit
from unittest.mock import MagicMock, patch

from helpers import DIRECTORY, read_realm

COMMAND = DIRECTORY / "bin" / "set-default-locale.py"
KEYCLOAK = "https://identity.example.test"
CONFIRMATION = "SET defaultLocale en"
# A synthetic test value. The name avoids words that scanners read as a hardcoded credential.
OPERATOR_BEARER = "dummy-admin-bearer"


class FakeKeycloak:
    """An existing platform realm from before AJA-1777: the default locale is tr."""

    def __init__(self):
        self.realm = {
            "id": "realm-id",
            "realm": "platform",
            "enabled": True,
            "internationalizationEnabled": True,
            "supportedLocales": ["en", "tr"],
            "defaultLocale": "tr",
            "loginTheme": "identity",
            "accountTheme": "identity",
            "ssoSessionIdleTimeout": 1800,
            "smtpServer": {"host": "mail.example.test", "from": "noreply@example.test"},
            "attributes": {"operatorNote": "kept"},
        }
        self.calls = []
        # Keycloak answers 204 but stores nothing.
        self.ignore_writes = False
        # Keycloak stores the locale and also changes another realm setting.
        self.side_effect = {}
        # A GET gets an HTML page, as from a proxy login screen.
        self.html = False
        # Keycloak stores the write, then the connection drops before the reply arrives.
        self.drop_write_reply = False
        # Keycloak stores the write, then the reply is not valid HTTP.
        self.garble_write_reply = False
        # Keycloak stores the write and answers 204, then every later read times out.
        self.fail_reads_after_write = False
        # Keycloak or a proxy answers the write with this HTTP status and stores nothing.
        self.write_status = None

    def writes(self):
        return [call for call in self.calls if call.get_method() != "GET"]

    def open(self, request, *, timeout):
        path = urlsplit(request.full_url).path
        method = request.get_method()
        self.calls.append(request)
        if path != "/admin/realms/platform" or method not in ("GET", "PUT"):
            raise AssertionError(f"Unexpected request {method} {path}")
        response = MagicMock()
        if method == "GET" and self.fail_reads_after_write and len(self.writes()) > 0:
            raise TimeoutError("timed out")
        if method == "GET":
            body = b"<html><body>Sign in</body></html>" if self.html else json.dumps(self.realm).encode()
            response.__enter__.return_value.status = 200
            response.__enter__.return_value.read.return_value = body
            return response
        if self.write_status is not None:
            raise urllib.error.HTTPError(request.full_url, self.write_status, "Error", {}, io.BytesIO(b""))
        if not self.ignore_writes:
            # Keycloak keeps every realm setting that the request leaves out.
            self.realm.update(json.loads(request.data))
            self.realm.update(self.side_effect)
        if self.garble_write_reply:
            raise http.client.BadStatusLine("garbled")
        if self.drop_write_reply:
            raise ConnectionResetError("Connection reset by peer")
        response.__enter__.return_value.status = 204
        response.__enter__.return_value.read.return_value = b""
        return response


class SetDefaultLocaleTest(unittest.TestCase):
    def run_command(self, args=(KEYCLOAK,), *, tty=True, reply=CONFIRMATION, server=None):
        opener = MagicMock()
        if server is not None:
            opener.open.side_effect = server.open
        with (
            patch("sys.argv", [str(COMMAND), *args]),
            patch("sys.stdin.isatty", return_value=tty),
            patch("sys.stderr.isatty", return_value=tty),
            patch("builtins.input", return_value=reply),
            patch("builtins.print") as output,
            patch("getpass.getpass", return_value=OPERATOR_BEARER) as prompt,
            patch("urllib.request.build_opener", return_value=opener),
        ):
            with self.assertRaises(SystemExit) as stopped:
                runpy.run_path(str(COMMAND), run_name="__main__")
        return stopped.exception.code, opener, str(output.call_args_list), prompt

    def test_realm_with_default_locale_tr_becomes_en(self):
        server = FakeKeycloak()
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 0, output)
        self.assertEqual(server.realm["defaultLocale"], "en")
        self.assertIn("defaultLocale tr -> en", output)
        self.assertIn("1 change(s)", output)
        self.assertIn("Ready: defaultLocale en", output)

    def test_wanted_locale_comes_from_the_realm_file(self):
        # A new installation imports the realm file. The upgrade step must reach the same value.
        self.assertEqual(read_realm()["defaultLocale"], "en")
        server = FakeKeycloak()
        self.run_command(server=server)
        self.assertEqual(server.realm["defaultLocale"], read_realm()["defaultLocale"])

    def test_the_only_write_holds_only_the_default_locale(self):
        server = FakeKeycloak()
        self.run_command(server=server)
        writes = server.writes()
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0].get_method(), "PUT")
        self.assertEqual(json.loads(writes[0].data), {"defaultLocale": "en"})

    def test_other_realm_settings_stay_as_they_were(self):
        server = FakeKeycloak()
        before = copy.deepcopy(server.realm)
        self.run_command(server=server)
        after = copy.deepcopy(server.realm)
        self.assertEqual(after["supportedLocales"], ["en", "tr"])
        del before["defaultLocale"], after["defaultLocale"]
        self.assertEqual(after, before)

    def test_second_run_changes_nothing(self):
        server = FakeKeycloak()
        self.run_command(server=server)
        writes = len(server.writes())
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 0, output)
        self.assertEqual(len(server.writes()), writes)
        self.assertEqual(server.realm["defaultLocale"], "en")
        self.assertIn("0 change(s)", output)

    def test_realm_without_a_default_locale_becomes_en(self):
        server = FakeKeycloak()
        del server.realm["defaultLocale"]
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 0, output)
        self.assertEqual(server.realm["defaultLocale"], "en")

    def test_realm_that_does_not_support_en_is_refused_without_writes(self):
        server = FakeKeycloak()
        server.realm["supportedLocales"] = ["tr"]
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1)
        self.assertEqual(server.writes(), [])
        self.assertEqual(server.realm["supportedLocales"], ["tr"])
        self.assertIn("Nothing was changed.", output)

    def test_realm_with_internationalization_off_is_refused_without_writes(self):
        server = FakeKeycloak()
        server.realm["internationalizationEnabled"] = False
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1)
        self.assertEqual(server.writes(), [])
        self.assertIn("Nothing was changed.", output)

    def test_default_locale_en_without_en_in_supported_locales_is_not_ready(self):
        server = FakeKeycloak()
        server.realm["defaultLocale"] = "en"
        server.realm["supportedLocales"] = ["tr"]
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertNotIn("Ready", output)
        self.assertIn("does not offer the locale en", output)
        self.assertEqual(server.writes(), [])

    def test_default_locale_en_with_internationalization_off_is_not_ready(self):
        server = FakeKeycloak()
        server.realm["defaultLocale"] = "en"
        server.realm["internationalizationEnabled"] = False
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertNotIn("Ready", output)
        self.assertIn("does not offer the locale en", output)
        self.assertEqual(server.writes(), [])

    def test_default_locale_en_that_the_realm_offers_is_ready_without_writes(self):
        server = FakeKeycloak()
        server.realm["defaultLocale"] = "en"
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 0, output)
        self.assertEqual(server.writes(), [])
        self.assertIn("0 change(s)", output)
        self.assertIn("Ready: defaultLocale en", output)

    def test_lost_write_reply_is_reported_as_unverified(self):
        # Keycloak stored the setting, but the command never saw the 204.
        server = FakeKeycloak()
        server.drop_write_reply = True
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertEqual(server.realm["defaultLocale"], "en")
        self.assertNotIn("Nothing was changed.", output)
        self.assertNotIn("Ready", output)
        self.assertIn("could not be verified", output)
        self.assertIn("defaultLocale tr -> en", output)

    def test_garbled_write_reply_is_reported_as_unverified(self):
        # BadStatusLine is an HTTPException, not an OSError. It must not end in a traceback.
        server = FakeKeycloak()
        server.garble_write_reply = True
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertEqual(server.realm["defaultLocale"], "en")
        self.assertNotIn("Nothing was changed.", output)
        self.assertNotIn("Ready", output)
        self.assertIn("could not be verified", output)

    def test_accepted_write_stays_unverified_when_the_last_read_fails(self):
        # A 204 alone does not prove the stored value. Only the last read does.
        server = FakeKeycloak()
        server.fail_reads_after_write = True
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertNotIn("Already changed before the error", output)
        self.assertNotIn("Nothing was changed.", output)
        self.assertNotIn("Ready", output)
        self.assertIn("could not be verified", output)
        self.assertIn("defaultLocale tr -> en", output)

    def test_gateway_error_on_the_write_is_reported_as_unverified(self):
        # A proxy answers 502. Keycloak may still have stored the setting.
        server = FakeKeycloak()
        server.write_status = 502
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertNotIn("Nothing was changed.", output)
        self.assertNotIn("Ready", output)
        self.assertIn("could not be verified", output)

    def test_write_that_keycloak_refused_changed_nothing(self):
        # A 403 is Keycloak's own answer: it did not act on the request.
        server = FakeKeycloak()
        server.write_status = 403
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertEqual(server.realm["defaultLocale"], "tr")
        self.assertIn("Nothing was changed.", output)
        self.assertNotIn("could not be verified", output)
        self.assertNotIn("Ready", output)

    def test_write_that_keycloak_did_not_store_is_an_error(self):
        server = FakeKeycloak()
        server.ignore_writes = True
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1)
        self.assertNotIn("Ready", output)
        # Keycloak said 204, so the command cannot promise that nothing changed.
        self.assertNotIn("Nothing was changed.", output)
        self.assertIn("defaultLocale tr", output)

    def test_accepted_write_that_reads_back_differently_is_not_nothing_changed(self):
        # Keycloak answered 204, then another administrator set a third locale.
        server = FakeKeycloak()
        server.side_effect = {"defaultLocale": "de"}
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertNotIn("Nothing was changed.", output)
        self.assertNotIn("Ready", output)
        self.assertIn("Keycloak accepted the write", output)
        self.assertIn("defaultLocale de", output)

    def test_reordered_supported_locales_are_not_a_changed_setting(self):
        # Keycloak keeps the locales as a set. The same locales can come back in another order.
        server = FakeKeycloak()
        server.side_effect = {"supportedLocales": ["tr", "en"]}
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 0, output)
        self.assertIn("Ready: defaultLocale en", output)

    def test_changed_supported_locales_are_reported_as_an_error(self):
        server = FakeKeycloak()
        server.side_effect = {"supportedLocales": ["en", "tr", "de"]}
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertIn("supportedLocales", output)
        self.assertNotIn("Ready", output)

    def test_changed_other_setting_is_reported_as_an_error(self):
        server = FakeKeycloak()
        server.side_effect = {"loginTheme": "keycloak"}
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1)
        self.assertIn("loginTheme", output)
        self.assertNotIn("Ready", output)

    def test_html_reply_is_a_keycloak_error_without_writes(self):
        server = FakeKeycloak()
        server.html = True
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertIn("not JSON", output)
        self.assertEqual(server.writes(), [])

    def test_token_is_never_printed(self):
        server = FakeKeycloak()
        _, _, output, _ = self.run_command(server=server)
        self.assertNotIn(OPERATOR_BEARER, output)

    def test_admin_requests_use_the_operator_token_and_only_the_platform_realm(self):
        server = FakeKeycloak()
        self.run_command(server=server)
        self.assertTrue(server.calls)
        for call in server.calls:
            self.assertEqual(call.get_header("Authorization"), f"Bearer {OPERATOR_BEARER}")
            self.assertEqual(call.full_url, f"{KEYCLOAK}/admin/realms/platform")

    def test_preview_needs_no_terminal_token_or_network(self):
        code, opener, output, prompt = self.run_command([KEYCLOAK, "--preview"], tty=False)
        self.assertEqual(code, 0)
        self.assertIn("defaultLocale", output)
        opener.open.assert_not_called()
        prompt.assert_not_called()

    def test_declined_confirmation_never_asks_or_calls(self):
        code, opener, _, prompt = self.run_command(reply="no")
        self.assertEqual(code, 2)
        opener.open.assert_not_called()
        prompt.assert_not_called()

    def test_noninteractive_run_is_refused(self):
        code, opener, _, prompt = self.run_command(tty=False)
        self.assertEqual(code, 2)
        opener.open.assert_not_called()
        prompt.assert_not_called()

    def test_plain_http_is_accepted_only_for_a_local_keycloak(self):
        code, _, _, _ = self.run_command(["http://identity.example.test", "--preview"], tty=False)
        self.assertNotEqual(code, 0)
        code, _, _, _ = self.run_command(["http://localhost:8080", "--preview"], tty=False)
        self.assertEqual(code, 0)

    def test_readme_explains_the_step_for_an_existing_realm(self):
        readme = (DIRECTORY / "README.md").read_text(encoding="utf-8")
        section = readme.split("### Mevcut realm'de varsayılan dili `en` yapma", 1)[1].split("\n## ", 1)[0]
        self.assertIn("bin/set-default-locale.py", section)
        self.assertIn("--preview", section)
        self.assertIn(CONFIRMATION, section)
        self.assertIn("could not be verified", section)

    def test_readme_promises_the_unverified_message_only_for_this_command(self):
        readme = (DIRECTORY / "README.md").read_text(encoding="utf-8")
        self.assertEqual(readme.count("could not be verified"), 1)


if __name__ == "__main__":
    unittest.main()
