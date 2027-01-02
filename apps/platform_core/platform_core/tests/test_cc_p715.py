# SPDX-License-Identifier: MIT
"""CC-P715 (Utopia HYB-SDK02): keep record identity across a provider switch and its rollback."""

from __future__ import annotations

import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
if str(PACKAGE_ROOT) not in sys.path:
	sys.path.insert(0, str(PACKAGE_ROOT))

from platform_core.sdk.provider_switch import (
	PERMITTED_ROLE,
	UNPERMITTED_ROLE,
	ProductionSwitchRefusedError,
	ProviderSwitch,
	ReferenceRecord,
	SwitchHaltedError,
	SwitchPermissionError,
)

TENANT_A = "sdk02-a.localhost"
TENANT_B = "sdk02-b.localhost"


class _FakeProvider:
	"""Reference provider stand-in; each provider mints its own reference for a record identity."""

	def __init__(self, name: str, *, drop_roles: bool = False, fail_after: int | None = None) -> None:
		self.name, self.drop_roles, self.fail_after = name, drop_roles, fail_after
		self.rows: dict[tuple[str, str], ReferenceRecord] = {}
		self.writes = 0

	def read_records(self, tenant_id: str) -> tuple[ReferenceRecord, ...]:
		return tuple(row for (tenant, _record_id), row in sorted(self.rows.items()) if tenant == tenant_id)

	def put_record(self, record: ReferenceRecord) -> ReferenceRecord:
		if self.fail_after is not None and self.writes >= self.fail_after:
			raise ConnectionError("provider connection dropped")
		self.writes += 1
		key = (record.tenant_id, record.record_id)
		reference = self.rows[key].reference if key in self.rows else f"{self.name}-{len(self.rows) + 1}"
		stored = replace(record, reference=reference, roles=frozenset() if self.drop_roles else record.roles)
		self.rows[key] = stored
		return stored


def _trial_site(environment: str = "trial", frappe_version: str = "16.68.0", license_name: str = "MIT"):
	return SimpleNamespace(
		__version__=frappe_version,
		conf={"site_environment": environment},
		flags=SimpleNamespace(in_test=environment == "trial"),
		get_hooks=lambda hook, app_name=None: [license_name],
	)


INVOICE = ReferenceRecord(
	TENANT_A, "invoice-1", "", links=("customer-1",), roles=frozenset({"Accounts"}), version=3
)


def _seed(switch: ProviderSwitch, tenant: str) -> None:
	switch.save(ReferenceRecord(tenant, "customer-1", "", roles=frozenset({"Sales User"})))
	switch.save(replace(INVOICE, tenant_id=tenant))


def _switch(old: _FakeProvider, new: _FakeProvider, roles=(PERMITTED_ROLE,), runtime=None) -> ProviderSwitch:
	switch = ProviderSwitch(
		(old, new), {TENANT_A: old.name, TENANT_B: old.name}, roles=roles, runtime=runtime or _trial_site()
	)
	_seed(switch, TENANT_A)
	_seed(switch, TENANT_B)
	return switch


def _identity(rows) -> set:
	return {(r.record_id, r.links, r.roles, r.version) for r in rows}


