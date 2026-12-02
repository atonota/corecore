"""The upgrade step that adds press-invite-preview to an existing platform realm (AJA-3613).

Keycloak's --import-realm skips a realm that already exists. An installation made before
AJA-3546 therefore never gets the press-invite-preview client. These tests start from such a
realm and run the operator command against a fake Admin API. Keycloak is not needed.
"""

import json
import runpy
import unittest
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import MagicMock, patch

from helpers import DIRECTORY, read_realm

COMMAND = DIRECTORY / "bin" / "add-press-invite-preview.py"
KEYCLOAK = "https://identity.example.test"
CLIENT = "press-invite-preview"
SCOPE = "aud-identity-sync"
# Synthetic test values. The names avoid words that scanners read as a hardcoded credential.
OPERATOR_BEARER = "dummy-admin-bearer"
ENTERED_VALUE = "synthetic-preview-value-0123456789abcdef"
STORED_VALUE = "kept-value"
REALM_SCOPES = ("roles", "service_account", "basic", "profile", "email", SCOPE)


def template():
    return next(client for client in read_realm()["clients"] if client["clientId"] == CLIENT)


def template_scope_description():
    return next(scope for scope in read_realm()["clientScopes"] if scope["name"] == SCOPE)["description"]


class FakeKeycloak:
    """An existing platform realm from before AJA-3546: press-service is there, the preview client is not."""

    def __init__(self):
        self.scopes = {
            name: {"id": f"scope-{name}", "name": name, "protocol": "openid-connect"} for name in REALM_SCOPES
        }
        self.scopes[SCOPE]["description"] = "Only tenant service clients and press-service may request it."
        self.clients = {"press-service": {"id": "id-press-service", "clientId": "press-service"}}
        self.bindings = {"id-press-service": {"default": set(), "optional": {f"scope-{SCOPE}"}}}
        self.calls = []
        # A path ending; a GET to it gets an HTML page, as from a proxy login screen.
        self.html_for = None
        # Settings Keycloak stores differently from the request when it creates a client.
        self.create_overrides = {}

    def writes(self):
        return [call for call in self.calls if call.get_method() != "GET"]

    def add_client(self, **changes):
        client = {**template(), **changes, "id": f"id-{CLIENT}", "secret": STORED_VALUE}
        default = {f"scope-{name}" for name in client.pop("defaultClientScopes")}
        optional = {f"scope-{name}" for name in client.pop("optionalClientScopes")}
        self.clients[CLIENT] = client
        self.bindings[client["id"]] = {"default": default, "optional": optional}

    def open(self, request, *, timeout):
        if self.html_for and request.get_method() == "GET" and request.full_url.endswith(self.html_for):
            self.calls.append(request)
            response = MagicMock()
            response.__enter__.return_value.status = 200
            response.__enter__.return_value.read.return_value = b"<html><body>Sign in</body></html>"
            return response
        parts = urlsplit(request.full_url)
        path = parts.path.removeprefix("/admin/realms/platform")
        method = request.get_method()
        self.calls.append(request)
        body = json.loads(request.data) if request.data else None
        status, reply_body = 200, None
        if method == "GET" and path == "/clients":
            name = parse_qs(parts.query)["clientId"][0]
            reply_body = [dict(self.clients[name])] if name in self.clients else []
        elif method == "POST" and path == "/clients":
            if body["clientId"] in self.clients:
                raise HTTPError(request.full_url, 409, "Conflict", {}, BytesIO())
            client = {**body, **self.create_overrides, "id": f"id-{body['clientId']}"}
            # Keycloak binds the named scopes when it creates the client.
            default = {f"scope-{name}" for name in client.pop("defaultClientScopes", [])}
            optional = {f"scope-{name}" for name in client.pop("optionalClientScopes", [])}
            self.clients[body["clientId"]] = client
            self.bindings[client["id"]] = {"default": default, "optional": optional}
            status = 201
        elif method == "GET" and path == "/client-scopes":
            reply_body = [dict(scope) for scope in self.scopes.values()]
        elif method == "PUT" and path.startswith("/client-scopes/"):
            name = next(name for name, scope in self.scopes.items() if scope["id"] == path.rsplit("/", 1)[1])
            self.scopes[name] = body
            status = 204
        elif path.startswith("/clients/"):
            _, _, client_id, kind, *rest = path.split("/")
            category = kind.removesuffix("-client-scopes")
            if method == "GET":
                bound = self.bindings[client_id][category]
                reply_body = [{"id": scope, "name": scope.removeprefix("scope-")} for scope in bound]
            elif method == "PUT":
                self.bindings[client_id][category].add(rest[0])
                status = 204
            else:
                raise AssertionError(f"Unexpected request {method} {path}")
        else:
            raise AssertionError(f"Unexpected request {method} {path}")
        response = MagicMock()
        response.__enter__.return_value.status = status
        response.__enter__.return_value.read.return_value = json.dumps(reply_body).encode()
        return response


