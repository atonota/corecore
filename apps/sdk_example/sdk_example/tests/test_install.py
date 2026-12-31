"""The install hook can run more than once on the same site."""

import unittest

from sdk_example.install import MANAGER_ROLE, AppInstaller


class MemoryRoles:
    def __init__(self) -> None:
        self.names: list[str] = []

    def exists(self, role_name: str) -> bool:
        return role_name in self.names

    def create(self, role_name: str) -> None:
        if role_name in self.names:
            raise AssertionError("duplicate role " + role_name)
        self.names.append(role_name)


class TestInstall(unittest.TestCase):
    def test_after_install_creates_the_manager_role(self) -> None:
        roles = MemoryRoles()
        AppInstaller(roles).after_install()
        self.assertEqual(roles.names, [MANAGER_ROLE])

    def test_second_run_changes_nothing(self) -> None:
        roles = MemoryRoles()
        AppInstaller(roles).after_install()
        AppInstaller(roles).after_install()
        self.assertEqual(roles.names, [MANAGER_ROLE])
