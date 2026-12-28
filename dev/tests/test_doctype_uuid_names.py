# SPDX-License-Identifier: MIT
"""No DocType may use the UUID naming rule: the shared database server of Press runs MariaDB 10.6."""

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class DocTypeUuidNames(unittest.TestCase):
    def test_no_doctype_uses_the_uuid_naming_rule(self):
        # Frappe creates a column of the type uuid for this rule. MariaDB has the type since 10.7.
        checked, found = 0, []
        for path in sorted(ROOT.glob("apps/**/doctype/*/*.json")):
            meta = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict) or meta.get("doctype") != "DocType":
                continue
            checked += 1
            if str(meta.get("autoname") or "").lower() == "uuid":
                found.append(meta["name"])
        self.assertGreater(checked, 50)
        self.assertEqual(found, [], "inherit platform_core.model_gateway.doctype.naming.UUIDNamedDocument")


if __name__ == "__main__":
    unittest.main()
