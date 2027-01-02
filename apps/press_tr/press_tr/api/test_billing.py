"""AJA-1753: access tests of the iyzico notification endpoint.

``tests/test_iyzico_webhook.py`` runs these tests with an in-memory ``frappe``. iyzico calls the
endpoint without a session, so the signature is the only proof of the caller.
"""

import json
import uuid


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


class ReconcilePaymentsAccessTests:
	"""CC-P205: only an operator starts the reconciliation. ``tests/test_cc_p205.py`` runs these."""

	def test_reconcile_payments_guest_denied(self):
		# A caller without a session has no role. Nothing is asked from iyzico or written.
		name = self.waiting_payment()
		self.fake.roles = set()

		with self.assertRaises(PermissionError):
			self.billing.reconcile_payments()

		self.assertEqual(self.payments()[name]["status"], "Pending")
		self.assertEqual(self.server.count(self.server.RETRIEVE), 0)

	def test_reconcile_payments_foreign_data_denied(self):
		# A signed-in panel user of another team may not settle this team's payment.
		name = self.waiting_payment()
		self.fake.roles = {"Press Admin"}

		with self.assertRaises(PermissionError):
			self.billing.reconcile_payments()

		self.assertEqual(self.payments()[name]["status"], "Pending")
		self.assertEqual(self.charges(), [])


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


class EInvoiceAccessTests:
	"""CC-P212: access tests of the e-invoice result and the e-invoice PDF endpoints.

	``tests/test_cc_p212.py`` runs these tests. The operations site has no session: the signature
	is the only proof of the caller. The PDF endpoint has the team check of every team endpoint.
	"""

	def test_record_e_invoice_result_guest_denied(self):
		# A caller without the signature gets 401 before any record is read or written.
		with self.assertRaises(self.signature_error) as refused:
			self.send(self.result_body(), {})

		self.assertEqual(refused.exception.http_status_code, 401)
		self.assertInvoiceUnchanged()

	def test_record_e_invoice_result_foreign_data_denied(self):
		# A result signed with another key cannot write to a Press invoice.
		raw = self.result_body()

		with self.assertRaises(self.signature_error):
			self.send(raw, self.signed_headers(raw, key="another-test-key-0123456789abcdef0123"))

		self.assertInvoiceUnchanged()

	def test_download_e_invoice_pdf_guest_denied(self):
		self.approve()
		self.customer.signed_in = False

		with self.assertRaises(PermissionError):
			self.download()

	def test_download_e_invoice_pdf_foreign_data_denied(self):
		# The admin of another team gets the same answer as for an invoice without a PDF.
		self.approve()
		self.customer.team = "team-b"

		with self.assertRaises(self.frappe.DoesNotExistError):
			self.download()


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


class InstallmentAccessTests:
	"""CC-P209: access tests of the installment options endpoint.

	``tests/test_cc_p209.py`` runs these tests. Only a signed-in owner or admin of a team may ask,
	and only for an open, paid self service plan. Every refusal sends nothing to iyzico.
	"""

	def test_get_installment_options_guest_denied(self):
		# A request without a team admin session never reaches iyzico.
		self.customer.signed_in = False

		with self.assertRaises(PermissionError):
			self.options()

		self.assertEqual(self.server.installment_calls(), [])

	def test_get_installment_options_foreign_data_denied(self):
		# The Enterprise plan is agreed with one customer. Its price is not open to other teams.
		self.fake.records["Site Plan"]["press-tr-enterprise"] = {"enabled": 1, "price_try": 90000}

		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.options(plan="press-tr-enterprise")

		# A team member who is not an owner or admin gets 403 for an open plan too.
		self.customer.admin = False
		with self.assertRaises(PermissionError):
			self.options()

		self.assertEqual(self.server.installment_calls(), [])


class PendingPaymentMetricsAccessTests:
	"""CC-P352: only the press-metrics service token reads the waiting payment count.

	``tests/test_cc_p352.py`` runs these tests with an in-memory ``frappe``.
	"""

	def test_pending_payment_metrics_guest_denied(self):
		# A request without a token gets 403, also when the auth hook did not run.
		form = self.checkout()
		self.wait(form["conversation_id"], self.LONG_WAIT)

		self.assertEqual(self.send()[0], 403)
		self.assertEqual(self.send(auth_hook=False)[0], 403)
		self.assertEqual(self.fake.records[self.PAYMENT][form["conversation_id"]]["status"], "Pending")

	def test_pending_payment_metrics_foreign_data_denied(self):
		# A token of another client, a browser session or a query field reads no count.
		refused = {
			"identity-sync token": {"bearer": "signed-identity-sync"},
			"unsigned token": {"bearer": "press-metrics"},
			"browser session": {"cookie_sid": "browser-session"},
			"browser session with token": {"bearer": "signed-press-metrics", "cookie_sid": "browser-session"},
			"foreign field": {"bearer": "signed-press-metrics", "query": {"team": "team-a"}},
		}
		for case, request in refused.items():
			with self.subTest(case=case):
				self.assertEqual(self.send(**request)[0], 403)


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
		# A signed notification of team A that names team B's payment changes nothing.
		form = self.checkout()
		self.fake.records["Team"]["team-b"] = {
			"user": "other@example.test",
			"billing_address": "address-b",
			"country": "Germany",
		}
		self.fake.records["Address"]["address-b"] = {"country": "Germany"}
		self.fake.commit()
		self.customer.team = "team-b"
		other = self.start(key=str(uuid.uuid4()), plan=self.PLAN, market="DE", method="card")
		self.assertEqual(self.payments()[other["conversation_id"]]["team"], "team-b")
		body = json.loads(self.notification(form["conversation_id"]))
		body["data"]["custom_data"]["conversation_id"] = other["conversation_id"]

		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.post_webhook(json.dumps(body).encode())

		self.assertEqual(self.periods(), {})
		self.assertEqual(self.payments()[other["conversation_id"]]["status"], "Pending")


class YooKassaWebhookAccessTests:
	"""CC-P344: access tests of the YooKassa notice endpoint.

	``tests/test_cc_p344.py`` runs these tests. YooKassa's notice comes without a session, so the
	``X-YooKassa-Signature`` header is the only proof of the caller.
	"""

	def test_yookassa_webhook_guest_denied(self):
		# A guest without a valid signature is refused before anything is read or written.
		form = self.checkout(market="RU", method="card")
		raw = self.notice(form["conversation_id"])
		wrong = ("", "t=1,v1=" + "0" * 64, self.sign(raw, self.OTHER_SECRET))

		for signature in wrong:
			with self.subTest(signature=signature), self.assertRaises(self.iyzico.InvalidSignatureError):
				self.post_notice(raw, signature=signature)

		self.assertEqual(self.payments()[form["conversation_id"]]["status"], "Pending")
		self.assertEqual(self.periods(), {})

	def test_yookassa_webhook_foreign_data_denied(self):
		# A signed notice that names another payment's YooKassa id changes nothing.
		form = self.checkout(market="RU", method="card")
		other = self.checkout(key=self.OTHER_REQUEST_ID, market="RU", method="card")
		body = json.loads(self.notice(form["conversation_id"]))
		body["object"]["id"] = self.payments()[other["conversation_id"]]["token"]

		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.post_notice(json.dumps(body).encode())

		self.assertEqual(self.periods(), {})
		self.assertEqual(self.payments()[other["conversation_id"]]["status"], "Pending")
