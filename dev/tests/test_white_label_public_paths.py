# SPDX-License-Identifier: MIT
"""White label B4 (AJA-5417): the addresses a browser sees carry no infrastructure or folder name.

A customer sees the sign-in start, the sign-in return and the files of the sign-in page in the
address bar or in the network log. A search engine can see them too. These addresses must not name
the identity product, the framework or an app folder.

The apps keep their internal method names. `override_whitelisted_methods` gives each browser-facing
method a neutral public name, and the code, the realm and the edge use only that name. A custom page
renderer serves the sign-in page files under a neutral path.

Two Press addresses stay as they are, because no browser ever calls them. The identity server sends
the logout notice, and the payment provider sends the payment notice. Both are server-to-server
calls, and their addresses are registered outside this repository.

The check reads the source without the framework. The forbidden terms are the name guard's hashes
(`dev/name_guard/hashes.json`) plus the two app folder names.
"""

import ast
import json
import re
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND / "dev/name_guard"))

import check_pr_text  # noqa: E402

PLATFORM = BACKEND / "apps/platform_core/platform_core"
PRESS = BACKEND / "apps/press_tr/press_tr"
REALM = BACKEND / "identity/keycloak/realm/platform-realm.json"
CADDY = BACKEND / "deploy/compose/site.caddy.template"
FAMILIES = check_pr_text.load_families(check_pr_text.HASHES)
APP_FOLDERS = ("platform_core", "press_tr")

# Public name -> internal method. The tenant and Press names differ, so no app overrides the other.
TENANT_ALIASES = {
    "sign_in.start": "platform_core.api.auth.start_login",
    "sign_in.complete": "platform_core.api.auth.keycloak_callback",
}
PRESS_ALIASES = {
    "account.sign_in": "press_tr.api.auth.get_login_url",
    "account.sign_in_complete": "press_tr.api.auth.keycloak_callback",
    "account.delete": "press_tr.api.account.request_deletion",
    "account.recover": "press_tr.api.account.request_recovery",
}
# Server-to-server calls on the Press edge. No browser calls them, so they keep their address.
SERVER_TO_SERVER = {
    "/api/method/press_tr.api.keycloak_backchannel_logout",
    "/api/method/press_tr.api.billing.iyzico_webhook",
}
# Old realm addresses kept only while existing clients move to the neutral names (AJA-5417).
MOVE_ADDRESSES = {
    "/api/method/platform_core.api.auth.keycloak_callback",
    "/api/method/platform_core.api.auth.start_login?switch_account=1",
    "/api/method/press_tr.api.auth.keycloak_callback",
}
SIGN_IN_FILES = {"/sign-in/style.css", "/sign-in/script.js"}
SIGN_IN_FONTS = {"/sign-in/fonts/outfit-latin.woff2", "/sign-in/fonts/outfit-latin-ext.woff2"}


def forbidden(text: str) -> list[str]:
    """The families and app folder names found in the text. An empty list means the text is neutral."""
    found = list(check_pr_text.scan_text(text, FAMILIES))
    found.extend(folder for folder in APP_FOLDERS if folder in text)
    return found


def literal(path: Path, name: str):
    """The literal value of the top-level assignment `name = ...` in a Python file."""
    for statement in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in statement.targets
        ):
            return ast.literal_eval(statement.value)
    raise AssertionError(f"{path.relative_to(BACKEND)} has no literal {name}")


def press_customer_paths() -> set[str]:
    block = re.search(r"@press_customer \{\n(.*?)\n\t\}", CADDY.read_text(encoding="utf-8"), re.S)
    if block is None:
        raise AssertionError("site.caddy.template has no @press_customer matcher")
    paths = set()
    for line in block.group(1).splitlines():
        words = line.split()
        if words[:1] == ["path"]:
            paths.update(words[1:])
    return paths


def realm_clients() -> dict[str, dict]:
    realm = json.loads(REALM.read_text(encoding="utf-8"))
    return {client["clientId"]: client for client in realm["clients"]}


