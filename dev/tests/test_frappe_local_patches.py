"""Check that platform_core tests do not delete request state that frappe.init sets.

`patch.object(frappe.local, name, value, create=True)` deletes the attribute when the patch ends,
even when it existed before. frappe.init sets `response_headers`, `lang` and `form_dict`, so later
tests in the same run lose them. In the full run 20 idempotency tests failed with
`AttributeError: response_headers` (AJA-7149). Patch these attributes without `create=True`.
"""

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps/platform_core/platform_core"
INIT_ATTRIBUTES = ("response_headers", "lang", "form_dict")
PATCH = re.compile(r"patch\.object\(\s*frappe\.local,\s*\"(?P<name>\w+)\"(?P<rest>[^\n]*)")


def offenders():
    deleting_patches = []
    for path in sorted(APP.rglob("test_*.py")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            match = PATCH.search(line)
            if match and match["name"] in INIT_ATTRIBUTES and "create=True" in match["rest"]:
                deleting_patches.append(f"{path.relative_to(ROOT)}:{number}")
    return deleting_patches


class FrappeLocalPatchTest(unittest.TestCase):
    def test_init_attributes_are_patched_without_create(self):
        self.assertEqual(offenders(), [])

    def test_pattern_finds_the_deleting_form(self):
        line = 'with patch.object(frappe.local, "response_headers", {}, create=True):'
        match = PATCH.search(line)
        self.assertEqual(match["name"], "response_headers")
        self.assertIn("create=True", match["rest"])


if __name__ == "__main__":
    unittest.main()
