"""Regression coverage for mobile metadata and the Frappe store."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

try:
	import frappe
	from frappe.tests import IntegrationTestCase
except ModuleNotFoundError as exc:
	if exc.name != "frappe":
		raise
	frappe = None
else:
	from platform_core.mobile import store as storage
	from platform_core.mobile.retention import cleanup

if frappe is not None:

	class TestMobileStore(TestCase):
		def test_store_reads_sequence_without_acquiring_the_site_lock(self):
			db = Mock()
			db.get_value.return_value = SimpleNamespace(sequence=1, retention_floor=0)
			with patch.object(storage.frappe, "db", db):
				store = storage.MobileStore()
			self.assertEqual(store.sequence, 1)
			self.assertFalse(db.get_value.call_args.kwargs.get("for_update", False))

		def test_empty_batch_keeps_the_sequence_without_allocating(self):
			with patch.object(
				storage, "_sequence_row", return_value=SimpleNamespace(sequence=7, retention_floor=0)
			):
				store = storage.MobileStore()
			with patch.object(storage, "_reserve_sequences") as reserve:
				self.assertEqual(store.append_changes([]), 7)
			reserve.assert_not_called()

		def test_user_cleanup_removes_mobile_metadata(self):
			db = Mock()
			with (
				patch.object(storage.frappe, "db", db),
				patch.object(storage, "_select", return_value=[SimpleNamespace(name="installation")]),
			):
				storage.delete_user_state(SimpleNamespace(name="account"))
			self.assertEqual(
				[(c.args[0], c.args[1]) for c in db.delete.call_args_list],
				[
					("PLT Mobile Account State", {"account": "account"}),
					("PLT Mobile Change", {"target_installation": ["in", ["installation"]]}),
					("PLT Mobile Delivery", {"installation_id": ["in", ["installation"]]}),
					("PLT Mobile Installation", {"name": ["in", ["installation"]]}),
				],
			)

	class TestMobileStoreIntegration(IntegrationTestCase):
		def make_installation(self, account):
			identity = SimpleNamespace(account=account, scope="test", principal="test-principal")
			installation = str(uuid4())
			storage.MobileStore().install(identity, installation)
			return installation

		def test_batch_counter_and_events_roll_back_together(self):
			store = storage.MobileStore()
			start = store.sequence
			isolation = frappe.db.sql("SELECT @@SESSION.innodb_snapshot_isolation")
			record_ids = [str(uuid4()), str(uuid4())]
			changes = [("fixture", record_id, "upsert") for record_id in record_ids]
			frappe.db.savepoint("before_mobile_batch")
			try:
				self.assertEqual(store.append_changes(changes), start + 2)
				self.assertEqual(frappe.db.sql("SELECT @@SESSION.innodb_snapshot_isolation"), isolation)
				events = store.read_events(str(uuid4()), start, start + 2, 2)
				self.assertEqual([event.sequence for event in events], [start + 1, start + 2])
				self.assertEqual([event.record_id for event in events], record_ids)
			finally:
				frappe.db.rollback(save_point="before_mobile_batch")

			fresh = storage.MobileStore()
			self.assertEqual(fresh.sequence, start)
			self.assertEqual(fresh.read_events(str(uuid4()), start, start + 2, 2), [])

		def test_exhausted_counter_restores_snapshot_setting(self):
			store = storage.MobileStore()
			isolation = frappe.db.sql("SELECT @@SESSION.innodb_snapshot_isolation")
			frappe.db.savepoint("before_mobile_counter_limit")
			try:
				frappe.db.set_value(
					storage.SEQUENCE_DOCTYPE, storage.SEQUENCE_NAME, "sequence", 2_147_483_647
				)
				with self.assertRaises(storage.MobileError) as error:
					store.append_change("fixture", str(uuid4()), "upsert")
				self.assertEqual(error.exception.code, "mobile_sequence_exhausted")
				self.assertEqual(frappe.db.sql("SELECT @@SESSION.innodb_snapshot_isolation"), isolation)
			finally:
				frappe.db.rollback(save_point="before_mobile_counter_limit")

		def test_cleanup_removes_only_deliveries_for_revoked_installations(self):
			revoked = self.make_installation("Administrator")
			active = self.make_installation("Administrator")
			store = storage.MobileStore()
			record_id = str(uuid4())
			for installation in (revoked, active):
				store.record_delivery(installation, "fixture", record_id)
			frappe.db.set_value("PLT Mobile Installation", revoked, "revoked", 1)

			preview = cleanup(dry_run=True)
			self.assertTrue(store.may_have_delivered(revoked, "fixture", record_id))
			result = cleanup()
			self.assertFalse(store.may_have_delivered(revoked, "fixture", record_id))
			self.assertTrue(store.may_have_delivered(active, "fixture", record_id))
			self.assertGreaterEqual(preview["eligible_deliveries"], 1)
			self.assertEqual(preview["deliveries_removed"], 0)
			self.assertEqual(result["deliveries_removed"], preview["eligible_deliveries"])
			self.assertTrue(frappe.db.exists("PLT Mobile Installation", revoked))

		def test_delivery_audit_is_due_at_300_seconds(self):
			installation = self.make_installation("Administrator")
			store = storage.MobileStore()
			finished_at = 1_700_000_000
			self.assertTrue(store.audit_due(installation, finished_at))
			store.finish_audit(installation, finished_at)
			self.assertFalse(store.audit_due(installation, finished_at + 299))
			self.assertTrue(store.audit_due(installation, finished_at + 300))

		def test_second_access_loss_emits_a_new_targeted_removal(self):
			installation = self.make_installation("Administrator")
			store = storage.MobileStore()
			record_type, record_id = "fixture", str(uuid4())
			store.record_delivery(installation, record_type, record_id)
			store.reconcile_deliveries({}, installation, "Administrator", None)
			first = store.sequence

			store.record_delivery(installation, record_type, record_id)
			store.reconcile_deliveries({}, installation, "Administrator", None)
			second = store.sequence

			self.assertGreater(second, first)
			rows = frappe.get_all(
				"PLT Mobile Change",
				filters={"target_installation": installation, "record_id": record_id, "kind": "remove"},
				pluck="sequence",
				order_by="sequence",
			)
			self.assertEqual(rows, [first, second])

		def test_user_deletion_removes_installation_delivery_and_targeted_change(self):
			user = frappe.get_doc(
				{
					"doctype": "User",
					"email": f"mobile-{uuid4().hex}@example.test",
					"first_name": "Test",
					"send_welcome_email": 0,
				}
			).insert()
			storage.insert_metadata("PLT Mobile Account State", account=user.name, revoked_through="0")
			installation = self.make_installation(user.name)
			other_installation = self.make_installation("Administrator")
			store = storage.MobileStore()
			record_id = str(uuid4())
			store.record_delivery(installation, "fixture", record_id)
			store.record_delivery(other_installation, "fixture", record_id)
			store.append_change("fixture", record_id, "remove", target_installation=installation)
			store.append_change("fixture", record_id, "remove", target_installation=other_installation)

			frappe.delete_doc("User", user.name)

			self.assertFalse(frappe.db.exists("PLT Mobile Account State", {"account": user.name}))
			self.assertFalse(frappe.db.exists("PLT Mobile Installation", installation))
			self.assertFalse(frappe.db.exists("PLT Mobile Delivery", {"installation_id": installation}))
			self.assertFalse(frappe.db.exists("PLT Mobile Change", {"target_installation": installation}))
			self.assertTrue(frappe.db.exists("PLT Mobile Installation", other_installation))
			self.assertTrue(frappe.db.exists("PLT Mobile Delivery", {"installation_id": other_installation}))
			self.assertTrue(
				frappe.db.exists("PLT Mobile Change", {"target_installation": other_installation})
			)
