# SPDX-License-Identifier: MIT
"""White label B4 (AJA-5417): the addresses a browser sees carry no infrastructure or folder name.

A customer sees the sign-in start, the sign-in return and the files of the sign-in page in the
address bar or in the network log. A search engine can see them too. These addresses must not name
the identity product, the framework or an app folder.

The apps keep their internal method names. `override_whitelisted_methods` gives each browser-facing
method a neutral public name, and the code, the realm and the edge use only that name. A custom page
renderer serves the sign-in page files under a neutral path.

White label B4b (AJA-5545): the two server-to-server notices on the Press edge get neutral names
too. The identity server sends the logout notice, and the payment provider sends the payment
notice. The edge opens no address that names an app folder or a product.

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
    # B4b (AJA-5545): server-to-server notices. The identity server and the payment provider call them.
    "account.signed_out": "press_tr.api.keycloak_backchannel_logout",
    "email.feedback": "press_tr.outbound_email.feedback.receive",
    "billing.payment_notice": "press_tr.api.billing.iyzico_webhook",
    # CC-P357: Paddle's signed payment notice.
    "billing.paddle_notice": "press_tr.api.billing.paddle_webhook",
    # CC-P344: YooKassa's signed payment notice.
    "billing.yookassa_notice": "press_tr.api.billing.yookassa_webhook",
    # G-79 (AJA-5545): the trial pages post here. A new person asks for a trial as a guest, and a
    # signed-in person starts the trial or invites a team member.
    "trial.request": "press_tr.api.trial.request_signup",
    "trial.start": "press_tr.api.trial.start",
    "team.invite": "press_tr.api.team.invite",
    # CC-08: a team admin makes a single-use invitation link, and the invited person uses it.
    "team.create_invitation": "press_tr.api.team.create_invitation",
    "team.accept_invitation": "press_tr.api.team.accept_invitation",
    # CC-32: a team admin lists the invitations and cancels a pending one.
    "team.list_invitations": "press_tr.api.team.list_invitations",
    "team.cancel_invitation": "press_tr.api.team.cancel_invitation",
    # CC-04: the panel opens a company site through a neutral name.
    "site_setup.request": "press_tr.api.site_setup.request_company_site",
    "site_setup.progress": "press_tr.api.site_setup.company_site_progress",
    # CC-P764: the owner of a closed company downloads its site backup.
    "account.closure_backup": "press_tr.press_identity.closure_download.get_backup_links",
    "subscription.stop_renewal": "press_tr.renewal.stop_renewal",
    # CC-P173: a team admin starts a plan payment and reads its status.
    "billing.start_plan_checkout": "press_tr.api.billing.start_plan_checkout",
    "billing.checkout_status": "press_tr.api.billing.get_checkout_status",
    # CC-P212: a team admin downloads the approved e-invoice PDF.
    "billing.invoice_pdf": "press_tr.api.billing.download_e_invoice_pdf",
    # CC-P206: a team admin lists and removes the team's stored cards.
    "billing.list_stored_cards": "press_tr.api.billing.list_stored_cards",
    "billing.delete_stored_card": "press_tr.api.billing.delete_stored_card",
    # CC-P209: a team admin reads the installment terms of a plan.
    "billing.installment_options": "press_tr.api.billing.get_installment_options",
    # CC-P290: a team admin reads the open payment methods of a market.
    "billing.payment_methods": "press_tr.api.billing.list_payment_methods",
    # CW-P40: a team owner lists the open support requests of the own teams.
    "support.list_access": "press_tr.api.support_requests.list_open_requests",
    # CW-P47: the panel band reads the service announcements.
    "service.announcements": "press_tr.api.announcements.list_service_announcements",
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
                if name in ("ACCOUNT_METHOD", "CUSTOMER_METHODS", "GUEST_METHODS", "PUBLIC_NAMES"):
                    source = ast.unparse(statement.value).replace("ACCOUNT_METHOD", repr(constants.get("ACCOUNT_METHOD")))
                    constants[name] = ast.literal_eval(source)
        self.assertEqual(constants["PUBLIC_NAMES"], PRESS_ALIASES)
        allowed = {*constants["GUEST_METHODS"], *constants["CUSTOMER_METHODS"]}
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

    def test_trial_forms_post_to_neutral_paths(self):
        # AJA-5545: the trial pages came after B4. Their forms post to the public names too.
        for page, action in (("index.html", "/api/method/trial.request"), ("baslat.html", "/api/method/trial.start")):
            source = (PRESS / "www/trial" / page).read_text(encoding="utf-8")
            with self.subTest(page=page):
                self.assertEqual(re.findall(r'action="([^"]*)"', source), [action])

    def test_customer_edge_paths_are_neutral(self):
        # B4b (AJA-5545): every path of the list is scanned, the server-to-server notices too.
        paths = press_customer_paths()
        for alias in PRESS_ALIASES:
            with self.subTest(alias=alias):
                self.assertIn(f"/api/method/{alias}", paths)
        for path in sorted(paths):
            with self.subTest(path=path):
                self.assertEqual(forbidden(path), [])

    def test_every_customer_method_path_is_a_public_name(self):
        paths = press_customer_paths()
        methods = {path for path in paths if path.startswith("/api/")}
        self.assertEqual(methods, {f"/api/method/{alias}" for alias in PRESS_ALIASES})
        for method in PRESS_ALIASES.values():
            with self.subTest(method=method):
                self.assertNotIn(f"/api/method/{method}", paths)


def policy_constant(name: str):
    """A tuple or dict constant of the Press request policy, read from the source."""
    tree = ast.parse((PRESS / "press_identity/request_policy.py").read_text(encoding="utf-8"))
    constants = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and isinstance(statement.targets[0], ast.Name):
            target = statement.targets[0].id
            if target in ("ACCOUNT_METHOD", "GUEST_METHODS", "PUBLIC_NAMES"):
                source = ast.unparse(statement.value).replace("ACCOUNT_METHOD", repr(constants.get("ACCOUNT_METHOD")))
                constants[target] = ast.literal_eval(source)
    return constants[name]


def method_decorators(method: str) -> list[str]:
    """The decorators of a press_tr method, as source text."""
    module, _, function = method.rpartition(".")
    relative = module.split(".", 1)[1].replace(".", "/")
    path = PRESS / relative / "__init__.py"
    if not path.is_file():
        path = PRESS / f"{relative}.py"
    for statement in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(statement, ast.FunctionDef) and statement.name == function:
            return [ast.unparse(decorator) for decorator in statement.decorator_list]
    raise AssertionError(f"{method} not found")


class NoticeRuleTests(unittest.TestCase):
    """B4b (AJA-5545): the old rules of the two notices hold on their public names.

    The Press request policy decides by the resolved method, not by the address. The guest list, the
    machine list and the rate limits name the method. The public name resolves to the same method, so
    each rule below applies to it unchanged. The bench test `test_public_names_are_documented_routes`
    (apps/press_tr/tests/test_press_access.py) opens each name in the real `before_request`.
    """

    NOTICES = {
        "account.signed_out",
        "billing.payment_notice",
        "billing.paddle_notice",
        "billing.yookassa_notice",
    }

    def test_each_notice_is_a_guest_method_with_every_api_prefix(self):
        # A guest method opens under every prefix in before_request, as its internal address did.
        names, guests = policy_constant("PUBLIC_NAMES"), policy_constant("GUEST_METHODS")
        for name in self.NOTICES:
            with self.subTest(name=name):
                self.assertIn(names[name], guests)

    def test_each_notice_keeps_its_method_rules(self):
        # The rules sit on the method: POST only and guest access. The payment notice keeps its
        # rate limit under the internal name, so both addresses share one counter.
        names = policy_constant("PUBLIC_NAMES")
        for name in self.NOTICES:
            decorators = method_decorators(names[name])
            with self.subTest(name=name):
                self.assertIn('frappe.whitelist(allow_guest=True, methods=["POST"])'.replace('"', "'"), decorators)
        payment = method_decorators(names["billing.payment_notice"])
        self.assertIn(f"rate_limit_namespace('{names['billing.payment_notice']}')", payment)
        self.assertIn("rate_limit(limit=600, seconds=60)", payment)


class ContractTests(unittest.TestCase):
    """`x-frappe-original` names the address a client calls for the operation's method."""

    def test_press_contract_names_the_public_paths(self):
        # The support endpoints of the Press host have their own contract file.
        contract = "".join(
            (BACKEND / "contracts" / name).read_text(encoding="utf-8")
            for name in ("press_tr.openapi.yaml", "press_tr-support.openapi.yaml")
        )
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

    def test_press_logout_notice_address_is_neutral(self):
        # B4b (AJA-5545): the identity server sends the Press logout notice to the public name.
        attributes = realm_clients()["press"]["attributes"]
        self.assertEqual(
            attributes["backchannel.logout.url"], "${ATONOTA_PRESS_URL}/api/method/account.signed_out"
        )

    def test_switch_account_address_is_neutral_first(self):
        logout = realm_clients()["site-tenant1"]["attributes"]["post.logout.redirect.uris"].split("##")
        neutral = "${ATONOTA_SITE_TENANT1_URL}/api/method/sign_in.start?switch_account=1"
        old = "${ATONOTA_SITE_TENANT1_URL}/api/method/platform_core.api.auth.start_login?switch_account=1"
        self.assertLess(logout.index(neutral), logout.index(old))


if __name__ == "__main__":
    unittest.main()
