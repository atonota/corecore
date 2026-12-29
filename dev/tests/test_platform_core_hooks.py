"""G-56: platform_core is the single home of tenant-side code (AJA-6870).

The requirement names ten hook points in `hooks.py` and forbids fixtures that carry a secret.
This test reads `hooks.py`, the DocType files and the fixture files as text, so it runs without
Frappe or a site. The Frappe tests of each hook stay in the app.
"""

import ast
import json
import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
PACKAGE = APP / "platform_core"
HOOKS = PACKAGE / "hooks.py"
FIXTURES = PACKAGE / "fixtures"

# The hook points that requirement G-56 lists, in the same order.
REQUIRED_HOOKS = (
    "setup_wizard_complete",
    "after_install",
    "after_migrate",
    "before_request",
    "on_logout",
    "on_session_creation",
    "auth_hooks",
    "permission_query_conditions",
    "has_permission",
    "user_data_fields",
)

# Fixture DocTypes that hold credentials. Frappe would write their secrets into the repository.
SECRET_DOCTYPES = frozenset(
    (
        "User",
        "OAuth Client",
        "OAuth Bearer Token",
        "OAuth Authorization Code",
        "Social Login Key",
        "Email Account",
        "LDAP Settings",
        "Connected App",
        "Token Cache",
        "Integration Request",
        "PLT AI Account",
        "PLT AI API",
    )
)
SECRET_KEY = re.compile(r"(secret|password|passwd|token|api_?key|private_?key|credential)", re.I)
SECRET_VALUE = re.compile(
    r"(-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{20,}|\bsk-[A-Za-z0-9_-]{20,}"
    r"|\bAKIA[0-9A-Z]{16}\b|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.)"
)


def hooks():
    values = {}
    for node in ast.parse(HOOKS.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values[target.id] = ast.literal_eval(node.value)
    return values


def dotted_paths(hook_value):
    if isinstance(hook_value, str):
        yield hook_value
    elif isinstance(hook_value, dict):
        for entry in hook_value.values():
            yield from dotted_paths(entry)
    elif isinstance(hook_value, list | tuple):
        for entry in hook_value:
            yield from dotted_paths(entry)


def module_definitions(dotted):
    """The functions and classes of the module that a dotted path names, by name."""
    module, _, name = dotted.rpartition(".")
    parts = module.split(".")
    if parts[0] != "platform_core":
        return None, name
    base = PACKAGE.joinpath(*parts[1:])
    source = base.with_suffix(".py") if base.with_suffix(".py").exists() else base / "__init__.py"
    if not source.exists():
        return {}, name
    tree = ast.parse(source.read_text(encoding="utf-8"))
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef | ast.ClassDef)}, name


def module_functions(dotted):
    definitions, name = module_definitions(dotted)
    return (None if definitions is None else set(definitions)), name


def accepts_positional(function, count):
    """True when the function can be called with exactly this many positional arguments."""
    parameters = function.args
    named = len(parameters.posonlyargs) + len(parameters.args)
    required_keywords = [default for default in parameters.kw_defaults if default is None]
    return (
        named - len(parameters.defaults) <= count
        and (parameters.vararg is not None or count <= named)
        and not required_keywords
    )


def doctype_fields():
    fields = {}
    for path in PACKAGE.glob("**/doctype/*/*.json"):
        definition = json.loads(path.read_text(encoding="utf-8"))
        if definition.get("doctype") == "DocType" and path.stem == path.parent.name:
            fields[definition["name"]] = {field["fieldname"]: field for field in definition.get("fields", [])}
    return fields


def walk(node, key=""):
    if isinstance(node, dict):
        for child_key, child in node.items():
            yield from walk(child, child_key)
    elif isinstance(node, list):
        for child in node:
            yield from walk(child, key)
    else:
        yield key, node