class ForbiddenTermSelfTests(unittest.TestCase):
    """The check must see the old names, or every test below would pass on any text."""

    def test_old_addresses_are_found(self):
        self.assertTrue(forbidden("/api/method/platform_core.api.auth.keycloak_callback"))
        self.assertTrue(forbidden("/assets/platform_core/identity/login.css"))
        self.assertTrue(forbidden("/api/method/press_tr.api.account.request_deletion"))

    def test_neutral_addresses_pass(self):
        for alias in (*TENANT_ALIASES, *PRESS_ALIASES):
            with self.subTest(alias=alias):
                self.assertEqual(forbidden(f"/api/method/{alias}"), [])
        for path in SIGN_IN_FILES:
            with self.subTest(path=path):
                self.assertEqual(forbidden(path), [])


class PublicAliasTests(unittest.TestCase):
    def test_tenant_hooks_route_the_public_names(self):
        overrides = literal(PLATFORM / "hooks.py", "override_whitelisted_methods")
        for alias, method in TENANT_ALIASES.items():
            with self.subTest(alias=alias):
                self.assertEqual(overrides.get(alias), method)

    def test_press_route_list_names_the_same_pairs(self):
        policy = PRESS / "press_identity/request_policy.py"
        tree = ast.parse(policy.read_text(encoding="utf-8"))
        constants = {}
        for statement in tree.body:
            if isinstance(statement, ast.Assign) and isinstance(statement.targets[0], ast.Name):
                name = statement.targets[0].id
                if name in ("ACCOUNT_METHOD", "GUEST_METHODS", "PUBLIC_NAMES"):
                    source = ast.unparse(statement.value).replace("ACCOUNT_METHOD", repr(constants.get("ACCOUNT_METHOD")))
                    constants[name] = ast.literal_eval(source)
        self.assertEqual(constants["PUBLIC_NAMES"], PRESS_ALIASES)
        allowed = {*constants["GUEST_METHODS"], constants["ACCOUNT_METHOD"]}
        self.assertLessEqual(set(PRESS_ALIASES.values()), allowed)

    def test_press_hooks_route_the_public_names(self):
        overrides = literal(PRESS / "hooks.py", "override_whitelisted_methods")
        for alias, method in PRESS_ALIASES.items():
            with self.subTest(alias=alias):
                self.assertEqual(overrides.get(alias), method)


class TenantAddressTests(unittest.TestCase):
    def test_sign_in_return_path_is_neutral(self):
        path = literal(PLATFORM / "identity/helpers.py", "CALLBACK_PATH")
        self.assertEqual(path, "/api/method/sign_in.complete")

    def test_sign_in_start_paths_are_neutral(self):
        self.assertEqual(literal(PLATFORM / "www/login.py", "START_PATH"), "/api/method/sign_in.start")
        self.assertEqual(literal(PLATFORM / "identity/helpers.py", "START_LOGIN_PATH"), "/api/method/sign_in.start")
        helpers = (PLATFORM / "identity/helpers.py").read_text(encoding="utf-8")
        self.assertIn('SWITCH_ACCOUNT_PATH = START_LOGIN_PATH + "?switch_account=1"', helpers)

    def test_no_identity_module_builds_an_internal_sign_in_address(self):
        for path in sorted((PLATFORM / "identity").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotIn('"/api/method/platform_core.api.auth.', text)

    def test_login_pages_load_files_from_neutral_paths(self):
        # The account-missing page is the error page of the sign-in return. It uses the same files.
        for name in ("login.html", "tenant_account_missing.html"):
            page = (PLATFORM / "www" / name).read_text(encoding="utf-8")
            files = set(re.findall(r'(?:href|src)="(/[^"]*)"', page))
            with self.subTest(page=name):
                self.assertEqual(files, SIGN_IN_FILES)

    def test_login_style_loads_fonts_from_neutral_paths(self):
        style = (PLATFORM / "public/identity/login.css").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r'url\("([^"]*)"\)', style)), SIGN_IN_FONTS)

    def test_page_renderer_serves_the_sign_in_files(self):
        hooks = literal(PLATFORM / "hooks.py", "page_renderer")
        self.assertIn("platform_core.identity.sign_in_files.SignInFiles", hooks)
        files = literal(PLATFORM / "identity/sign_in_files.py", "FILES")
        self.assertEqual({"/" + route for route in files}, SIGN_IN_FILES | SIGN_IN_FONTS)
        for route, source in files.items():
            with self.subTest(route=route):
                self.assertTrue((PLATFORM / source).is_file(), source)


