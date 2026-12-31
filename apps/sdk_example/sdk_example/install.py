"""Install hook. Every step checks the site first, so a second run changes nothing."""

from __future__ import annotations

MANAGER_ROLE = "SDK Example Manager"


class RoleStore:
    """Reads and creates Role records on the current site."""

    def exists(self, role_name: str) -> bool:
        import frappe

        return bool(frappe.db.exists("Role", role_name))

    def create(self, role_name: str) -> None:
        import frappe

        frappe.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 1}).insert()


class AppInstaller:
    """Prepares a site for the app. The role store is passed in, so tests need no site."""

    def __init__(self, roles: RoleStore | None = None) -> None:
        self._roles = roles or RoleStore()

    def after_install(self) -> None:
        self.ensure_role(MANAGER_ROLE)

    def ensure_role(self, role_name: str) -> None:
        if not self._roles.exists(role_name):
            self._roles.create(role_name)


def after_install() -> None:
    AppInstaller().after_install()
