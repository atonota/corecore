"""AJA-1753: access tests of the iyzico notification endpoint.

``tests/test_iyzico_webhook.py`` runs these tests with an in-memory ``frappe``. iyzico calls the
endpoint without a session, so the signature is the only proof of the caller.
"""

import json


class IyzicoWebhookAccessTests:
	def test_iyzico_webhook_guest_denied(self):
		# A guest without iyzico's signature is refused before anything is written.
		form = self.checkout()
		body = self.notification(form["token"], form["conversation_id"])
		self.fake.request.body = json.dumps(body).encode()
		self.fake.request.headers = {}

		with self.assertRaises(self.iyzico.InvalidSignatureError):
			self.billing.iyzico_webhook()

		self.assertEqual(self.fake.records.get(self.WEBHOOK, {}), {})
		self.assertEqual(self.charges(), [])

	def test_iyzico_webhook_foreign_data_denied(self):
		# A signed notification that names another payment's conversationId changes nothing.
		form = self.checkout()
		body = self.notification(form["token"], "another-teams-payment")

		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.post_webhook(body)

		self.assertEqual(self.charges(), [])
		self.assertEqual(self.payments()[form["conversation_id"]]["status"], "Pending")


class PlanCheckoutAccessTests:
	"""CC-P173: access tests of the plan checkout and the checkout status endpoints.

	``tests/test_cc_p173.py`` runs these tests. The team check is the one of every team endpoint:
	only a signed-in owner or admin of the team gets past it.
	"""

	def test_start_plan_checkout_guest_denied(self):
		# A request without a team admin session opens no payment and never reaches iyzico.
		self.customer.signed_in = False

		with self.assertRaises(PermissionError):
			self.start(plan=self.PLAN)

		self.assertEqual(self.fake.committed.get(self.PAYMENT, {}), {})
		self.assertEqual(self.server.calls, [])

	def test_start_plan_checkout_foreign_data_denied(self):
		# A team member who is not an admin cannot start a payment for the team.
		self.customer.admin = False

		with self.assertRaises(PermissionError):
			self.start(plan=self.PLAN)

		self.assertEqual(self.fake.committed.get(self.PAYMENT, {}), {})
		self.assertEqual(self.server.calls, [])

	def test_get_checkout_status_guest_denied(self):
		form = self.start(plan=self.PLAN)
		self.customer.signed_in = False

		with self.assertRaises(PermissionError):
			self.status(form["conversation_id"])

	def test_get_checkout_status_foreign_data_denied(self):
		# The admin of another team gets the same answer as for a payment that does not exist.
		form = self.start(plan=self.PLAN)
		self.customer.team = "team-b"

		with self.assertRaises(self.fake_frappe.DoesNotExistError):
			self.status(form["conversation_id"])


class StoredCardAccessTests:
	"""CC-P206: access tests of the stored card list and deletion endpoints.

	``tests/test_cc_p206.py`` runs these tests. Only a signed-in owner or admin of the card's own
	team may list or remove a stored card. Every refusal ends with 403 and sends nothing to iyzico.
	"""

	def test_list_stored_cards_guest_denied(self):
		self.finish_stored_card_checkout()
		self.customer.signed_in = False

		with self.assertRaises(PermissionError):
			self.list_cards()

	def test_list_stored_cards_foreign_data_denied(self):
		self.finish_stored_card_checkout()
		self.customer.team = "team-b"

		self.assertEqual(self.list_cards(), {"cards": []})

	def test_delete_stored_card_guest_denied(self):
		card_name = self.finish_stored_card_checkout()
		self.customer.signed_in = False

		with self.assertRaises(PermissionError):
			self.remove_card(card_name)

		self.assertIn(card_name, self.stored_cards())
		self.assertEqual(self.server.delete_calls, [])

	def test_delete_stored_card_foreign_data_denied(self):
		# Another team's member or admin gets 403 and never triggers an iyzico delete request.
		card_name = self.finish_stored_card_checkout()
		self.customer.team = "team-b"

		with self.assertRaises(PermissionError):
			self.remove_card(card_name)

		self.assertIn(card_name, self.stored_cards())
		self.assertEqual(self.server.delete_calls, [])
