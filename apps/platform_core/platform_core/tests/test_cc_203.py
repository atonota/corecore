# SPDX-License-Identifier: MIT
"""CC-203: a “Tenant Admin” gives only rights that the admin holds.

The tests call `platform_core.api.identity.set_user_role_profiles`, the panel's entry point.
The real `api.identity` and `identity.user_admin` code runs on the in-memory site of the CC-33 tests.
Each test builds its own site, so the two examples share no data. All people are made up.

CC-203-A: the admin holds the read right of a DocType and gives a profile with that right.
The limited role is given. CC-203-B: the profile also gives a write right that the admin lacks.
The change is refused and the member keeps the earlier roles.
"""

import unittest

from platform_core.tests.test_cc_33 import (
	EDITOR_PROFILE,
	EDITOR_ROLE,
	MEMBER,
	MEMBER_PROFILE,
	MEMBER_ROLE,
	SECOND_ADMIN,
	SYSTEM_MANAGER,
	TENANT_ADMIN,
	LastTenantAdminCase,
	user_admin,
)

NOTE = "CC203 Note"
READER_PROFILE = "CC203 Reader Profile"
READER_ROLE = "CC203 Reader"


def _right(role: str, **rights) -> dict:
	return {"parent": NOTE, "role": role, **rights}


class TestCC203(LastTenantAdminCase):
	def setUp(self):
		super().setUp()
		self.site.profiles[READER_PROFILE] = {READER_ROLE}
		# The admin may read the notes. The admin may not change them.
		self.site.docperms = [
			_right(TENANT_ADMIN, read=1, select=1),
			_right(READER_ROLE, read=1),
			_right(EDITOR_ROLE, read=1, write=1),
		]

	def test_cc_203_a_admin_gives_a_read_right_it_holds(self):
		"""CC-203-A: the admin gives the read right it holds. The limited role is given."""
		changed = self.call(SECOND_ADMIN, MEMBER, [READER_PROFILE])

		self.assertEqual(changed, {"user": MEMBER, "role_profiles": [READER_PROFILE], "roles": [READER_ROLE]})
		self.assertEqual(self.site.users[MEMBER]["roles"], {READER_ROLE})

	def test_cc_203_b_admin_cannot_give_a_write_right_it_lacks(self):
		"""CC-203-B: the admin lacks the write right. The change is refused and nothing widens."""
		with self.assertRaises(user_admin.frappe.PermissionError) as refused:
			self.call(SECOND_ADMIN, MEMBER, [EDITOR_PROFILE])

		self.assertEqual(refused.exception.http_status_code, 403)
		self.assertIn("write", str(refused.exception))
		self.assertEqual(self.site.users[MEMBER]["roles"], {MEMBER_ROLE})
		self.assertEqual(self.site.users[MEMBER]["role_profiles"], [MEMBER_PROFILE])

	def test_cc_203_custom_rows_replace_the_standard_rows(self):
		"""Frappe uses only the Custom DocPerm rows of a DocType that has them (get_valid_perms)."""
		self.site.custom_docperms = [_right(TENANT_ADMIN, read=1, write=1), _right(EDITOR_ROLE, read=1)]

		changed = self.call(SECOND_ADMIN, MEMBER, [EDITOR_PROFILE])

		self.assertEqual(changed["roles"], [EDITOR_ROLE])

	def test_cc_203_owner_only_right_does_not_cover_a_full_right(self):
		"""A right the admin holds only on own records does not cover the same right on every record."""
		self.site.docperms = [_right(TENANT_ADMIN, read=1, if_owner=1), _right(READER_ROLE, read=1)]

		with self.assertRaises(user_admin.frappe.PermissionError):
			self.call(SECOND_ADMIN, MEMBER, [READER_PROFILE])

		self.assertEqual(self.site.users[MEMBER]["roles"], {MEMBER_ROLE})

	def test_cc_203_higher_level_right_needs_the_same_level(self):
		"""A level 1 right is a separate right. A level 0 right of the admin does not cover it."""
		self.site.docperms.append(_right(READER_ROLE, read=1, permlevel=1))

		with self.assertRaises(user_admin.frappe.PermissionError):
			self.call(SECOND_ADMIN, MEMBER, [READER_PROFILE])

	def test_cc_203_system_manager_is_not_limited(self):
		"""A System Manager manages every right of the site. The rule limits the “Tenant Admin” only."""
		changed = self.call(SYSTEM_MANAGER, MEMBER, [EDITOR_PROFILE])

		self.assertEqual(changed["roles"], [EDITOR_ROLE])


if __name__ == "__main__":
	unittest.main()
