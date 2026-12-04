"""Check that platform_core tests do not delete request state that frappe.init sets.

`patch.object(frappe.local, name, value, create=True)` deletes the attribute when the patch ends,
even when it existed before. frappe.local keeps its values outside `__dict__`, so mock cannot see
the old value and does not put it back. Later tests in the same run lose the attribute.

In the full run 20 idempotency tests failed with `AttributeError: response_headers` (AJA-7149).
Later the measurement tests failed with `RuntimeError: object is not bound`, because a test had
deleted `frappe.local.flags`. Patch the attributes below without `create=True`.
"""

from pathlib import Path
import ast
import unittest


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps/platform_core/platform_core"

# Attributes that frappe.init and frappe.connect set (Frappe v16, apps/frappe/frappe/__init__.py).
INIT_ATTRIBUTES = frozenset(
    {
        "all_apps",
        "app_modules",
        "cache",
        "conf",
        "db",
        "debug_log",
        "dev_server",
        "error_log",
        "flags",
        "form_dict",
        "initialised",
        "jenv_restricted",
        "jenv_unrestricted",
        "jloader",
        "lang",
        "locked_documents",
        "message_log",
        "module_app",
        "new_doc_templates",
        "preload_assets",
        "qb",
        "request_cache",
        "request_ip",
        "response",
        "response_headers",
        "role_permissions",
        "session",
        "site",
        "site_name",
        "site_path",
        "sites_path",
        "task_id",
        "test_objects",
        "user",
        "user_perms",
        "valid_columns",
    }
)


def is_frappe_local(node):
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "local"
        and isinstance(node.value, ast.Name)
        and node.value.id == "frappe"
    )


def is_patch_object(node):
    """True for `patch.object(...)` and `mock.patch.object(...)`."""
    function = node.func
    if not (isinstance(function, ast.Attribute) and function.attr == "object"):
        return False
    owner = function.value
    if isinstance(owner, ast.Name):
        return owner.id == "patch"
    return isinstance(owner, ast.Attribute) and owner.attr == "patch"


def deleting_patches(source):
    """Return (line, attribute) for each patch that would delete an attribute frappe.init sets."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and is_patch_object(node) and len(node.args) >= 2):
            continue
        target, name = node.args[0], node.args[1]
        if not (is_frappe_local(target) and isinstance(name, ast.Constant)):
            continue
        creates = any(
            keyword.arg == "create" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True
            for keyword in node.keywords
        )
        if creates and name.value in INIT_ATTRIBUTES:
            found.append((node.lineno, name.value))
    return found


def offenders():
    found = []
    for path in sorted(APP.rglob("test_*.py")):
        for number, name in deleting_patches(path.read_text(encoding="utf-8")):
            found.append(f"{path.relative_to(ROOT)}:{number} {name}")
    return found


class FrappeLocalPatchTest(unittest.TestCase):
    def test_init_attributes_are_patched_without_create(self):
        self.assertEqual(offenders(), [])

    def test_finds_the_deleting_form(self):
        source = 'with patch.object(frappe.local, "response_headers", {}, create=True):\n\tpass\n'
        self.assertEqual(deleting_patches(source), [(1, "response_headers")])

    def test_finds_a_call_that_spans_lines(self):
        source = (
            "with mock.patch.object(\n"
            '\tfrappe.local, "flags", frappe._dict(), create=True\n'
            "):\n"
            "\tpass\n"
        )
        self.assertEqual(deleting_patches(source), [(1, "flags")])

    def test_allows_patches_that_put_the_value_back(self):
        source = (
            'patch.object(frappe.local, "flags", frappe._dict())\n'
            'patch.object(frappe.local, "request", object(), create=True)\n'
        )
        self.assertEqual(deleting_patches(source), [])

    def test_flags_and_db_are_init_attributes(self):
        self.assertTrue({"flags", "db", "session", "site", "response"} <= INIT_ATTRIBUTES)


if __name__ == "__main__":
    unittest.main()
