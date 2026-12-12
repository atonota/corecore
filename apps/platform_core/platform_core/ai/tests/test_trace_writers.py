"""G-90: failed action and proposal inserts leave no conversation events."""

import unittest
from unittest.mock import MagicMock, patch

from platform_core.ai import store
from platform_core.model_gateway import api


class TraceWriterTests(unittest.TestCase):
	def test_retry_registers_only_the_successful_insert(self):
		digest = "a" * 64
		for kind, write in (("action", store.insert_log), ("proposal", store.insert_proposal)):
			with self.subTest(kind=kind):
				doc = MagicMock()
				doc.name = "retry-row"
				doc.insert.side_effect = [ValueError("insert failed"), None]
				with (
					patch.object(store.frappe, "get_doc", return_value=doc) as get_doc,
					patch.object(api, "store_reference", side_effect=["ref-first", "ref-retry"]),
					patch.object(api, "register_event") as register,
				):
					with self.assertRaisesRegex(ValueError, "insert failed"):
						write({"session_id": digest})
					register.assert_not_called()
					write({"session_id": digest})
					self.assertEqual(get_doc.call_args.args[0]["session_id"], "ref-retry")
					register.assert_called_once_with(digest, "ref-retry", kind, doc.name)
