# SPDX-License-Identifier: MIT
"""DetectorTest cases for Python scopes that rebind a saved flag value.

Nested functions, class bodies, except names and match captures are covered here.
The mixin has no TestCase base, so discovery runs these cases only through DetectorTest.
"""

from __future__ import annotations

import ast
import unittest

from ignore_permissions_scanner import scan_source


class ScopeCases:
    def test_local_assignment_in_a_nested_function_does_not_spoil_the_snapshot(self):
        # A name assigned inside a function is local to it and the body runs only when called.
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "doc.flags.ignore_permissions = previous\n"
        nested = "def later():\n{indent}    previous = None\n"
        layouts = {
            "in try": (
                "previous = doc.flags.ignore_permissions\n"
                f"try:\n    {enable}    " + nested.format(indent="    ") + f"finally:\n    {restore}"
            ),
            "between snapshot and try": (
                "previous = doc.flags.ignore_permissions\n"
                + nested.format(indent="")
                + f"try:\n    {enable}finally:\n    {restore}"
            ),
            "lambda in try": (
                "previous = doc.flags.ignore_permissions\n"
                f"try:\n    {enable}    later = lambda: (previous := None)\nfinally:\n    {restore}"
            ),
        }
        for layout, source in layouts.items():
            with self.subTest(layout=layout):
                self.assertEqual(scan_source(source), [])
        # The function name itself is bound in the enclosing block.
        rebinds = (
            "previous = doc.flags.ignore_permissions\n"
            f"try:\n    {enable}    def previous():\n        pass\nfinally:\n    {restore}"
        )
        self.assertEqual(scan_source(rebinds), [(3, "missing-finally")])
        imports = (
            "previous = doc.flags.ignore_permissions\n"
            f"try:\n    {enable}    import json as previous\nfinally:\n    {restore}"
        )
        self.assertEqual(scan_source(imports), [(3, "missing-finally")])

    def test_comprehension_target_does_not_spoil_the_snapshot(self):
        # A comprehension target is local to it, but a walrus inside binds in the enclosing block.
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "doc.flags.ignore_permissions = previous\n"
        for expression in (
            "[previous for previous in values]",
            "{previous for previous in values}",
            "{previous: 1 for previous in values}",
            "list(previous for previous in values)",
        ):
            with self.subTest(expression=expression):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    f"try:\n    {enable}    {expression}\nfinally:\n    {restore}"
                )
                self.assertEqual(scan_source(source), [])
        walrus = (
            "previous = doc.flags.ignore_permissions\n"
            f"try:\n    {enable}    [(previous := item) for item in values]\nfinally:\n    {restore}"
        )
        self.assertEqual(scan_source(walrus), [(3, "missing-finally")])

    def test_scope_of_class_bodies_and_nonlocal_names_is_respected(self):
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "doc.flags.ignore_permissions = previous\n"

        def wrap(block: str) -> str:
            return (
                "previous = doc.flags.ignore_permissions\n"
                f"try:\n    {enable}{block}finally:\n    {restore}"
            )

        # A name assigned in a class body belongs to the class.
        self.assertEqual(scan_source(wrap("    class Holder:\n        previous = None\n")), [])
        # A nested function that declares the name nonlocal or global may change it when called.
        for declaration in ("nonlocal", "global"):
            with self.subTest(declaration=declaration):
                block = (
                    "    def reset():\n"
                    f"        {declaration} previous\n"
                    "        previous = None\n"
                    "    reset()\n"
                )
                self.assertEqual(scan_source(wrap(block)), [(3, "missing-finally")])
        # A declared name that the body only reads does not change.
        for declaration in ("nonlocal", "global"):
            with self.subTest(read_only=declaration):
                block = f"    def read():\n        {declaration} previous\n        return previous\n    read()\n"
                self.assertEqual(scan_source(wrap(block)), [])
        # Each name belongs to the scope that binds it. A nested function may have its own local name,
        # or it may pass a nonlocal name further out.
        own_local = (
            "    def read():\n"
            "        nonlocal previous\n"
            "        def inner():\n"
            "            previous = None\n"
            "        return previous\n"
        )
        passed_on = (
            "    def outer():\n"
            "        nonlocal previous\n"
            "        def inner():\n"
            "            nonlocal previous\n"
            "            previous = None\n"
            "        inner()\n"
        )
        passes_through = (
            "    def outer():\n"
            "        def inner():\n"
            "            nonlocal previous\n"
            "            previous = None\n"
            "        inner()\n"
        )
        stops_at_local = (
            "    def outer():\n"
            "        previous = None\n"
            "        def inner():\n"
            "            nonlocal previous\n"
            "            previous = None\n"
            "        inner()\n"
        )
        global_skips_local = (
            "    def outer():\n"
            "        previous = None\n"
            "        def inner():\n"
            "            global previous\n"
            "            previous = None\n"
            "        inner()\n"
        )
        layouts = {
            "own local": (own_local, []),
            "passed on": (passed_on, [(3, "missing-finally")]),
            "passes through": (passes_through, [(3, "missing-finally")]),
            "stops at local": (stops_at_local, []),
            "global skips local": (global_skips_local, [(3, "missing-finally")]),
        }
        for layout, (block, expected) in layouts.items():
            with self.subTest(scope=layout):
                self.assertEqual(scan_source(wrap(block)), expected)
        # A class body runs when the class is defined, so its nonlocal or global name changes outside.
        for declaration in ("nonlocal", "global"):
            with self.subTest(class_declaration=declaration):
                block = f"    class Holder:\n        {declaration} previous\n        previous = None\n"
                self.assertEqual(scan_source(wrap(block)), [(3, "missing-finally")])

    def test_parameters_and_global_writes_follow_python_scopes(self):
        enable = "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "        doc.flags.ignore_permissions = previous\n"

        def in_function(block: str, declaration: str = "") -> str:
            return (
                "def write(doc):\n"
                + (f"    {declaration}\n" if declaration else "")
                + "    previous = doc.flags.ignore_permissions\n"
                + f"    try:\n{enable}{block}    finally:\n{restore}"
            )

        # A parameter is a local name, so a nonlocal write inside stops there.
        parameter = (
            "        def helper(previous):\n"
            "            def inner():\n"
            "                nonlocal previous\n"
            "                previous = None\n"
            "            inner()\n"
        )
        # A global write changes the module name, not the local snapshot of a function.
        global_write = (
            "        def reset():\n"
            "            global previous\n"
            "            previous = None\n"
            "        reset()\n"
        )
        self.assertEqual(scan_source(in_function(parameter)), [])
        self.assertEqual(scan_source(in_function(global_write)), [])
        # When the function itself declares the name global, the snapshot is the module name.
        self.assertEqual(
            scan_source(in_function(global_write, "global previous")), [(5, "missing-finally")]
        )

    def test_restore_counts_only_rebinds_that_run_before_it(self):
        def finally_body(cleanup: str) -> str:
            return (
                "def write(doc, cond):\n"
                "    previous = doc.flags.ignore_permissions\n"
                "    try:\n"
                "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                "    finally:\n" + cleanup
            )

        # Both writes run before the snapshot changes, so both restore the old value.
        later_rebind = (
            "        doc.flags.ignore_permissions = previous\n"
            "        if cond:\n"
            "            doc.flags.ignore_permissions = previous\n"
            "        previous = None\n"
        )
        self.assertEqual(scan_source(finally_body(later_rebind)), [])
        # A write after the snapshot changes no longer restores the old value.
        earlier_rebind = (
            "        doc.flags.ignore_permissions = previous\n"
            "        previous = None\n"
            "        doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(finally_body(earlier_rebind)), [(4, "missing-finally")])
        # In a loop the later rebind runs before the next round of the write.
        loop_rebind = (
            "        for _ in range(2):\n"
            "            doc.flags.ignore_permissions = previous\n"
            "            previous = None\n"
        )
        self.assertEqual(scan_source(finally_body(loop_rebind)), [(4, "missing-finally")])

    def test_rebind_in_the_other_if_branch_does_not_spoil_the_restore(self):
        def finally_body(cleanup: str) -> str:
            return (
                "def write(doc, cond):\n"
                "    previous = doc.flags.ignore_permissions\n"
                "    try:\n"
                "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                "    finally:\n"
                "        doc.flags.ignore_permissions = previous\n" + cleanup
            )

        # Only one of the two branches runs, so the write in else still sees the old value.
        other_branch = (
            "        if cond:\n"
            "            previous = None\n"
            "        else:\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(finally_body(other_branch)), [])
        # A loop may take the if branch first and the else branch on a later turn.
        looped = (
            "        for _ in range(2):\n"
            "            if cond():\n"
            "                previous = None\n"
            "            else:\n"
            "                doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(finally_body(looped)), [(4, "missing-finally")])
        # A rebind in the same branch still runs before the write.
        same_branch = (
            "        if cond:\n"
            "            previous = None\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(finally_body(same_branch)), [(4, "missing-finally")])

    def test_else_block_of_a_loop_is_not_a_new_loop_turn(self):
        # The else block runs once after the loop, so its rebind comes after every write in the body.
        after_the_writes = (
            "def write(doc, items):\n"
            "    previous = doc.flags.ignore_permissions\n"
            "    try:\n"
            "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n"
            "        doc.flags.ignore_permissions = previous\n"
            "        for _ in items:\n"
            "            doc.flags.ignore_permissions = previous\n"
            "        else:\n"
            "            previous = None\n"
        )
        self.assertEqual(scan_source(after_the_writes), [])
        # A write in the else block runs after a rebind in the loop body.
        write_in_else = after_the_writes.replace(
            "            doc.flags.ignore_permissions = previous\n"
            "        else:\n"
            "            previous = None\n",
            "            previous = None\n"
            "        else:\n"
            "            doc.flags.ignore_permissions = previous\n",
        )
        self.assertEqual(scan_source(write_in_else), [(4, "missing-finally")])
        # An enable in the else block runs once, after every rebind in the loop body.
        enable_in_else = (
            "def write(doc, items):\n"
            "    try:\n"
            "        for item in items:\n"
            "            previous = item\n"
            "        else:\n"
            "            previous = doc.flags.ignore_permissions\n"
            "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n"
            "        doc.flags.ignore_permissions = previous\n"
        )
        self.assertNotIn((7, "missing-finally"), scan_source(enable_in_else))

    def test_except_name_that_rebinds_the_saved_value_is_caught(self):
        # Python binds the exception to the name and deletes the name when the handler ends.
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    prepare()\n"
            "except ValueError as previous:\n    pass\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_enable_inside_a_handler_whose_name_rebinds_the_saved_value_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n    prepare()\n"
            "except ValueError as previous:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(5, "missing-finally")])

    def test_except_header_that_rebinds_the_saved_value_is_caught(self):
        enable = "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        start = "previous = doc.flags.ignore_permissions\ntry:\n    prepare()\n"
        end = "finally:\n    doc.flags.ignore_permissions = previous\n"
        # The header runs before the handler body, so the snapshot is gone when the body enables the flag.
        own_header = start + "except (previous := ValueError):\n" + enable + end
        self.assertEqual(scan_source(own_header), [(5, "missing-finally")])
        # Python tries the headers in order, so an earlier header also runs before a later body.
        earlier_header = start + "except (previous := ValueError):\n    pass\nexcept TypeError:\n" + enable + end
        self.assertEqual(scan_source(earlier_header), [(7, "missing-finally")])
        # A later header does not run once an earlier handler matched.
        later_header = start + "except TypeError:\n" + enable + "except (previous := ValueError):\n    pass\n" + end
        self.assertEqual(scan_source(later_header), [])

    def test_rebind_in_an_earlier_except_star_block_is_caught(self):
        enable = "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        start = "previous = doc.flags.ignore_permissions\ntry:\n    prepare()\n"
        end = "finally:\n    doc.flags.ignore_permissions = previous\n"
        # Several except* blocks can run for one exception group, each after the earlier ones.
        star = start + "except* ValueError:\n    previous = None\nexcept* TypeError:\n" + enable + end
        self.assertEqual(scan_source(star), [(7, "missing-finally")])
        named = start + "except* ValueError as previous:\n    pass\nexcept* TypeError:\n" + enable + end
        self.assertEqual(scan_source(named), [(7, "missing-finally")])
        # Only one plain except block runs, so an earlier block cannot run before a later one.
        plain = star.replace("except*", "except")
        self.assertEqual(scan_source(plain), [])

    def test_call_in_an_except_header_needs_a_reason(self):
        source = (
            "try:\n    prepare()\n"
            "except pick(doc.save(ignore_permissions=True)):\n"
            "    pass\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-reason")])

    @unittest.skipUnless(hasattr(ast, "Match"), "match needs Python 3.10")
    def test_call_in_a_case_guard_needs_a_reason(self):
        source = (
            "match command:\n"
            "    case _ if doc.save(ignore_permissions=True):\n"
            "        pass\n"
        )
        self.assertEqual(scan_source(source), [(2, "missing-reason")])

    @unittest.skipUnless(hasattr(ast, "Match"), "match needs Python 3.10")
    def test_capture_in_an_earlier_case_that_rebinds_the_saved_value_is_caught(self):
        # "case previous if allow" binds previous first. When allow is false, the next case runs
        # with the rebound name, so its cleanup does not restore the old flag value.
        body = (
            "        try:\n"
            "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "            doc.save()\n"
            "        finally:\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        stale = (
            "previous = doc.flags.ignore_permissions\n"
            "match command:\n"
            "    case previous if allow:\n"
            "        pass\n"
            f"    case _:\n{body}"
        )
        fresh = (
            "previous = doc.flags.ignore_permissions\n"
            "match command:\n"
            "    case other if allow:\n"
            "        pass\n"
            f"    case _:\n{body}"
        )
        self.assertEqual(scan_source(stale), [(7, "missing-finally")])
        self.assertEqual(scan_source(fresh), [])

    @unittest.skipUnless(hasattr(ast, "Match"), "match needs Python 3.10")
    def test_guard_of_a_later_case_does_not_reach_an_earlier_case(self):
        # Python stops at the first case that matches, so a later guard never runs before it.
        body = (
            "        try:\n"
            "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "            doc.save()\n"
            "        finally:\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        earlier = (
            "previous = doc.flags.ignore_permissions\n"
            "match command:\n"
            f"    case _ if allow:\n{body}"
            "    case _ if (previous := True):\n"
            "        pass\n"
        )
        later = (
            "previous = doc.flags.ignore_permissions\n"
            "match command:\n"
            "    case _ if (previous := True) and allow:\n"
            "        pass\n"
            f"    case _:\n{body}"
        )
        self.assertEqual(scan_source(earlier), [])
        self.assertEqual(scan_source(later), [(7, "missing-finally")])

    @unittest.skipUnless(hasattr(ast, "Match"), "match needs Python 3.10")
    def test_later_case_inside_the_protected_block_does_not_spoil_the_restore(self):
        # The try block holds the whole match. Once the first case ran, no later case is tried.
        enable = "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        valid = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    match command:\n"
            f"        case _ if allow:\n{enable}"
            "        case _ if (previous := True):\n"
            "            pass\n"
            "        case previous:\n"
            "            pass\n"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
        )
        stale = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    match command:\n"
            "        case _ if (previous := True) and allow:\n"
            "            pass\n"
            f"        case _:\n{enable}"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(valid), [])
        self.assertEqual(scan_source(stale), [(7, "missing-finally")])
