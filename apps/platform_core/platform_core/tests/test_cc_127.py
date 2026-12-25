# SPDX-License-Identifier: MIT
import asyncio
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, call, patch

from platform_core import sdk


class FieldInputTest(unittest.IsolatedAsyncioTestCase):
	def setUp(self):
		names = ["title", "note"]
		fields = [Obj(fieldname=name, fieldtype="Data", hidden=False, read_only=False) for name in names]
		meta = Obj(fields=fields, istable=False, custom=True)
		api = Obj(
			get_meta=lambda doctype: meta,
			readable=lambda metadata: set(names),
			writable=lambda metadata: set(names),
			is_personal=lambda field: False,
		)
		self.doc = Obj(doctype="Example", name="cc-127", modified="v1", title="Önce", save=Mock())
		self.frappe = Obj(
			session=Obj(user="member"),
			get_hooks=lambda *args: [],
			has_permission=Mock(return_value=True),
			conf={"sdk_ai_fields": {"Example": names}},
		)
		self.enterContext(patch.dict("sys.modules", {"frappe": self.frappe}))
		self.enterContext(patch("platform_core.ai.fields", api, create=True))
		self.provider = AsyncMock(side_effect=lambda field, text: text.upper())
		self.inputs = sdk.FieldSuggestions(self.doc, self.provider)

	async def test_five_keys_send_only_final_text(self):
		pending = []
		for text in ("b", "bu", "bur", "burs", "bursa"):
			pending.append(self.inputs.submit("title", text))
			await asyncio.sleep(0)
		self.provider.assert_not_awaited()
		results = await asyncio.gather(*pending)
		self.provider.assert_awaited_once_with("title", "bursa")
		self.assertEqual(
			[preview for preview in results if preview],
			[{"type": "text-preview", "field": "title", "text": "BURSA", "version": "v1"}],
		)
		self.assertEqual(self.doc.title, "Önce")
		self.doc.save.assert_not_called()

	async def test_late_first_response_cannot_replace_latest(self):
		started = asyncio.Event()
		release = asyncio.Event()

		async def provider(field, text):
			if text == "ilk":
				started.set()
				await release.wait()
			return text

		self.provider.side_effect = provider
		first = self.inputs.submit("title", "ilk")
		await asyncio.wait_for(started.wait(), 2)
		latest = await self.inputs.submit("title", "son")
		release.set()
		self.assertIsNone(await first)
		self.assertEqual(latest["text"], "son")

	async def test_clear_invalidates_only_that_field(self):
		title = self.inputs.submit("title", "ilk")
		note = self.inputs.submit("note", "not")
		self.assertIsNone(await self.inputs.submit("title", ""))
		self.assertIsNone(await title)
		self.assertEqual((await note)["text"], "NOT")
		self.assertEqual(self.provider.await_args_list, [call("note", "not")])

	async def test_access_revoked_while_waiting(self):
		pending = self.inputs.submit("title", "metin")
		self.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			await pending
		self.provider.assert_not_awaited()

	async def test_new_input_invalidates_reply_before_next_send(self):
		started = asyncio.Event()
		release = asyncio.Event()

		async def provider(field, text):
			started.set()
			await release.wait()
			return text

		self.provider.side_effect = provider
		first = self.inputs.submit("title", "ilk")
		await asyncio.wait_for(started.wait(), 2)
		latest = self.inputs.submit("title", "son")
		release.set()
		self.assertIsNone(await first)
		self.provider.assert_awaited_once_with("title", "ilk")
		self.assertEqual((await latest)["text"], "son")

	async def test_reply_requires_current_permission(self):
		async def revoke(field, text):
			self.frappe.has_permission.return_value = False
			return text

		self.provider.side_effect = revoke
		with self.assertRaises(PermissionError):
			await self.inputs.submit("title", "metin")
