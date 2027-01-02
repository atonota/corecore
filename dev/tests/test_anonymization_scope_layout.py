# SPDX-License-Identifier: MIT
"""The account deletion scope stays split by responsibility (SIZE-CC-04).

`platform_core.identity.anonymization_scope` is the entry module. Callers and tests read every old
name from it. The parts hold name matching, Version history and name copies. The checks run without
a Frappe site: the layout checks read the source, the paging check uses a small stand-in for Frappe.
"""

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
IDENTITY = APP / "platform_core" / "identity"
SCOPE = "platform_core.identity.anonymization_scope"
PARTS = ("anonymization_match", "anonymization_history", "anonymization_names")
MAX_LINES = 999
# Every top-level name of the module before the split. Each one stays readable from the entry module.
OLD_NAMES = """
REDACTED PAGE_SIZE HANDLED_BY_OWNERSHIP TEXT_TYPES EMPTY_TYPES ATTACH_TYPES NUMBER_TYPES DELETION
KEY_SETTING _rows scrub_after_rename anonymize _ownership _shared _bound_rows _value_for _redact_fields
_fill_value _unique_marker _required_field _row_values _write_rows _child_tables _name_copies
_redact_child_rows _history_names _title_digest _shared_by_a_deleted_record _remember_shared_titles
_title_of_another _names_another _link_names _no_names _Composed _names_person _redact_name_copies
_holding_a_name _redact_child_name_copies _redact_stale_copies _table_fields _escape_like
_histories_mentioning _holds_whole_name _stop_for_repair _field_change _well_formed _changes_link
_changes_name_copy _rows_linked_in_history _delete_field_attachments _redact_version_fields
_redact_link_history _link_holders _link_sides _without_person _redact_child_link_history _without_names
_row_holders_in_entry _person_rows_in_entry _histories_newest_first _history_changes _clean_child_history
_delete_personal_file _text_fields _ADDRESS_CHARS _address_pattern _same_address _replace_in_address_list
_split_recipients _scrub _replace_in_bound_rows _extra_records _clear_shared_contacts _blank_address
""".split()


def stand_in_frappe(reads):
    """A stand-in for Frappe whose locked queries record the DocType they read and return no rows."""
    frappe = types.ModuleType("frappe")
    frappe._ = str
    frappe._dict = type("_dict", (dict,), {"__getattr__": dict.get})
    query = types.SimpleNamespace(run=lambda as_dict=False: [])
    frappe.qb = types.SimpleNamespace(get_query=lambda doctype, **options: reads.append(doctype) or query)
    return frappe


def top_level_names(path):
    names = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names)
    return names


def defined_names(path):
    return [
        node.name
        for node in ast.parse(path.read_text(encoding="utf-8")).body
        if isinstance(node, ast.FunctionDef | ast.ClassDef)
    ]


class AnonymizationScopeLayoutTests(unittest.TestCase):
    def test_scope_and_its_parts_stay_within_the_line_limit(self):
        for name in ("anonymization_scope", *PARTS):
            path = IDENTITY / f"{name}.py"
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file())
                self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), MAX_LINES)

    def test_every_old_name_is_still_read_from_the_entry_module(self):
        self.assertEqual(set(OLD_NAMES) - top_level_names(IDENTITY / "anonymization_scope.py"), set())
        seen = {}
        for name in ("anonymization_scope", *PARTS):
            for function in defined_names(IDENTITY / f"{name}.py"):
                self.assertNotIn(function, seen, f"{function} is defined in {seen.get(function)} and {name}")
                seen[function] = name

    def test_each_part_imports_first_and_pages_by_the_entry_module_size(self):
        # Tests patch PAGE_SIZE on the entry module, so the parts must page by that value.
        for name in (SCOPE, *(f"platform_core.identity.{part}" for part in PARTS)):
            reads = []
            with (
                self.subTest(first=name),
                patch.object(sys, "path", [str(APP), *sys.path]),
                patch.dict(sys.modules, {"frappe": stand_in_frappe(reads)}),
            ):
                for loaded in [module for module in sys.modules if module.startswith("platform_core")]:
                    del sys.modules[loaded]
                importlib.import_module(name)
                scope = importlib.import_module(SCOPE)
                with patch.object(scope, "PAGE_SIZE", 2):
                    list(scope._histories_newest_first("ToDo", ["a", "b", "c"]))
                self.assertEqual(reads, ["Version", "Version"])


if __name__ == "__main__":
    unittest.main()
