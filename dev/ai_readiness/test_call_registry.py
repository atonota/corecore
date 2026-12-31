"""G-126: the existing OpenAPI registry must stop undocumented custom calls."""

import ast
import json
import re
import unittest
from pathlib import Path

import test_gate as fixtures
from contracts import (
    DOCUMENT_METHODS,
    HTTP_METHODS,
    ContractError,
    method_path,
    operation_targets,
    yaml_entries,
    yaml_method_names,
    yaml_text,
)
from gate import frappe_names, is_whitelist

BACKEND = Path(__file__).resolve().parents[2]
# Frappe lets these guests in; the handler itself checks a token scheme listed in the contract.
TOKEN_CHECKED_GUEST_CALLS = {"platform_core.api.ai.mcp": "The MCP handler verifies the mcpOAuth token itself."}


def allows_guest(decorator):
    """True unless the whitelist decorator provably keeps guests out; an unreadable flag counts as open."""
    if not isinstance(decorator, ast.Call):
        return False
    if any(isinstance(argument, ast.Starred) for argument in decorator.args) or any(
        keyword.arg is None for keyword in decorator.keywords
    ):
        return True
    flag = next(
        (keyword.value for keyword in decorator.keywords if keyword.arg == "allow_guest"),
        decorator.args[0] if decorator.args else None,
    )
    if flag is None:
        return False
    return bool(flag.value) if isinstance(flag, ast.Constant) else True


def guest_functions(apps):
    """Dotted names of production functions whose whitelist decorator lets guests in.

    Frappe resolves an RPC name to a module attribute. A nested guest function is therefore named
    by the module-level call that exports it; a guest function with no such name stops the scan.
    """
    names = set()
    for path in sorted(apps.glob("*/*/**/*.py")):
        relative = path.relative_to(apps)
        if path.name.startswith("test_") or "tests" in relative.parts:
            continue
        parts = list(relative.relative_to(relative.parts[0]).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        modules, decorators, _ = frappe_names(tree)

        def open_to_guests(node):
            return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                is_whitelist(decorator, modules | {"frappe"}, decorators) and allows_guest(decorator)
                for decorator in node.decorator_list
            )

        for statement in tree.body:
            if open_to_guests(statement):
                names.add(".".join([*parts, statement.name]))
            hidden = [node for node in ast.walk(statement) if node is not statement and open_to_guests(node)]
            if not hidden:
                continue
            exports = [
                target.id
                for assignment in tree.body
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
                and isinstance(assignment, ast.Assign)
                and isinstance(assignment.value, ast.Call)
                and isinstance(assignment.value.func, ast.Name)
                and assignment.value.func.id == statement.name
                for target in assignment.targets
                if isinstance(target, ast.Name)
            ]
            if not exports:
                raise ValueError(
                    f"{path.relative_to(apps)}:{hidden[0].lineno}: guest function {hidden[0].name} has no module-level name."
                )
            names.update(".".join([*parts, export]) for export in exports)
    return names


def contract_app(path):
    return path.name.removesuffix(".openapi.yaml").removesuffix(".openapi.json").split("-")[0]


def yaml_lines(source):
    return [
        (number, line.rstrip())
        for number, line in enumerate(source.splitlines(), 1)
        if line.strip() and not line.lstrip().startswith("#") and line not in {"---", "..."}
    ]


def contract_version(path):
    source = path.read_text(encoding="utf-8")
    if source.lstrip().startswith("{"):
        return str(json.loads(source).get("info", {}).get("version", "")).strip()
    # Only the direct info.version field counts; a deeper version key belongs to another object.
    for key, _text, _line, children in yaml_entries(yaml_lines(source)):
        if key != "info":
            continue
        for field, text, _line, _children in yaml_entries(children):
            if field == "version":
                version = re.split(r"(?:^|\s)#", text, maxsplit=1)[0].strip().strip("'\"")
                return "" if version.lower() in {"null", "~"} else version
    return ""


# The gate reads calls only from "paths"; a file without "openapi" or "paths" holds no calls.
API_CONTRACT_KEYS = {"openapi", "paths"}


