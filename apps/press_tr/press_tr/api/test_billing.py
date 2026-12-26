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


class PaymentMethodsAccessTests:
	"""CC-P290: access tests of the payment method list.

	``tests/test_cc_p290.py`` runs these tests. Only a signed-in owner or admin of the team sees
	the methods that the team may pay with.
	"""

	def test_list_payment_methods_guest_denied(self):
		self.customer.signed_in = False

		with self.assertRaises(PermissionError):
			self.list_methods(market="TR")

	def test_list_payment_methods_foreign_data_denied(self):
		# A request that names another team is refused. The team comes only from the session.
		with self.assertRaises(PermissionError):
			self.list_methods(market="TR", team="team-b")


class PaddleWebhookAccessTests:
	"""CC-P357: access tests of the Paddle notification endpoint.

	``tests/test_cc_p357.py`` runs these tests. Paddle calls the endpoint without a session, so
	the ``Paddle-Signature`` header is the only proof of the caller.
	"""

	def test_paddle_webhook_guest_denied(self):
		# A guest without Paddle's signature is refused before anything is read or written.
		form = self.checkout()
		self.fake.request.body = self.notification(form["conversation_id"])
		self.fake.request.headers = {}

		with self.assertRaises(self.iyzico.InvalidSignatureError):
			self.billing.paddle_webhook()

		self.assertEqual(self.payments()[form["conversation_id"]]["status"], "Pending")
		self.assertEqual(self.periods(), {})

	def test_paddle_webhook_foreign_data_denied(self):
		# A signed notification that names another team's payment changes nothing.
		form = self.checkout()
		other = self.start(
			key="7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d", plan=self.PLAN, market="DE", method="card"
		)
		body = json.loads(self.notification(form["conversation_id"]))
		body["data"]["custom_data"]["conversation_id"] = other["conversation_id"]

		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.post_webhook(json.dumps(body).encode())

		self.assertEqual(self.periods(), {})
		self.assertEqual(self.payments()[other["conversation_id"]]["status"], "Pending")