class AddPressInvitePreviewTest(unittest.TestCase):
    def run_command(self, args=(KEYCLOAK,), *, tty=True, reply=f"ADD {CLIENT}", server=None, entered=ENTERED_VALUE):
        opener = MagicMock()
        if server is not None:
            opener.open.side_effect = server.open
        prompts = {"token": OPERATOR_BEARER, "secret": entered}
        with (
            patch("sys.argv", [str(COMMAND), *args]),
            patch("sys.stdin.isatty", return_value=tty),
            patch("sys.stderr.isatty", return_value=tty),
            patch("builtins.input", return_value=reply),
            patch("builtins.print") as output,
            patch(
                "getpass.getpass",
                side_effect=lambda prompt: prompts["secret" if "SECRET" in prompt else "token"],
            ) as prompt,
            patch("urllib.request.build_opener", return_value=opener),
        ):
            with self.assertRaises(SystemExit) as stopped:
                runpy.run_path(str(COMMAND), run_name="__main__")
        return stopped.exception.code, opener, str(output.call_args_list), prompt

    def test_missing_client_is_created_from_the_realm_file(self):
        server = FakeKeycloak()
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 0, output)
        created = server.clients[CLIENT]
        wanted = template()
        for key in (
            "standardFlowEnabled",
            "directAccessGrantsEnabled",
            "implicitFlowEnabled",
            "serviceAccountsEnabled",
            "publicClient",
            "fullScopeAllowed",
            "clientAuthenticatorType",
        ):
            self.assertEqual(created[key], wanted[key], key)
        self.assertEqual(created["attributes"], wanted["attributes"])
        self.assertEqual(created["secret"], ENTERED_VALUE)
        bindings = server.bindings[created["id"]]
        self.assertEqual(bindings["optional"], {f"scope-{SCOPE}"})
        self.assertEqual(bindings["default"], {"scope-roles", "scope-service_account", "scope-basic"})
        self.assertIn(f"Ready: {CLIENT}", output)

    def test_audience_scope_description_is_updated(self):
        server = FakeKeycloak()
        self.run_command(server=server)
        self.assertEqual(server.scopes[SCOPE]["description"], template_scope_description())
        self.assertEqual(server.scopes[SCOPE]["id"], f"scope-{SCOPE}")

    def test_second_run_changes_nothing_and_asks_no_secret(self):
        server = FakeKeycloak()
        self.run_command(server=server)
        writes = len(server.writes())
        code, _, output, prompt = self.run_command(server=server)
        self.assertEqual(code, 0, output)
        self.assertEqual(len(server.writes()), writes)
        self.assertEqual(list(server.clients).count(CLIENT), 1)
        self.assertEqual(server.clients[CLIENT]["secret"], ENTERED_VALUE)
        self.assertEqual(prompt.call_count, 1)
        self.assertIn("0 change(s)", output)

    def test_existing_client_without_scope_gets_only_the_binding(self):
        server = FakeKeycloak()
        server.add_client(optionalClientScopes=[])
        server.scopes[SCOPE]["description"] = template_scope_description()
        code, _, output, prompt = self.run_command(server=server)
        self.assertEqual(code, 0, output)
        self.assertEqual(server.bindings[f"id-{CLIENT}"]["optional"], {f"scope-{SCOPE}"})
        self.assertEqual(server.clients[CLIENT]["secret"], STORED_VALUE)
        self.assertFalse(any(call.get_method() == "POST" for call in server.calls))
        self.assertEqual(prompt.call_count, 1)

    def test_conflicting_existing_client_is_refused_without_writes(self):
        server = FakeKeycloak()
        server.add_client(standardFlowEnabled=True)
        code, _, _, _ = self.run_command(server=server)
        self.assertEqual(code, 1)
        self.assertEqual(server.writes(), [])

    def test_conflict_before_any_write_says_nothing_was_changed(self):
        server = FakeKeycloak()
        server.add_client(standardFlowEnabled=True)
        _, _, output, _ = self.run_command(server=server)
        self.assertIn("Nothing was changed.", output)

    def test_html_reply_is_a_keycloak_error_not_a_secret_error(self):
        server = FakeKeycloak()
        server.html_for = "/client-scopes"
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertIn("Keycloak", output)
        self.assertIn("not JSON", output)
        self.assertNotIn("32 visible characters", output)
        self.assertEqual(server.writes(), [])

    def test_html_reply_after_create_names_the_created_client(self):
        server = FakeKeycloak()
        server.html_for = "-client-scopes"
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertIn("not JSON", output)
        self.assertNotIn("32 visible characters", output)
        self.assertNotIn("Nothing was changed.", output)
        self.assertIn(f"client {CLIENT}: created", output)

    def test_failure_after_create_lists_the_created_client(self):
        server = FakeKeycloak()
        server.create_overrides = {"standardFlowEnabled": True}
        code, _, output, _ = self.run_command(server=server)
        self.assertEqual(code, 1, output)
        self.assertEqual(len(server.writes()), 1)
        self.assertNotIn("Nothing was changed.", output)
        self.assertIn(f"client {CLIENT}: created", output)

    def test_readme_explains_hidden_prompt_and_first_install_variable(self):
        readme = (DIRECTORY / "README.md").read_text(encoding="utf-8")
        section = readme.split("### Mevcut realm'e `press-invite-preview` istemcisini ekleme", 1)[1]
        step = section.split("\n2. ", 1)[1].split("\n3. ", 1)[0]
        self.assertIn("ilk kurulum", step)
        self.assertIn("gizli", step)

    def test_extra_audience_on_existing_client_is_refused(self):
        server = FakeKeycloak()
        server.add_client(optionalClientScopes=[SCOPE, "profile"])
        code, _, _, _ = self.run_command(server=server)
        self.assertEqual(code, 1)
        self.assertEqual(server.writes(), [])

    def test_missing_audience_scope_is_refused_without_writes(self):
        server = FakeKeycloak()
        del server.scopes[SCOPE]
        code, _, _, prompt = self.run_command(server=server)
        self.assertEqual(code, 1)
        self.assertEqual(server.writes(), [])
        self.assertEqual(prompt.call_count, 1)

    def test_short_secret_is_refused_without_writes(self):
        server = FakeKeycloak()
        code, _, _, _ = self.run_command(server=server, entered="short")
        self.assertEqual(code, 2)
        self.assertEqual(server.writes(), [])

    def test_secrets_are_never_printed(self):
        server = FakeKeycloak()
        _, _, output, _ = self.run_command(server=server)
        self.assertNotIn(ENTERED_VALUE, output)
        self.assertNotIn(OPERATOR_BEARER, output)

    def test_admin_requests_use_the_operator_token(self):
        server = FakeKeycloak()
        self.run_command(server=server)
        self.assertTrue(server.calls)
        for call in server.calls:
            self.assertEqual(call.get_header("Authorization"), f"Bearer {OPERATOR_BEARER}")
            self.assertTrue(call.full_url.startswith(f"{KEYCLOAK}/admin/realms/platform/"))

    def test_preview_needs_no_terminal_token_or_network(self):
        code, opener, output, prompt = self.run_command([KEYCLOAK, "--preview"], tty=False)
        self.assertEqual(code, 0)
        self.assertIn(CLIENT, output)
        self.assertIn(SCOPE, output)
        self.assertNotIn("ATONOTA_PRESS_INVITE_PREVIEW_SECRET}", output)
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


if __name__ == "__main__":
    unittest.main()