class PressAddressTests(unittest.TestCase):
    def test_sign_in_return_path_is_neutral(self):
        source = (PRESS / "press_identity/oidc.py").read_text(encoding="utf-8")
        self.assertIn('"/api/method/account.sign_in_complete"', source)
        self.assertNotIn("press_tr.api.auth.keycloak_callback", source)

    def test_account_deletion_form_posts_to_the_neutral_path(self):
        page = (PRESS / "www/account-deletion.html").read_text(encoding="utf-8")
        actions = re.findall(r'action="([^"]*)"', page)
        self.assertEqual(actions, ["/api/method/account.delete"])

    def test_customer_edge_paths_are_neutral(self):
        paths = press_customer_paths()
        for alias in PRESS_ALIASES:
            with self.subTest(alias=alias):
                self.assertIn(f"/api/method/{alias}", paths)
        for path in sorted(paths - SERVER_TO_SERVER):
            with self.subTest(path=path):
                self.assertEqual(forbidden(path), [])

    def test_only_the_named_server_calls_keep_their_address(self):
        paths = press_customer_paths()
        self.assertLessEqual(SERVER_TO_SERVER, paths)
        for method in PRESS_ALIASES.values():
            with self.subTest(method=method):
                self.assertNotIn(f"/api/method/{method}", paths)


class ContractTests(unittest.TestCase):
    """`x-frappe-original` names the address a client calls for the operation's method."""

    def test_press_contract_names_the_public_paths(self):
        contract = (BACKEND / "contracts/press_tr.openapi.yaml").read_text(encoding="utf-8")
        for alias, method in PRESS_ALIASES.items():
            with self.subTest(alias=alias):
                block = contract.split(f"  /api/method/{method}:\n", 1)[1].split("\n  /", 1)[0]
                self.assertIn(f"x-frappe-original: [{alias}]\n", block)


    def test_tenant_contract_names_the_public_paths(self):
        contract = (BACKEND / "contracts/platform_core-identity.openapi.yaml").read_text(encoding="utf-8")
        for alias, method in TENANT_ALIASES.items():
            with self.subTest(alias=alias):
                block = contract.split(f"  /{method}:\n", 1)[1].split("\n  /", 1)[0]
                self.assertIn(f"x-frappe-original: [{alias}]\n", block)


class RealmAddressTests(unittest.TestCase):
    """The realm lists the neutral address first. The old address stays only for the move.

    An existing client still holds the old address. The deploy keeps that realm, and
    `create-tenant-client.py --update-redirects` adds only what the template has and a client lacks.
    So the template keeps the old address too, until every client has the neutral one. The browser
    never sees the old address, because the app sends only the neutral one.
    """

    def test_browser_return_addresses_are_neutral_or_kept_for_the_move(self):
        clients = realm_clients()
        for client_id in ("site-tenant1", "site-ops", "press"):
            client = clients[client_id]
            addresses = list(client.get("redirectUris") or [])
            addresses += (client.get("attributes", {}).get("post.logout.redirect.uris") or "").split("##")
            for address in filter(None, addresses):
                path = address.split("}", 1)[-1]
                with self.subTest(client=client_id, address=address):
                    if forbidden(path):
                        self.assertIn(path, MOVE_ADDRESSES)

    def test_tenant_and_press_return_to_their_public_names_first(self):
        clients = realm_clients()
        expected = {
            "site-tenant1": "${ATONOTA_SITE_TENANT1_URL}/api/method/sign_in.complete",
            "site-ops": "${ATONOTA_SITE_OPS_URL}/api/method/sign_in.complete",
            "press": "${ATONOTA_PRESS_URL}/api/method/account.sign_in_complete",
        }
        for client_id, address in expected.items():
            with self.subTest(client=client_id):
                self.assertEqual(clients[client_id]["redirectUris"][0], address)

    def test_switch_account_address_is_neutral_first(self):
        logout = realm_clients()["site-tenant1"]["attributes"]["post.logout.redirect.uris"].split("##")
        neutral = "${ATONOTA_SITE_TENANT1_URL}/api/method/sign_in.start?switch_account=1"
        old = "${ATONOTA_SITE_TENANT1_URL}/api/method/platform_core.api.auth.start_login?switch_account=1"
        self.assertLess(logout.index(neutral), logout.index(old))


if __name__ == "__main__":
    unittest.main()