class RequiredHookTests(unittest.TestCase):
    def test_every_g56_hook_point_is_defined(self):
        defined = hooks()
        for name in REQUIRED_HOOKS:
            with self.subTest(hook=name):
                self.assertTrue(name in defined, f"{name} is not defined")
                self.assertTrue(defined[name], f"{name} is empty")

    def test_every_g56_hook_names_an_existing_function(self):
        defined = hooks()
        for name in REQUIRED_HOOKS:
            if name == "user_data_fields":
                continue
            for dotted in dotted_paths(defined.get(name)):
                with self.subTest(hook=name, path=dotted):
                    functions, function = module_functions(dotted)
                    self.assertIsNotNone(functions, f"{dotted} is outside platform_core")
                    self.assertIn(function, functions)

    def test_user_data_fields_name_real_fields(self):
        fields = doctype_fields()
        entries = hooks().get("user_data_fields") or []
        for entry in entries:
            doctype = entry.get("doctype")
            with self.subTest(doctype=doctype):
                self.assertIn(doctype, fields)
                known = fields[doctype]
                self.assertIn(entry.get("filter_by", "owner"), {*known, "owner"})
                redact = entry.get("redact_fields") or []
                clear = entry.get("clear_fields") or []
                for field in [*redact, *clear]:
                    self.assertIn(field, known)
                self.assertLessEqual(set(clear), set(redact))
                for field in clear:
                    self.assertFalse(known[field].get("reqd"), f"{doctype}.{field} is required")

    def test_ai_action_log_network_fields_are_anonymized(self):
        entries = {entry["doctype"]: entry for entry in hooks().get("user_data_fields") or []}
        entry = entries.get("PLT AI Action Log")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.get("filter_by"), "user")
        self.assertEqual(set(entry.get("clear_fields") or ()), {"ip", "client_info"})


class DocumentEventSignatureTests(unittest.TestCase):
    """Frappe calls a rename handler with the document, the method, the old name, the new name and merge.

    The calls are in `frappe/model/rename_doc.py`. Every other event sends the document and the method.
    `Document.hook` leaves the method out for a handler that takes the document only.
    """

    RENAME_EVENTS = ("before_rename", "after_rename")

    def test_every_handler_accepts_the_arguments_of_its_event(self):
        checked = {}
        for doctype, events in hooks()["doc_events"].items():
            for event, handlers in events.items():
                for dotted in dotted_paths(handlers):
                    with self.subTest(doctype=doctype, event=event, handler=dotted):
                        definitions, name = module_definitions(dotted)
                        self.assertIsNotNone(definitions, f"{dotted} is outside platform_core")
                        self.assertIn(name, definitions)
                        definition = definitions[name]
                        if event in self.RENAME_EVENTS:
                            self.assertTrue(accepts_positional(definition, 5), "refuses the rename arguments")
                        else:
                            self.assertTrue(
                                accepts_positional(definition, 2) or accepts_positional(definition, 1)
                            )
                        checked[event] = checked.get(event, 0) + 1
        for event in self.RENAME_EVENTS:
            self.assertGreater(checked.get(event, 0), 0)

    def test_signature_check_catches_a_handler_without_the_rename_arguments(self):
        source = "def short(doc, method=None): ...\ndef full(doc, method=None, *args): ..."
        short, full = ast.parse(source).body
        self.assertFalse(accepts_positional(short, 5))
        self.assertTrue(accepts_positional(full, 5))


class SupportSessionJobTests(unittest.TestCase):
    """CC-P231: a background job that a support session starts keeps that session."""

    def test_requests_mark_jobs_and_the_worker_restores_the_session_first(self):
        values = hooks()
        self.assertIn("platform_core.identity.support_jobs.install", values["before_request"])
        # A hook that runs earlier would still see a normal session of the customer.
        self.assertEqual(
            values["before_job"][0], "platform_core.identity.support_jobs.restore_support_session"
        )


class FixtureSecretTests(unittest.TestCase):
    def test_fixture_hook_names_no_credential_doctype(self):
        local = doctype_fields()
        for entry in hooks().get("fixtures") or []:
            doctype = entry["dt"] if isinstance(entry, dict) else entry
            with self.subTest(doctype=doctype):
                self.assertNotIn(doctype, SECRET_DOCTYPES)
                password_fields = [
                    name for name, field in local.get(doctype, {}).items() if field.get("fieldtype") == "Password"
                ]
                self.assertEqual(password_fields, [])

    def test_fixture_files_carry_no_secret(self):
        files = sorted(FIXTURES.glob("*.json"))
        self.assertTrue(files)
        for path in files:
            for key, leaf in walk(json.loads(path.read_text(encoding="utf-8"))):
                with self.subTest(file=path.name, key=key):
                    if SECRET_KEY.search(key):
                        self.assertIn(leaf, (None, "", 0))
                    if isinstance(leaf, str):
                        self.assertIsNone(SECRET_VALUE.search(leaf))

    def test_secret_check_catches_a_planted_secret(self):
        # The planted values are split so that the repository secret scan does not flag this test.
        header = "-----BEGIN RSA " + "PRIVATE KEY-----"
        secret_key = "client_" + "secret"
        planted = {"name": "x", secret_key: "abc", "note": header}
        hits = [
            key
            for key, leaf in walk(planted)
            if (SECRET_KEY.search(key) and leaf) or (isinstance(leaf, str) and SECRET_VALUE.search(leaf))
        ]
        self.assertEqual(hits, [secret_key, "note"])


if __name__ == "__main__":
    unittest.main()
