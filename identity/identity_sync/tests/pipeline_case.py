# SPDX-License-Identifier: MIT
"""Shared setup of the end-to-end pipeline tests in `test_pipeline`."""

from __future__ import annotations

import unittest

from identity_sync.events import Event

from .fakes import ORG_ID, SUBJECT, Stack, keycloak_user


def event(type_: str = "VERIFY_EMAIL", kind: str = "user", id_: str = "e-1", org: str | None = None) -> Event:
    return Event(id=id_, kind=kind, type=type_, realm="platform", time=1, user_id=SUBJECT, organization_id=org)


class PipelineCase(unittest.TestCase):
    def setUp(self) -> None:
        self.stack = Stack()
        self.addCleanup(self.stack.close)
        self.org = {"id": ORG_ID, "name": "tenant1", "alias": "tenant1"}

    def add_member(self, **overrides: object) -> None:
        self.stack.keycloak.add_user(keycloak_user(**overrides), [self.org])