def declares_calls(path):
    """True unless the file is provably a data schema; an unexpected JSON shape counts as a contract."""
    source = path.read_text(encoding="utf-8")
    if source.lstrip().startswith(("{", "[")):
        document = json.loads(source)
        return not isinstance(document, dict) or bool(API_CONTRACT_KEYS & document.keys())
    return any(key in API_CONTRACT_KEYS for key, *_ in yaml_entries(yaml_lines(source)))


def contract_paths(directory):
    return sorted(
        path for path in directory.iterdir() if path.suffix in {".yaml", ".yml", ".json"} and declares_calls(path)
    )


def valid_security(security):
    return isinstance(security, list) and all(
        isinstance(requirement, dict)
        and bool(requirement)
        and all(
            isinstance(name, str)
            and bool(name.strip())
            and isinstance(scopes, list)
            and all(isinstance(scope, str) for scope in scopes)
            for name, scopes in requirement.items()
        )
        for requirement in security
    )


def yaml_security(inline_text, children):
    if inline_text == "[]" and not children:
        return True
    if inline_text:
        # The existing contracts use this one-scheme flow form; fail closed for unsupported forms.
        return bool(re.fullmatch(r"\[\{[A-Za-z][\w-]*: \[\]\}\]", inline_text)) and not children
    return bool(children) and children[0][1].lstrip().startswith("- ") and all(
        re.fullmatch(r"(?:-\s+)?[A-Za-z][\w-]*:\s*\[\]", text.strip()) for _, text in children
    )


def documented_error(response):
    if not isinstance(response, dict):
        return False
    return any(isinstance(response.get(key), str) and response[key].strip() for key in ("description", "$ref"))


def yaml_error(inline_text, children, line=1):
    if inline_text:
        # Inline response references are common in the mobile contract.
        if re.search(r"\$ref:\s*['\"]#/components/responses/[^'\"]+['\"]", inline_text):
            return True
        # The AI contract writes one-line flow maps; null, boolean and number are not a description.
        match = re.fullmatch(r"\{description:\s*(.*)\}", inline_text.strip())
        if not match:
            return False
        try:
            return yaml_text(match.group(1).strip(), [], line)
        except ContractError:
            return False
    return any(
        key in {"description", "$ref"} and yaml_text(text, nested, line)
        for key, text, line, nested in yaml_entries(children)
    )


