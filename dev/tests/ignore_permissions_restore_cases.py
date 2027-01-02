# SPDX-License-Identifier: MIT
"""DetectorTest cases for bypass reasons and try/finally flag restores.

The mixin has no TestCase base, so discovery runs these cases only through DetectorTest.
"""

from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path

from ignore_permissions_scanner import gate_problems, scan_source


class RestoreCases:
    def test_call_without_reason_is_caught(self):
        source = (
            "import frappe\n"
            "doc.save(ignore_permissions=True)\n"
            "frappe.delete_doc('ToDo', '1', ignore_permissions=True)\n"
        )
        self.assertEqual(
            scan_source(source),
            [(2, "missing-reason"), (3, "missing-reason")],
        )

    def test_ignore_permissions_false_is_allowed(self):
        source = "import frappe\nfrappe.get_list('ToDo', ignore_permissions=False)\n"
        self.assertEqual(scan_source(source), [])

    def test_empty_reason_and_pragma_only_reason_fail(self):
        source = (
            "# ignore-permissions:\n"
            "doc.save(ignore_permissions=True)\n"
            "# ignore-permissions:   \n"
            "doc.insert(ignore_permissions=True)\n"
            "doc.delete(ignore_permissions=True)  "
            "# ignore-permissions:  # nosemgrep: frappe-ignore-permissions\n"
        )
        self.assertEqual(
            scan_source(source),
            [(2, "missing-reason"), (4, "missing-reason"), (5, "missing-reason")],
        )

    def test_far_comment_and_string_literal_marker_fail(self):
        source = (
            "# ignore-permissions: separated by code.\n"
            "x = 1\n"
            "doc.save(ignore_permissions=True)\n"
            "# ignore-permissions: separated by blank line.\n"
            "\n"
            "doc.insert(ignore_permissions=True)\n"
            "doc.save('# ignore-permissions: inside string', ignore_permissions=True)\n"
        )
        self.assertEqual(
            scan_source(source),
            [(3, "missing-reason"), (6, "missing-reason"), (7, "missing-reason")],
        )

    def test_valid_call_comments_pass(self):
        source = (
            "# ignore-permissions: internal system write after role check.\n"
            "doc.save(ignore_permissions=True)\n"
            "# Additional context line.\n"
            "# ignore-permissions: verified webhook inserts internal notice.\n"
            "doc.insert(\n"
            "\tignore_permissions=True,\n"
            ")\n"
            "doc.delete(ignore_permissions=True)  "
            "# ignore-permissions: retention purge.  # nosemgrep: frappe-ignore-permissions\n"
        )
        self.assertEqual(scan_source(source), [])

    def test_flag_assignment_without_finally_is_caught(self):
        source = (
            "# ignore-permissions: Tenant Admin syncs plain-role users.\n"
            "user.flags.ignore_permissions = True\n"
            "user.save()\n"
        )
        self.assertEqual(scan_source(source), [(2, "missing-finally")])

    def test_flag_assignment_with_gap_before_try_finally_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "# ignore-permissions: internal write.\n"
            "doc.flags.ignore_permissions = True\n"
            "prepare(doc)\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_flag_enabled_in_a_multiple_assignment_is_caught(self):
        for source in (
            "doc.flags.ignore_permissions, doc.status = True, 'Open'\n",
            "[doc.status, doc.flags.ignore_permissions] = ['Open', True]\n",
            "(doc.status, (doc.flags.ignore_permissions, count)) = ('Open', (1, 0))\n",
            "other = doc.flags.ignore_permissions, doc.status = True, 'Open'\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(scan_source(source), [(1, "missing-finally"), (1, "missing-reason")])
        # The value paired with the flag decides. A truthy value for another name does not enable the flag.
        self.assertEqual(scan_source("doc.flags.ignore_permissions, doc.status = False, 'Open'\n"), [])

    def test_flag_in_a_starred_assignment_is_caught(self):
        source = (
            "def enable(doc):\n"
            "\tdoc.flags.ignore_permissions, *rest = True, 1, 2\n"
        )
        self.assertEqual(scan_source(source), [(2, "missing-finally"), (2, "missing-reason")])

    def test_flag_written_in_an_unknown_form_is_caught(self):
        # The gate cannot pair these writes with a value, so each one counts as enabling the flag.
        for source in (
            "*rest, doc.flags.ignore_permissions = 1, 2, True\n",
            "doc.status, (doc.flags.ignore_permissions, *rest) = 'Open', (True, 1)\n",
            "doc.flags.ignore_permissions, doc.status = load()\n",
            "doc.status, (doc.flags.ignore_permissions, count) = 'Open', load()\n",
            "doc.flags.ignore_permissions, doc.status = True, 'Open', 1\n",
            "doc.flags['ignore_permissions'], *rest = True, 1, 2\n",
            "doc.flags.ignore_permissions |= True\n",
            "for doc.flags.ignore_permissions in (True,):\n\tdoc.save()\n",
            "with grant() as doc.flags.ignore_permissions:\n\tdoc.save()\n",
            "with grant() as (doc.flags.ignore_permissions, other):\n\tdoc.save()\n",
            "names = [0 for doc.flags.ignore_permissions in (True,)]\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(scan_source(source), [(1, "missing-finally"), (1, "missing-reason")])

    def test_flag_written_in_a_known_form_with_another_value_is_allowed(self):
        for source in (
            "doc.flags.ignore_permissions = previous\n",
            "doc.flags.ignore_permissions = False\n",
            "doc.flags.ignore_permissions: bool\n",
            "doc.flags.ignore_permissions, doc.status = previous, 'Open'\n",
            "doc.status, *rest = 'Open', True, 1\n",
            "doc.flags.ignore_permissions |= previous\n",
            "del doc.flags.ignore_permissions\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(scan_source(source), [])

    def test_flag_assignment_without_reason_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "doc.flags.ignore_permissions = True\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(2, "missing-reason")])

    def test_flag_assignment_with_invalid_finally_restore_is_caught(self):
        empty_finally = (
            "# ignore-permissions: internal write.\n"
            "doc.flags.ignore_permissions = True\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tpass\n"
        )
        wrong_target = (
            "# ignore-permissions: internal write.\n"
            "doc.flags.ignore_permissions = True\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tother.flags.ignore_permissions = previous\n"
        )
        stays_true = (
            "# ignore-permissions: internal write.\n"
            "doc.flags.ignore_permissions = True\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = True\n"
        )
        self.assertEqual(scan_source(empty_finally), [(2, "missing-finally")])
        self.assertEqual(scan_source(wrong_target), [(2, "missing-finally")])
        self.assertEqual(
            scan_source(stays_true),
            [(2, "missing-finally"), (6, "missing-finally"), (6, "missing-reason")],
        )

    def test_flag_assignment_inside_nested_function_in_try_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "\tdef helper():\n"
            "\t\t# ignore-permissions: internal write.\n"
            "\t\tdoc.flags.ignore_permissions = True\n"
            "\t\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(5, "missing-finally")])

    def test_restore_requires_a_saved_value_from_the_same_flag(self):
        for restored_expr in ("doc.flags.ignore_permissions", "unrelated", "other_previous", "False"):
            with self.subTest(restored_expr=restored_expr):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    "other_previous = other.flags.ignore_permissions\n"
                    "try:\n"
                    "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                    "finally:\n"
                    f"    doc.flags.ignore_permissions = {restored_expr}\n"
                )
                self.assertEqual(scan_source(source), [(4, "missing-finally")])

    def test_finally_restores_flag_enabled_in_handler_or_else(self):
        enable = "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        for handler_body, else_body in ((enable, "    pass\n"), ("    pass\n", enable)):
            with self.subTest(handler_body=handler_body):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    "try:\n    prepare()\n"
                    f"except ValueError:\n{handler_body}"
                    f"else:\n{else_body}"
                    "finally:\n    doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [])

    def test_try_body_overwrite_of_the_saved_value_is_caught_in_handler_and_else(self):
        # The try body may rebind the snapshot before the handler or the else block runs.
        enable = "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        for handler_body, else_body, enable_line in ((enable, "    pass\n", 6), ("    pass\n", enable, 8)):
            with self.subTest(enable_line=enable_line):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    "try:\n    previous = True\n    prepare()\n"
                    f"except ValueError:\n{handler_body}"
                    f"else:\n{else_body}"
                    "finally:\n    doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [(enable_line, "missing-finally")])

    def test_try_body_overwrite_of_the_saved_value_is_caught_in_finally(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n    previous = True\n"
            "finally:\n"
            "    try:\n"
            "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n"
            "        doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(6, "missing-finally")])

    def test_overwrite_in_a_branch_that_cannot_follow_the_enable_passes(self):
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        branches = {
            "other handler": (
                f"    prepare()\nexcept ValueError:\n    {enable}except TypeError:\n    previous = None\n"
            ),
            "else after handler": (
                f"    prepare()\nexcept ValueError:\n    {enable}else:\n    previous = None\n"
            ),
            "if and else": f"    if ready:\n        {enable}    else:\n        previous = None\n",
        }
        for branch, try_part in branches.items():
            with self.subTest(branch=branch):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    f"try:\n{try_part}"
                    "finally:\n    doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [])

    def test_overwrite_in_another_branch_on_a_later_loop_turn_is_caught(self):
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        overwrite = "previous = None\n"
        # The overwrite may come after or before the enable in the source.
        for first, second, enable_line in ((enable, overwrite, 5), (overwrite, enable, 7)):
            with self.subTest(enable_line=enable_line):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    "try:\n"
                    "    for record in records:\n"
                    "        if record.ready:\n"
                    f"            {first}"
                    "        else:\n"
                    f"            {second}"
                    "finally:\n    doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [(enable_line, "missing-finally")])

    @unittest.skipUnless(hasattr(ast, "TryStar"), "except* needs Python 3.11")
    def test_overwrite_in_another_except_star_block_is_caught(self):
        # Several except* blocks can run for one exception group.
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n    prepare()\n"
            "except* ValueError:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "except* TypeError:\n    previous = None\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(5, "missing-finally")])

    def test_only_flag_restores_may_come_before_the_restore_in_finally(self):
        # Any other statement may raise or leave, so the restore must not wait for it.
        before_restore = (
            "audit()\n",
            "if done:\n            return\n",
            "raise RuntimeError()\n",
            "try:\n            raise ValueError()\n        except ValueError:\n            pass\n",
            "def report():\n            return None\n",
        )
        for statement in before_restore:
            with self.subTest(statement=statement):
                source = (
                    "def write(doc, done):\n"
                    "    previous = doc.flags.ignore_permissions\n"
                    "    try:\n"
                    "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                    "    finally:\n"
                    f"        {statement}"
                    "        doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [(4, "missing-finally")])

    def test_pass_may_come_before_the_restore_in_finally(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n    pass\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [])

    def test_rebinding_the_flag_owner_before_the_restore_is_caught(self):
        # The restore would write the old value to another document.
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    doc = other_doc\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_rebinding_the_flag_owner_after_the_snapshot_is_caught(self):
        # The snapshot belongs to the first document, so it cannot restore the second one.
        for rebind in ("doc = other_doc\n", "self.doc = other_doc\n"):
            owner = "self.doc" if rebind.startswith("self.") else "doc"
            with self.subTest(rebind=rebind):
                source = (
                    f"previous = {owner}.flags.ignore_permissions\n"
                    f"{rebind}"
                    "try:\n"
                    f"    {owner}.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                    f"finally:\n    {owner}.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [(4, "missing-finally")])

    def test_loop_target_that_rebinds_the_flag_owner_is_caught(self):
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "doc.flags.ignore_permissions = previous\n"
        sources = {
            "loop in try": (
                "previous = doc.flags.ignore_permissions\n"
                f"try:\n    for doc in records:\n        {enable}finally:\n    {restore}",
                [(4, "missing-finally")],
            ),
            "try in loop": (
                "previous = doc.flags.ignore_permissions\n"
                f"for doc in records:\n    try:\n        {enable}    finally:\n        {restore}",
                [(4, "missing-finally")],
            ),
        }
        for layout, (source, expected) in sources.items():
            with self.subTest(layout=layout):
                self.assertEqual(scan_source(source), expected)

    def test_snapshot_changed_later_in_the_loop_body_is_caught(self):
        # A later loop turn restores the value that the end of the previous turn wrote.
        try_block = (
            "    try:\n"
            "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n        doc.flags.ignore_permissions = previous\n"
        )
        stale = (
            "previous = doc.flags.ignore_permissions\n"
            f"for record in records:\n{try_block}    previous = True\n"
        )
        fresh = f"for record in records:\n    previous = doc.flags.ignore_permissions\n{try_block}"
        self.assertEqual(scan_source(stale), [(4, "missing-finally")])
        self.assertEqual(scan_source(fresh), [])

    def test_other_flag_restores_may_come_before_the_restore_in_finally(self):
        source = (
            "def write(doc, other):\n"
            "    previous = doc.flags.ignore_permissions\n"
            "    other_previous = other.flags.ignore_permissions\n"
            "    try:\n"
            "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "        other.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n"
            "        other.flags.ignore_permissions = other_previous\n"
            "        doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [])

    def test_flag_written_again_after_the_restore_in_finally_is_caught(self):
        # The last write in cleanup decides the flag value for later operations.
        head = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
        )
        later_writes = {
            "name": "    doc.flags.ignore_permissions = stale_value\n",
            "subscript": '    doc.flags["ignore_permissions"] = stale_value\n',
            "augmented": "    doc.flags.ignore_permissions |= stale_value\n",
        }
        for name, write in later_writes.items():
            with self.subTest(write=name):
                self.assertEqual(scan_source(head + write), [(3, "missing-finally")])
        self.assertEqual(scan_source(head + "    doc.flags.ignore_permissions = previous\n"), [])
        self.assertEqual(scan_source(head + "    other.flags.ignore_permissions = stale_value\n"), [])

    def test_saved_value_changed_between_two_restores_in_finally_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
            "    previous = stale_value\n"
            "    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_flag_write_in_a_local_function_after_the_restore_is_ignored(self):
        # Defining a function does not run its body.
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
            "    def later():\n"
            "        previous = doc.flags.ignore_permissions\n"
            "        try:\n"
            "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "        finally:\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [])


    def test_overwrite_in_a_branch_that_can_follow_the_enable_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    prepare()\n"
            "except TypeError:\n    previous = None\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_valid_flag_assignments_pass(self):
        before_try = (
            "previous = doc.flags.ignore_permissions\n"
            "# ignore-permissions: internal system record write.\n"
            "doc.flags.ignore_permissions = True  # nosemgrep: frappe-ignore-permissions\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        inside_try = (
            "previous = frappe.flags.ignore_permissions\n"
            "try:\n"
            "\t# ignore-permissions: migration step.\n"
            "\tfrappe.flags.ignore_permissions = True\n"
            "\tapply_step()\n"
            "finally:\n"
            "\tfrappe.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(before_try), [])
        self.assertEqual(scan_source(inside_try), [])

    def test_gate_skips_test_files_and_catches_new_production_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "app" / "tests").mkdir(parents=True)
            (root / "app" / "module.py").write_text(
                "doc.save(ignore_permissions=True)\n",
                encoding="utf-8",
            )
            (root / "app" / "test_module.py").write_text(
                "doc.save(ignore_permissions=True)\n",
                encoding="utf-8",
            )
            (root / "app" / "tests" / "helper.py").write_text(
                "doc.flags.ignore_permissions = True\n",
                encoding="utf-8",
            )
            self.assertEqual(gate_problems(root), ["app/module.py:1 [missing-reason]"])

    def test_conditional_finally_restore_is_caught(self):
        cases = {
            "if": (
                "# ignore-permissions: internal write.\n"
                "doc.flags.ignore_permissions = True\n"
                "try:\n"
                "\tdoc.save()\n"
                "finally:\n"
                "\tif should_restore:\n"
                "\t\tdoc.flags.ignore_permissions = previous\n"
            ),
            "for": (
                "# ignore-permissions: internal write.\n"
                "doc.flags.ignore_permissions = True\n"
                "try:\n"
                "\tdoc.save()\n"
                "finally:\n"
                "\tfor _item in items:\n"
                "\t\tdoc.flags.ignore_permissions = previous\n"
            ),
            "except": (
                "# ignore-permissions: internal write.\n"
                "doc.flags.ignore_permissions = True\n"
                "try:\n"
                "\tdoc.save()\n"
                "finally:\n"
                "\ttry:\n"
                "\t\tcleanup()\n"
                "\texcept RuntimeError:\n"
                "\t\tdoc.flags.ignore_permissions = previous\n"
            ),
            "match": (
                "# ignore-permissions: internal write.\n"
                "doc.flags.ignore_permissions = True\n"
                "try:\n"
                "\tdoc.save()\n"
                "finally:\n"
                "\tmatch state:\n"
                '\t\tcase "done":\n'
                "\t\t\tdoc.flags.ignore_permissions = previous\n"
            ),
        }
        for name, source in cases.items():
            with self.subTest(block=name):
                self.assertEqual(scan_source(source), [(2, "missing-finally")])

    def test_subscript_flag_assignment_is_caught_and_restored(self):
        unrestored = 'doc.flags["ignore_permissions"] = True\ndoc.save()\n'
        self.assertEqual(
            scan_source(unrestored),
            [(1, "missing-finally"), (1, "missing-reason")],
        )
        missing_finally = (
            '# ignore-permissions: internal write.\ndoc.flags["ignore_permissions"] = True\ndoc.save()\n'
        )
        self.assertEqual(scan_source(missing_finally), [(2, "missing-finally")])
        valid_subscript = (
            'previous = doc.flags.get("ignore_permissions")\n'
            "# ignore-permissions: internal write.\n"
            'doc.flags["ignore_permissions"] = True\n'
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            '\tdoc.flags["ignore_permissions"] = previous\n'
        )
        self.assertEqual(scan_source(valid_subscript), [])
        valid_mixed_restore = (
            "previous = doc.flags.ignore_permissions\n"
            "# ignore-permissions: internal write.\n"
            'doc.flags["ignore_permissions"] = True\n'
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(valid_mixed_restore), [])
        stays_true = (
            "# ignore-permissions: internal write.\n"
            'doc.flags["ignore_permissions"] = True\n'
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            '\tdoc.flags["ignore_permissions"] = True\n'
        )
        self.assertEqual(
            scan_source(stays_true),
            [(2, "missing-finally"), (6, "missing-finally"), (6, "missing-reason")],
        )

    def test_truthy_constant_ignore_permissions_is_caught(self):
        truthy_calls = 'doc.save(ignore_permissions=1)\ndoc.insert(ignore_permissions="yes")\n'
        self.assertEqual(
            scan_source(truthy_calls),
            [(1, "missing-reason"), (2, "missing-reason")],
        )
        truthy_flags = 'doc.flags.ignore_permissions = 1\ndoc.flags["ignore_permissions"] = 1\n'
        self.assertEqual(
            scan_source(truthy_flags),
            [
                (1, "missing-finally"),
                (1, "missing-reason"),
                (2, "missing-finally"),
                (2, "missing-reason"),
            ],
        )
        falsy = (
            "doc.save(ignore_permissions=0)\n"
            "doc.save(ignore_permissions=None)\n"
            "doc.flags.ignore_permissions = 0\n"
            'doc.flags["ignore_permissions"] = False\n'
        )
        self.assertEqual(scan_source(falsy), [])
