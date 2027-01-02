# SPDX-License-Identifier: MIT
"""SDK module option of the app skeleton (CC-P407).

`add_sdk_module` adds a Corecore SDK module class, one example DocType, one screen declaration and their tests to
the files of `app_scaffold.scaffold_files`. The module carries no business rule. Without the option the skeleton
does not change.
"""
from __future__ import annotations

from .app_changes import _doctype_json, as_frappe_json
from .app_scaffold import _lit, manager_role
from .app_static import scrub

SDK_RANGE = ">=1.0.0,<2.0.0"


def _names(c: dict) -> dict:
    words = [word.capitalize() for word in c["app_name"].split("_") if word]
    doctype = " ".join(words) + " Item"
    return {"app": c["app_name"], "doctype": doctype, "folder": scrub(doctype),
            "controller": doctype.replace(" ", ""), "cls": "".join(words) + "Module"}


def _module(n: dict) -> str:
    return '''"""Corecore SDK module of this app. It holds no business rule yet."""

from __future__ import annotations

from typing import Protocol

from platform_core.sdk import Module

ITEM_DOCTYPE = {doctype}


class ItemStore(Protocol):
    """Port of the module: what it needs from the site."""

    def can_read(self) -> bool: ...

    def titles(self) -> list[str]: ...


class FrappeItemStore:
    """Frappe adapter of the port. Frappe checks the user's record permissions."""

    def can_read(self) -> bool:
        import frappe

        return bool(frappe.has_permission(ITEM_DOCTYPE, "read"))

    def titles(self) -> list[str]:
        import frappe

        return frappe.get_list(ITEM_DOCTYPE, pluck="title", order_by="title asc")


class {cls}(Module):
    """Only the methods named in `actions` can be called from outside."""

    actions = ("list_items",)

    def __init__(self, items: ItemStore | None = None) -> None:
        self._items = items or FrappeItemStore()

    def permitted(self, action: str) -> bool:
        return action in self.actions and self._items.can_read()

    def list_items(self) -> list[str]:
        return self._items.titles()
'''.format(doctype=_lit(n["doctype"]), cls=n["cls"])


def _module_test(n: dict) -> str:
    return '''"""The SDK module is declared, listed for an enabled app and checks permission."""

import importlib.util
import unittest

from {app} import hooks

APP = "{app}"
HAS_SDK = importlib.util.find_spec("platform_core") is not None


class MemoryItems:
    def __init__(self, titles: list[str], readable: bool = True) -> None:
        self._titles = titles
        self.readable = readable

    def can_read(self) -> bool:
        return self.readable

    def titles(self) -> list[str]:
        return list(self._titles)


@unittest.skipUnless(HAS_SDK, "platform_core (Corecore SDK) is not installed")
class TestSdkModule(unittest.TestCase):
    def test_enabled_app_lists_the_declared_module(self) -> None:
        from platform_core.sdk import Extension, Registry

        registry = Registry({{APP}}, {{APP}})
        for item in hooks.sdk_modules:
            name, version, path = item["name"], item["version"], item["module_class"]
            registry.register(Extension(APP, name, tuple(item["actions"]), version, path))
        self.assertEqual([entry.name for entry in registry.catalog()], [APP])

    def test_screen_declares_the_example_doctype(self) -> None:
        from {app}.module import ITEM_DOCTYPE

        self.assertEqual([screen["title"] for screen in hooks.app_module_screens], [ITEM_DOCTYPE])

    def test_action_lists_items_with_read_permission(self) -> None:
        from {app}.module import {cls}

        self.assertEqual({cls}(MemoryItems(["Sample"])).call("list_items"), ["Sample"])

    def test_action_is_refused_without_read_permission(self) -> None:
        from {app}.module import {cls}

        with self.assertRaises(PermissionError):
            {cls}(MemoryItems(["Sample"], readable=False)).call("list_items")
'''.format(app=n["app"], cls=n["cls"])


def _hooks(n: dict) -> str:
    return (
        "\n# Corecore SDK\n"
        "# ------------\n\n"
        'required_apps = ["platform_core"]\n\n'
        "sdk_modules = [\n"
        '    {{\n        "name": {app},\n        "version": "0.0.1",\n        "actions": ["list_items"],\n'
        '        "module_class": {cls},\n    }}\n]\n\n'
        'app_module_screens = [{{"id": {folder}, "title": {doctype}}}]\n'
    ).format(app=_lit(n["app"]), cls=_lit(n["app"] + ".module." + n["cls"]), folder=_lit(n["folder"]),
             doctype=_lit(n["doctype"]))


def add_sdk_module(files: dict, c: dict, module: str) -> None:
    """Add the SDK module files in place. `module` is the folder of the app's Frappe module."""
    n = _names(c)
    app = n["app"]
    folder = "{}/{}/doctype/{}/".format(app, module, n["folder"])
    fields = [{"fieldname": "title", "fieldtype": "Data", "label": "Title", "reqd": True, "in_list_view": True,
               "description": "Short name of the item."}]
    rights = dict.fromkeys(("read", "write", "create", "delete", "report", "export"), True)
    meta = _doctype_json(c["app_title"], n["doctype"], fields, False, None,
                         [dict(rights, role="System Manager"), dict(rights, role=manager_role(c))])
    files["pyproject.toml"] += '\n[tool.platform_core]\nsdk = "{}"\n'.format(SDK_RANGE)
    files[app + "/hooks.py"] += _hooks(n)
    files[app + "/translations/tr.csv"] += "Title,Başlık\n"
    files[app + "/module.py"] = _module(n)
    files[app + "/tests/test_module.py"] = _module_test(n)
    files["{}/{}/doctype/__init__.py".format(app, module)] = ""
    files[folder + "__init__.py"] = ""
    files[folder + n["folder"] + ".json"] = as_frappe_json(meta)
    files[folder + n["folder"] + ".py"] = (
        "from frappe.model.document import Document\n\n\nclass {}(Document):\n    pass\n".format(n["controller"]))