class CallRegistryTests(unittest.TestCase):
    def test_every_rpc_contract_has_an_owner_and_status(self):
        source = (BACKEND / "docs/contracts.md").read_text(encoding="utf-8")
        rows = {
            path: (owner.strip(), status.strip())
            for path, owner, status in re.findall(
                r"^\| `contracts/([^`]+)` \| ([^|]+) \| ([^|]+) \|$", source, re.MULTILINE
            )
        }
        for path in contract_paths(BACKEND / "contracts"):
            with self.subTest(contract=path.name):
                self.assertIn(path.name, rows, "Every custom call inherits its contract owner and status")
                owner, status = rows[path.name]
                self.assertTrue(owner)
                self.assertIn(status, {"Etkin", "Dağıtımda yok"})

    def test_each_custom_call_records_authorization_and_errors(self):
        for path in contract_paths(BACKEND / "contracts"):
            for name, method, has_security, errors, _open in self.policy_entries(path):
                if name.startswith("frappe."):
                    continue
                with self.subTest(contract=path.name, call=name, method=method):
                    self.assertTrue(has_security, "Declare security locally or inherit it from the contract")
                    self.assertTrue(errors, "Record at least one error response for the custom call")
                    self.assertTrue(all(errors), "Every declared error needs a description or response reference")

    def test_registry_rejects_empty_policy_and_error_metadata(self):
        for invalid_security in (None, {}, "", [None], [{}], [{"session": None}]):
            with self.subTest(security=invalid_security):
                self.assertFalse(valid_security(invalid_security))
        self.assertTrue(valid_security([]))
        self.assertTrue(valid_security([{"session": []}]))
        for invalid_inline_security in ("", "null", "{}", "[{}]", "false"):
            with self.subTest(yaml_security=invalid_inline_security):
                self.assertFalse(yaml_security(invalid_inline_security, []))
        for undocumented_error in (None, {}, {"description": ""}, {"$ref": ""}):
            with self.subTest(error=undocumented_error):
                self.assertFalse(documented_error(undocumented_error))
        self.assertFalse(yaml_error("{}", []))
        self.assertFalse(yaml_error("", []))
        self.assertFalse(yaml_error("", [(1, 'description: ""')]))
        for invalid_inline_error in (
            '{description: ""}',
            "{description: ''}",
            "{description: }",
            "{description: ~}",
            "{description: null}",
            "{description: Null}",
            "{description: true}",
            "{description: 404}",
            "{summary: Missing}",
        ):
            with self.subTest(yaml_error=invalid_inline_error):
                self.assertFalse(yaml_error(invalid_inline_error, []))
        self.assertTrue(yaml_error("{description: Unknown method or unknown tool.}", []))
        self.assertTrue(yaml_error('{description: "The proposal does not exist."}', []))

    def test_registry_includes_every_contract_extension_accepted_by_the_gate(self):
        case = self.fixture()
        for name in ("one.json", "two.yml", "three.yaml", "ignored.md"):
            case.write(f"contracts/{name}", '{"openapi": "3.1.0", "paths": {}}')
        self.assertEqual(
            [path.name for path in contract_paths(case.root / "contracts")],
            ["one.json", "three.yaml", "two.yml"],
        )

    def test_registry_skips_data_schemas_but_keeps_any_file_with_calls(self):
        case = self.fixture()
        case.write("contracts/locales.json", '{"version": 1, "open_languages": ["en", "tr"]}')
        case.write("contracts/terms.schema.json", '{"$schema": "https://json-schema.org/draft/2020-12/schema"}')
        case.write("contracts/data.yaml", "version: 1\nitems: []\n")
        case.write("contracts/paths-only.json", '{"paths": {}}')
        case.write("contracts/paths-only.yaml", "paths: {}\n")
        case.write("contracts/openapi-only.yaml", "openapi: 3.1.0\n")
        case.write("contracts/list.json", "[]")
        self.assertEqual(
            [path.name for path in contract_paths(case.root / "contracts")],
            ["list.json", "openapi-only.yaml", "paths-only.json", "paths-only.yaml"],
        )

    def test_contract_version_reads_only_the_direct_info_field(self):
        case = self.fixture()
        case.write(
            "contracts/nested.openapi.yaml",
            "openapi: 3.1.0\ninfo:\n  title: Sample\n  contact:\n    version: 9.9.9\npaths: {}\n",
        )
        case.write(
            "contracts/direct.openapi.yaml",
            "openapi: 3.1.0\ninfo:\n  title: Sample\n  contact:\n    name: Owner\n  version: '1.2.0'\npaths: {}\n",
        )
        case.write("contracts/null.openapi.yaml", "openapi: 3.1.0\ninfo:\n  title: Sample\n  version: ~\npaths: {}\n")
        self.assertEqual(contract_version(case.root / "contracts/nested.openapi.yaml"), "")
        self.assertEqual(contract_version(case.root / "contracts/direct.openapi.yaml"), "1.2.0")
        self.assertEqual(contract_version(case.root / "contracts/null.openapi.yaml"), "")

    def test_contract_table_lists_each_contract_exactly_once(self):
        source = (BACKEND / "docs/contracts.md").read_text(encoding="utf-8")
        listed = re.findall(r"^\| `contracts/([^`]+)` \|", source, re.MULTILINE)
        files = [path.name for path in contract_paths(BACKEND / "contracts")]
        self.assertEqual(sorted(listed), files, "Each contract file appears in the owner table exactly once")

    def test_every_contract_has_a_version(self):
        for path in contract_paths(BACKEND / "contracts"):
            with self.subTest(contract=path.name):
                self.assertTrue(contract_version(path), "info.version records the contract version")

    def test_call_namespace_matches_the_contract_app(self):
        for path in contract_paths(BACKEND / "contracts"):
            for name, method, *_ in self.policy_entries(path):
                if name.startswith("frappe."):
                    continue
                with self.subTest(contract=path.name, call=name, method=method):
                    self.assertEqual(name.split(".")[0], contract_app(path))

    def test_guest_flag_and_empty_security_match_in_both_directions(self):
        guests = guest_functions(BACKEND / "apps")
        open_calls, listed = set(), set()
        for path in contract_paths(BACKEND / "contracts"):
            for name, _method, _has, _errors, is_open in self.policy_entries(path):
                listed.add(name)
                if is_open:
                    open_calls.add(name)
        self.assertTrue(guests, "The scan must find the known guest calls")
        for name in sorted((guests & listed) - set(TOKEN_CHECKED_GUEST_CALLS)):
            with self.subTest(guest_without_open_security=name):
                self.assertIn(name, open_calls, "allow_guest=True needs security: [] in the contract")
        for name in sorted(open_calls - guests):
            with self.subTest(open_security_without_guest=name):
                self.fail(f"{name} has security: [] but its function is not allow_guest=True")
        for name in TOKEN_CHECKED_GUEST_CALLS:
            with self.subTest(token_checked=name):
                self.assertIn(name, guests)
                self.assertNotIn(name, open_calls)

    def test_guest_scan_reads_decorator_flags(self):
        case = self.fixture()
        case.write(
            f"{fixtures.APP}/api.py",
            "import frappe\n\n@frappe.whitelist(allow_guest=True)\ndef open_call():\n    return {}\n\n"
            "@frappe.whitelist(allow_guest=False)\ndef closed_call():\n    return {}\n",
        )
        case.write(f"{fixtures.APP}/test_api.py", "import frappe\n\n@frappe.whitelist(allow_guest=True)\ndef ignored():\n    pass\n")
        self.assertEqual(guest_functions(case.root / "apps"), {f"{fixtures.APP.split('/')[-1]}.api.open_call"})

    def test_guest_scan_reads_truthy_positional_and_aliased_flags(self):
        case = self.fixture()
        case.write(
            f"{fixtures.APP}/api.py",
            "import frappe\nfrom frappe import whitelist as expose\n\n"
            "@frappe.whitelist(allow_guest=1)\ndef numeric_call():\n    return {}\n\n"
            "@frappe.whitelist(True)\ndef positional_call():\n    return {}\n\n"
            "@expose(allow_guest=True)\ndef aliased_call():\n    return {}\n\n"
            "@frappe.whitelist(allow_guest=GUESTS)\ndef unreadable_call():\n    return {}\n\n"
            "@frappe.whitelist(**SETTINGS)\ndef unpacked_call():\n    return {}\n\n"
            "@frappe.whitelist(allow_guest=0)\ndef closed_numeric_call():\n    return {}\n\n"
            "@frappe.whitelist()\ndef default_call():\n    return {}\n\n"
            "@frappe.whitelist\ndef bare_call():\n    return {}\n\n"
            "@other.whitelist(allow_guest=True)\ndef foreign_call():\n    return {}\n",
        )
        app = fixtures.APP.split("/")[-1]
        self.assertEqual(
            guest_functions(case.root / "apps"),
            {
                f"{app}.api.{name}"
                for name in ("numeric_call", "positional_call", "aliased_call", "unreadable_call", "unpacked_call")
            },
        )

    def test_guest_scan_names_a_nested_function_by_its_module_export(self):
        case = self.fixture()
        case.write(
            f"{fixtures.APP}/api.py",
            "import frappe\n\n"
            "def build():\n"
            "    @frappe.whitelist(allow_guest=True)\n    def inner():\n        return {}\n\n"
            "    return inner\n\n"
            "exported_call = build()\n",
        )
        self.assertEqual(guest_functions(case.root / "apps"), {f"{fixtures.APP.split('/')[-1]}.api.exported_call"})

    def test_guest_scan_stops_at_a_guest_function_without_a_callable_name(self):
        sources = {
            "nested": "def build():\n    @frappe.whitelist(allow_guest=True)\n    def inner():\n        return {}\n    return inner\n",
            "method": "class Card:\n    @frappe.whitelist(allow_guest=True)\n    def read(self):\n        return {}\n",
        }
        for kind, source in sources.items():
            with self.subTest(kind=kind):
                case = self.fixture()
                case.write(f"{fixtures.APP}/api.py", "import frappe\n\n" + source)
                with self.assertRaisesRegex(ValueError, r"api\.py:\d+"):
                    guest_functions(case.root / "apps")

    def test_guest_scan_ignores_a_tests_folder_above_the_repository(self):
        case = self.fixture()
        case.write(
            f"tests/{fixtures.APP}/api.py",
            "import frappe\n\n@frappe.whitelist(allow_guest=True)\ndef open_call():\n    return {}\n",
        )
        case.write(
            f"tests/{fixtures.APP}/tests/api.py",
            "import frappe\n\n@frappe.whitelist(allow_guest=True)\ndef ignored():\n    return {}\n",
        )
        self.assertEqual(
            guest_functions(case.root / "tests/apps"), {f"{fixtures.APP.split('/')[-1]}.api.open_call"}
        )

    @staticmethod
    def policy_entries(path):
        source = path.read_text(encoding="utf-8")
        if source.lstrip().startswith("{"):
            document = json.loads(source)
            for route, methods in document["paths"].items():
                name = method_path(route, 1)
                if not name:
                    continue
                for method, operation in methods.items():
                    if method in HTTP_METHODS:
                        policy = (
                            method,
                            valid_security(operation.get("security", document.get("security"))),
                            [
                                documented_error(response)
                                for code, response in operation.get("responses", {}).items()
                                if str(code).startswith(("4", "5"))
                            ],
                            operation.get("security", document.get("security")) == [],
                        )
                        for target in operation_targets(name, method, operation.get(DOCUMENT_METHODS), 1):
                            yield target, *policy
            return
        document = {
            key: (inline_text, line, children) for key, inline_text, line, children in yaml_entries(yaml_lines(source))
        }
        for route, _value, line, methods in yaml_entries(document["paths"][2]):
            name = method_path(route, line)
            if not name:
                continue
            for method, _value, _line, properties in yaml_entries(methods):
                if method not in HTTP_METHODS:
                    continue
                fields = {key: (inline_text, line, children) for key, inline_text, line, children in yaml_entries(properties)}
                security = fields.get("security", document.get("security", ("null", 1, [])))
                policy = (
                    method,
                    yaml_security(security[0], security[2]),
                    [
                        yaml_error(inline_text, children, error_line)
                        for code, inline_text, error_line, children in yaml_entries(
                            fields.get("responses", ("", 1, []))[2]
                        )
                        if code.startswith(("4", "5"))
                    ],
                    security[0] == "[]" and not security[2],
                )
                declarations = None
                if DOCUMENT_METHODS in fields:
                    names, field_line, children = fields[DOCUMENT_METHODS]
                    declarations = yaml_method_names(names, children, field_line, require_list=True)
                for target in operation_targets(name, method, declarations, line):
                    yield target, *policy

    def fixture(self):
        case = fixtures.GateTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.write(
            f"{fixtures.APP}/api.py",
            'import frappe\n\n@frappe.whitelist(methods=["POST"])\ndef run():\n    return {}\n',
        )
        return case

    def test_unregistered_custom_call_fails_the_public_gate(self):
        case = self.fixture()
        gate_run = case.run_gate("--json")
        self.assertEqual(gate_run.returncode, 1, gate_run.stderr)
        findings = json.loads(gate_run.stdout)["findings"]
        self.assertTrue(
            any(
                finding["rule"] == "endpoint"
                and finding["message"] == "Missing OpenAPI operation for sample_app.api.run."
                for finding in findings
            ),
            findings,
        )
        case.write_contract()
        accepted = case.run_gate("--json")
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertEqual(json.loads(accepted.stdout)["findings"], [])

    def test_contract_for_a_different_call_does_not_register_the_missing_call(self):
        case = self.fixture()
        case.write_contract(function="different_call")
        gate_run = case.run_gate("--json")
        self.assertEqual(gate_run.returncode, 1, gate_run.stderr)
        messages = {finding["message"] for finding in json.loads(gate_run.stdout)["findings"]}
        self.assertIn("Missing OpenAPI operation for sample_app.api.run.", messages)
        self.assertIn("No whitelisted function for sample_app.api.different_call.", messages)


if __name__ == "__main__":
    unittest.main()