class ProviderSwitchTest(unittest.TestCase):
	def test_invalid_provider_rows_are_never_collapsed_or_copied_between_tenants(self):
		for invalid in ("duplicate", "foreign"):
			for stage in ("source", "before", "after"):
				old, new = _FakeProvider("old"), _FakeProvider("new")
				switch = _switch(old, new)
				provider = old if stage == "source" else new
				read = provider.read_records

				def invalid_rows(tenant_id):
					rows = read(tenant_id)
					if stage == "after" and not new.writes:
						return rows
					if invalid == "foreign":
						return (*rows, replace(INVOICE, tenant_id=TENANT_B))
					return (*rows, INVOICE, INVOICE)

				provider.read_records = invalid_rows
				with self.subTest(invalid=invalid, stage=stage), self.assertRaises(SwitchHaltedError):
					switch.switch(TENANT_A, "new")
				self.assertIs(switch.writer(TENANT_A), old)

	def test_repeated_switch_does_not_replace_the_rollback_target(self):
		switch = _switch(_FakeProvider("old"), _FakeProvider("new"))
		switch.switch(TENANT_A, "new")
		with self.assertRaises(SwitchHaltedError):
			switch.switch(TENANT_A, "new")
		self.assertEqual(switch.rollback(TENANT_A)["to"], "old")

	def test_write_during_transfer_reaches_the_final_writer(self):
		old, new = _FakeProvider("old"), _FakeProvider("new")
		switch = _switch(old, new)
		entered, resume, saving = Event(), Event(), Event()
		put = new.put_record

		def hold_transfer(record):
			entered.set()
			if not resume.wait(5):
				raise TimeoutError("Transfer did not resume.")
			return put(record)

		def save_updated_invoice():
			saving.set()
			return switch.save(replace(INVOICE, version=4))

		new.put_record = hold_transfer
		with ThreadPoolExecutor(max_workers=2) as pool:
			transfer = pool.submit(switch.switch, TENANT_A, "new")
			try:
				self.assertTrue(entered.wait(5))
				write = pool.submit(save_updated_invoice)
				self.assertTrue(saving.wait(5))
			finally:
				resume.set()
			transfer.result()
			write.result()
		self.assertEqual(new.rows[TENANT_A, "invoice-1"].version, 4)
		switch.rollback(TENANT_A)
		self.assertEqual(old.rows[TENANT_A, "invoice-1"].version, 4)

	def test_cc_p715_a_forward_and_rollback_keep_identity_links_roles_and_version(self) -> None:
		old, new = _FakeProvider("old"), _FakeProvider("new")
		switch = _switch(old, new)
		before = _identity(old.read_records(TENANT_A))

		report = switch.switch(TENANT_A, "new")
		self.assertEqual((report["from"], report["to"], report["count"]), ("old", "new", 2))
		self.assertEqual(report["profile"]["frappe_version"], "16.68.0")
		self.assertEqual(report["mapping"]["customer-1"], ("old-1", "new-1"))
		self.assertEqual(_identity(new.read_records(TENANT_A)), before)
		self.assertEqual(switch.writer(TENANT_A).name, "new")
		self.assertEqual(switch.writer(TENANT_B).name, "old")
		self.assertEqual(new.read_records(TENANT_B), ())

		# Only the writer receives new writes; the old provider keeps its copy and is not deleted.
		switch.save(replace(INVOICE, version=4))
		self.assertEqual(len(old.read_records(TENANT_A)), 2)
		self.assertEqual({r.version for r in old.read_records(TENANT_A)}, {1, 3})

		back = switch.rollback(TENANT_A)
		self.assertEqual((back["from"], back["to"], back["count"]), ("new", "old", 2))
		self.assertEqual(back["mapping"]["invoice-1"], ("new-2", "old-2"))
		self.assertEqual(_identity(old.read_records(TENANT_A)), _identity(new.read_records(TENANT_A)))
		self.assertEqual({r.version for r in old.read_records(TENANT_A)}, {1, 4})
		self.assertEqual(switch.writer(TENANT_A).name, "old")
		self.assertEqual(len(new.read_records(TENANT_A)), 2)

	def test_cc_p715_b_unmatched_record_role_gap_partial_transfer_and_refusals_halt(self) -> None:
		cases = {
			"unmatched_record": (
				_FakeProvider("new"),
				lambda new: new.rows.setdefault((TENANT_A, "ghost-9"), replace(INVOICE, record_id="ghost-9")),
			),
			"permission_mismatch": (_FakeProvider("new", drop_roles=True), lambda new: None),
			"partial_transfer": (_FakeProvider("new", fail_after=1), lambda new: None),
		}
		for reason, (new, prepare) in cases.items():
			with self.subTest(reason=reason):
				old = _FakeProvider("old")
				switch = _switch(old, new)
				prepare(new)
				with self.assertRaises(SwitchHaltedError) as halted:
					switch.switch(TENANT_A, "new")
				self.assertEqual(halted.exception.reason, reason)
				self.assertEqual(switch.writer(TENANT_A).name, "old")
				self.assertEqual(len(old.read_records(TENANT_A)), 2)

		viewer = _switch(_FakeProvider("old"), _FakeProvider("new"), roles=(UNPERMITTED_ROLE,))
		with self.assertRaises(SwitchPermissionError):
			viewer.switch(TENANT_A, "new")
		with self.assertRaises(SwitchPermissionError):
			viewer.rollback(TENANT_A)
		self.assertEqual(viewer.writer(TENANT_A).name, "old")

		for runtime in (
			_trial_site("production"),
			_trial_site("unknown"),
			_trial_site(frappe_version="15.40.0"),
			_trial_site(frappe_version="16.55.0"),
			_trial_site(license_name="AGPL-3.0"),
		):
			new = _FakeProvider("new")
			with self.assertRaises(ProductionSwitchRefusedError):
				_switch(_FakeProvider("old"), new, runtime=runtime).switch(TENANT_A, "new")
			self.assertEqual(new.writes, 0)


if __name__ == "__main__":
	unittest.main()
