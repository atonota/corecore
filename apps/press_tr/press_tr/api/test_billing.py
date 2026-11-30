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
		self.fake.request.data = json.dumps(body).encode()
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
