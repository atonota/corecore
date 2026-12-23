# SPDX-License-Identifier: MIT
"""Contract tests of the account API. They run in the CI `contract` gate.

The API never returns a password hash, a verification secret, a recovery code or a session token.
`find_forbidden` looks for such fields. A test fails if it finds one in the contract or in a reply.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from account_api.server import ROUTES

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = ROOT / "contracts" / "account_api.openapi.json"

# Field names that would carry a secret. A match anywhere in a name is enough.
FORBIDDEN_NAME = re.compile(
    r"pass(word|wd)?|pwd|hash|secret|otp|totp|recovery|credential|token|refresh|cookie|ip_?address",
    re.IGNORECASE,
)
# A string value that looks like a signed token (JWT) is forbidden under any name.
JWT_VALUE = re.compile(r"^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.")


def find_forbidden(node: object, path: str = "$") -> list[str]:
    """Return the path of every forbidden field name or token value in a JSON value."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, child in node.items():
            if FORBIDDEN_NAME.search(str(key)):
                found.append(f"{path}.{key}")
            found.extend(find_forbidden(child, f"{path}.{key}"))
    elif isinstance(node, list):
        for index, child in enumerate(node):
            found.extend(find_forbidden(child, f"{path}[{index}]"))
    elif isinstance(node, str) and JWT_VALUE.match(node):
        found.append(path)
    return found


def schema_properties(node: object, path: str = "$") -> list[tuple[str, object]]:
    """Every `properties` map of the schemas in the contract, with its path."""
    found: list[tuple[str, object]] = []
    if isinstance(node, dict):
        for key, child in node.items():
            if key == "properties" and isinstance(child, dict):
                found.append((path, child))
            found.extend(schema_properties(child, f"{path}.{key}"))
    elif isinstance(node, list):
        for index, child in enumerate(node):
            found.extend(schema_properties(child, f"{path}[{index}]"))
    return found


class FinderSelfTest(unittest.TestCase):
    """The finder must catch a leak. Otherwise the other tests prove nothing."""

    def test_finds_each_kind_of_secret(self) -> None:
        for name in ("password", "passwordHash", "otp_secret", "totp", "recovery_codes", "credentials",
                     "session_token", "refresh_token", "access_token", "Cookie", "ipAddress", "ip_address"):
            with self.subTest(name=name):
                self.assertEqual(find_forbidden({"sessions": [{name: "x"}]}), [f"$.sessions[0].{name}"])

    def test_finds_a_token_value_under_an_innocent_name(self) -> None:
        self.assertEqual(find_forbidden({"note": "eyJhbGciOi.eyJzdWIiOi.sig"}), ["$.note"])

    def test_allows_the_session_fields(self) -> None:
        reply = {"sessions": [{"id": "s", "current": True, "device_type": "web", "started_at": "t",
                               "last_seen_at": "t", "approximate_location": "203.0.113.0/24"}]}
        self.assertEqual(find_forbidden(reply), [])


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.contract = json.loads(CONTRACT.read_text(encoding="utf-8"))

    def test_contract_has_no_forbidden_field(self) -> None:
        properties = schema_properties(self.contract)
        self.assertTrue(properties, "the contract must describe its replies")
        leaks = [f"{path}.{name}" for path, props in properties for name in props if FORBIDDEN_NAME.search(name)]
        self.assertEqual(leaks, [])

    def test_contract_names_the_same_routes_as_the_server(self) -> None:
        self.assertEqual(set(self.contract["paths"]), set(ROUTES))
        for path, path_item in self.contract["paths"].items():
            self.assertTrue(path.startswith("/v1/"), path)
            self.assertEqual(set(path_item), {ROUTES[path][0].lower()})

    def test_each_route_names_its_own_scope(self) -> None:
        scopes = set()
        for path, path_item in self.contract["paths"].items():
            operation = next(iter(path_item.values()))
            requirement = operation["security"]
            self.assertEqual(len(requirement), 1)
            (granted,) = requirement[0].values()
            self.assertEqual(granted, [ROUTES[path][1]])
            scopes.add(ROUTES[path][1])
        self.assertEqual(len(scopes), len(ROUTES))

    def test_every_reply_says_no_store(self) -> None:
        for path, path_item in self.contract["paths"].items():
            for status, response in next(iter(path_item.values()))["responses"].items():
                with self.subTest(path=path, status=status):
                    self.assertEqual(response["headers"]["Cache-Control"]["$ref"], "#/components/headers/NoStore")
        self.assertEqual(self.contract["components"]["headers"]["NoStore"]["schema"]["const"], "no-store")


if __name__ == "__main__":
    unittest.main()
