# SPDX-License-Identifier: AGPL-3.0
"""CC-P202: billing operator bank transfer recording and manual credit allocation.

Implements section 9 of ``contracts/idempotency.md`` and manual credit allocation for registered
human operators who hold the ``Press Ops Billing`` role.
"""

import html
import math
import re
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, InvalidOperation

import frappe
from frappe import _

BILLING_OPERATOR_ROLE = "Press Ops Billing"
BANK_TRANSFER_DOCTYPE = "PTR Bank Transfer"
BALANCE_TRANSACTION_DOCTYPE = "Balance Transaction"
DEFAULT_CURRENCY = "TRY"
BANK_TRANSFER_CREDIT_SOURCE = "Prepaid Credits"
ALLOWED_CREDIT_SOURCES = (
	"Prepaid Credits",
	"Free Credits",
	"Transferred Credits",
	"Discount",
	"Referral Bonus",
	"Marketplace Consumption",
)
MONEY_QUANTUM = Decimal("0.01")
MAX_MONEY = Decimal("999999999999.99")
DECIMAL_TEXT = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?")
CURRENCY_CODE = re.compile(r"[A-Z]{3}")
MAX_IDENTIFIER_LENGTH = 140
MAX_REASON_LENGTH = 1000
INSERT_SAVEPOINT = "ptr_bank_transfer_insert"


class BankReferenceConflictError(frappe.ValidationError):
	"""The same receiving bank account and reference arrived with different transfer details."""

	http_status_code = 422


def require_team_name(raw_team: str | None) -> str:
	if not isinstance(raw_team, str):
		frappe.throw(_("Choose the team that receives the credit.", context="press_tr"), frappe.ValidationError)
	cleaned = raw_team.strip()
	if not cleaned or len(cleaned) > MAX_IDENTIFIER_LENGTH:
		frappe.throw(_("Choose the team that receives the credit.", context="press_tr"), frappe.ValidationError)
	return cleaned


def require_bank_account(raw_account: str | None) -> str:
	if not isinstance(raw_account, str):
		frappe.throw(_("Enter a valid bank account identifier.", context="press_tr"), frappe.ValidationError)
	cleaned = raw_account.strip()
	if not cleaned or len(cleaned) > MAX_IDENTIFIER_LENGTH:
		frappe.throw(_("Enter a valid bank account identifier.", context="press_tr"), frappe.ValidationError)
	return cleaned


def normalize_bank_reference(raw_reference: str | None) -> str:
	if not isinstance(raw_reference, str):
		frappe.throw(_("Enter a valid bank transfer reference.", context="press_tr"), frappe.ValidationError)
	normalized = raw_reference.strip().upper()
	if not normalized or len(normalized) > MAX_IDENTIFIER_LENGTH:
		frappe.throw(_("Enter a valid bank transfer reference.", context="press_tr"), frappe.ValidationError)
	return normalized


def require_reason(raw_reason: str | None) -> str:
	if not isinstance(raw_reason, str):
		frappe.throw(_("Enter a reason for this financial action.", context="press_tr"), frappe.ValidationError)
	cleaned = raw_reason.strip()
	if not cleaned or len(cleaned) > MAX_REASON_LENGTH:
		frappe.throw(_("Enter a reason for this financial action.", context="press_tr"), frappe.ValidationError)
	return cleaned


def require_credit_source(raw_source: str | None) -> str:
	if not isinstance(raw_source, str):
		frappe.throw(_("Choose a valid credit source.", context="press_tr"), frappe.ValidationError)
	cleaned = raw_source.strip()
	if cleaned not in ALLOWED_CREDIT_SOURCES:
		frappe.throw(_("Choose a valid credit source.", context="press_tr"), frappe.ValidationError)
	return cleaned


def normalize_currency(raw_currency: str | None) -> str:
	chosen = DEFAULT_CURRENCY if raw_currency is None else raw_currency
	if not isinstance(chosen, str):
		frappe.throw(_("Enter a valid three-letter currency code.", context="press_tr"), frappe.ValidationError)
	normalized = chosen.strip().upper()
	if not CURRENCY_CODE.fullmatch(normalized):
		frappe.throw(_("Enter a valid three-letter currency code.", context="press_tr"), frappe.ValidationError)
	return normalized


def parse_positive_amount(raw_amount) -> Decimal:
	if isinstance(raw_amount, bool) or raw_amount is None:
		frappe.throw(
			_("Enter a positive amount with at most two decimal places.", context="press_tr"),
			frappe.ValidationError,
		)
	parsed: Decimal | None = None
	if isinstance(raw_amount, str):
		cleaned = raw_amount.strip()
		if DECIMAL_TEXT.fullmatch(cleaned):
			parsed = Decimal(cleaned)
	elif isinstance(raw_amount, Decimal):
		if raw_amount.is_finite() and raw_amount.as_tuple().exponent >= -2:
			parsed = raw_amount
	elif isinstance(raw_amount, int):
		parsed = Decimal(raw_amount)
	elif isinstance(raw_amount, float):
		if math.isfinite(raw_amount) and raw_amount > 0:
			float_text = str(raw_amount)
			if DECIMAL_TEXT.fullmatch(float_text):
				parsed = Decimal(float_text)
	if parsed is None or parsed <= Decimal("0.00") or parsed > MAX_MONEY:
		frappe.throw(
			_("Enter a positive amount with at most two decimal places.", context="press_tr"),
			frappe.ValidationError,
		)
	return parsed.quantize(MONEY_QUANTUM)


def stored_money(stored_amount) -> Decimal:
	try:
		return Decimal(str(stored_amount)).quantize(MONEY_QUANTUM)
	except (InvalidOperation, TypeError, ValueError):
		return Decimal("0.00")


def format_operator_comment(operator_user: str, reason: str) -> str:
	escaped_operator = html.escape(operator_user, quote=True)
	escaped_reason = html.escape(reason, quote=True)
	return f"Operator: {escaped_operator}\nReason: {escaped_reason}"


class OperatorAuthorizer:
	"""Verifies that the active session belongs to a registered human billing operator."""

	def __init__(self, framework, operator_policy):
		self._framework = framework
		self._operator_policy = operator_policy

	def deny(self) -> None:
		self._framework.throw(
			_("Financial changes require a billing operator.", context="press_tr"),
			self._framework.PermissionError,
		)

	def require_billing_operator(self) -> str:
		actor = getattr(getattr(self._framework, "session", None), "user", None)
		if not isinstance(actor, str) or actor in {"Guest", "Administrator"}:
			self.deny()
		if actor in self._operator_policy.service_users():
			self.deny()
		registered = self._operator_policy.accounts()
		if actor not in registered:
			self.deny()
		binding = registered[actor]
		if not isinstance(binding, dict) or not binding.get("issuer") or not binding.get("subject"):
			self.deny()
		roles = set(self._framework.get_roles(actor))
		if (
			BILLING_OPERATOR_ROLE not in roles
			or "System Manager" in roles
			or self._operator_policy.SERVICE_ROLE in roles
		):
			self.deny()
		if self._framework.db.exists(
			"User Role Profile", {"parent": actor, "parenttype": "User"}
		) or self._framework.db.exists("User", {"name": actor, "role_profile_name": ["is", "set"]}):
			self.deny()
		if self._framework.db.get_value("User", actor, ["enabled", "user_type"]) != (1, "System User"):
			self.deny()
		self._operator_policy.exact_link(binding["issuer"], binding["subject"], actor)
		self._operator_policy.audit(
			"financial_request",
			privileged_support="Press Support Agent" in roles,
		)
		return actor


class FrappeBillingLedger:
	"""Persistence adapter for ``PTR Bank Transfer``, ``Balance Transaction`` and record comments."""

	def __init__(self, framework):
		self._framework = framework

	def find_bank_transfer(self, bank_account: str, bank_reference: str):
		return self._framework.db.get_value(
			BANK_TRANSFER_DOCTYPE,
			{"bank_account": bank_account, "bank_reference": bank_reference},
			[
				"name",
				"team",
				"bank_account",
				"bank_reference",
				"amount",
				"currency",
				"balance_transaction",
			],
			as_dict=True,
			for_update=True,
		)

	def insert_bank_transfer(
		self,
		*,
		team_name: str,
		bank_account: str,
		bank_reference: str,
		amount: Decimal,
		currency: str,
		reason: str,
	):
		if hasattr(self._framework.db, "savepoint"):
			self._framework.db.savepoint(INSERT_SAVEPOINT)
		try:
			transfer_doc = self._framework.get_doc(
				{
					"doctype": BANK_TRANSFER_DOCTYPE,
					"team": team_name,
					"bank_account": bank_account,
					"bank_reference": bank_reference,
					"amount": float(amount),
					"currency": currency,
					"reason": reason,
				}
			)
			transfer_doc.insert()
			return transfer_doc
		except self._framework.DuplicateEntryError:
			if hasattr(self._framework.db, "rollback"):
				self._framework.db.rollback(save_point=INSERT_SAVEPOINT)
			return None

	def attach_balance_transaction(self, transfer_doc, transaction_name: str) -> None:
		self._framework.db.set_value(
			BANK_TRANSFER_DOCTYPE,
			transfer_doc.name,
			"balance_transaction",
			transaction_name,
			update_modified=False,
		)
		transfer_doc.balance_transaction = transaction_name

	def allocate_team_credit(self, team_document, amount: Decimal, source: str, remark: str):
		from press_tr.press_billing.credit_accounting import (
			ACCOUNTING_KIND_FIELD,
			classify_balance_transaction_with_framework,
		)

		if not getattr(team_document, "payment_mode", None):
			# Press Team.allocate_credit_amount calls validate_payment_mode when payment_mode is empty,
			# which queries Stripe Payment Method via get_list and fails for Press Ops Billing.
			self._framework.db.set_value(
				"Team",
				team_document.name,
				"payment_mode",
				BANK_TRANSFER_CREDIT_SOURCE,
				update_modified=False,
			)
			team_document.payment_mode = BANK_TRANSFER_CREDIT_SOURCE
		transaction = team_document.allocate_credit_amount(float(amount), source=source, remark=remark)
		if not getattr(transaction, ACCOUNTING_KIND_FIELD, None):
			classify_balance_transaction_with_framework(self._framework, transaction)
		return transaction

	def add_operator_comment(self, document, operator_user: str, reason: str) -> None:
		document.add_comment(
			"Comment",
			text=format_operator_comment(operator_user, reason),
			comment_email=operator_user,
		)

	def mark_replayed(self) -> None:
		headers = getattr(getattr(self._framework, "local", None), "response_headers", None)
		if headers is not None:
			headers["Idempotent-Replayed"] = "true"


class OperatorBillingService:
	"""Domain service for bank transfer recording and operator credit allocation."""

	def __init__(self, authorizer: OperatorAuthorizer, ledger: FrappeBillingLedger):
		self._authorizer = authorizer
		self._ledger = ledger

	def _replay_or_conflict(
		self,
		existing_transfer,
		*,
		team_name: str,
		amount: Decimal,
		currency: str,
	) -> dict:
		if (
			existing_transfer.team != team_name
			or stored_money(existing_transfer.amount) != amount
			or existing_transfer.currency != currency
		):
			raise BankReferenceConflictError(
				_("This bank reference is already used.", context="press_tr")
			)
		self._ledger.mark_replayed()
		return {
			"name": existing_transfer.name,
			"team": existing_transfer.team,
			"bank_account": existing_transfer.bank_account,
			"bank_reference": existing_transfer.bank_reference,
			"amount": f"{stored_money(existing_transfer.amount):.2f}",
			"currency": existing_transfer.currency,
			"balance_transaction": existing_transfer.balance_transaction,
		}

	def record_bank_transfer(
		self,
		*,
		operator_user: str,
		team_document,
		amount,
		bank_account: str | None,
		bank_reference: str | None,
		reason: str | None,
		currency: str | None = None,
	) -> dict:
		normalized_account = require_bank_account(bank_account)
		normalized_reference = normalize_bank_reference(bank_reference)
		normalized_reason = require_reason(reason)
		normalized_amount = parse_positive_amount(amount)
		normalized_currency = normalize_currency(currency)

		existing_transfer = self._ledger.find_bank_transfer(normalized_account, normalized_reference)
		if existing_transfer is not None:
			return self._replay_or_conflict(
				existing_transfer,
				team_name=team_document.name,
				amount=normalized_amount,
				currency=normalized_currency,
			)

		team_currency = getattr(team_document, "currency", None)
		if isinstance(team_currency, str) and team_currency and team_currency != normalized_currency:
			frappe.throw(
				_("The transfer currency does not match the team currency.", context="press_tr"),
				frappe.ValidationError,
			)

		transfer_doc = self._ledger.insert_bank_transfer(
			team_name=team_document.name,
			bank_account=normalized_account,
			bank_reference=normalized_reference,
			amount=normalized_amount,
			currency=normalized_currency,
			reason=normalized_reason,
		)
		if transfer_doc is None:
			concurrent_transfer = self._ledger.find_bank_transfer(normalized_account, normalized_reference)
			if concurrent_transfer is None:
				raise BankReferenceConflictError(
					_("This bank reference is already used.", context="press_tr")
				)
			return self._replay_or_conflict(
				concurrent_transfer,
				team_name=team_document.name,
				amount=normalized_amount,
				currency=normalized_currency,
			)

		remark = f"Bank transfer {normalized_account}:{normalized_reference}"
		balance_transaction = self._ledger.allocate_team_credit(
			team_document,
			normalized_amount,
			BANK_TRANSFER_CREDIT_SOURCE,
			remark,
		)
		self._ledger.attach_balance_transaction(transfer_doc, balance_transaction.name)
		self._ledger.add_operator_comment(balance_transaction, operator_user, normalized_reason)
		self._ledger.add_operator_comment(transfer_doc, operator_user, normalized_reason)
		return {
			"name": transfer_doc.name,
			"team": team_document.name,
			"bank_account": normalized_account,
			"bank_reference": normalized_reference,
			"amount": f"{normalized_amount:.2f}",
			"currency": normalized_currency,
			"balance_transaction": balance_transaction.name,
		}

	def allocate_credit(
		self,
		*,
		operator_user: str,
		team_document,
		amount,
		source: str | None,
		reason: str | None,
	) -> dict:
		normalized_source = require_credit_source(source)
		normalized_reason = require_reason(reason)
		normalized_amount = parse_positive_amount(amount)

		balance_transaction = self._ledger.allocate_team_credit(
			team_document,
			normalized_amount,
			normalized_source,
			normalized_reason,
		)
		self._ledger.add_operator_comment(balance_transaction, operator_user, normalized_reason)
		ending_balance = stored_money(getattr(balance_transaction, "ending_balance", normalized_amount))
		currency = getattr(balance_transaction, "currency", None) or getattr(team_document, "currency", None) or DEFAULT_CURRENCY
		return {
			"name": balance_transaction.name,
			"team": team_document.name,
			"amount": f"{normalized_amount:.2f}",
			"currency": str(currency),
			"source": normalized_source,
			"ending_balance": f"{ending_balance:.2f}",
		}


# CC-P203: payment due extension, team suspension and uncollectible invoices.
INVOICE_DOCTYPE = "Invoice"
PAYMENT_DUE_EXTENSION_DOCTYPE = "Payment Due Extension"
SITE_DOCTYPE = "Site"
OPEN_INVOICE_STATUS = "Unpaid"
UNCOLLECTIBLE_STATUS = "Uncollectible"
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class PaymentDueExtensionConflictError(frappe.ValidationError):
	"""The team already has an active Payment Due Extension."""

	http_status_code = 409


def require_document_name(raw_name: str | None, message: str) -> str:
	if not isinstance(raw_name, str):
		frappe.throw(message, frappe.ValidationError)
	cleaned = raw_name.strip()
	if not cleaned or len(cleaned) > MAX_IDENTIFIER_LENGTH:
		frappe.throw(message, frappe.ValidationError)
	return cleaned


def parse_due_date(raw_date: str | None) -> str:
	message = _("Enter the new due date as YYYY-MM-DD.", context="press_tr")
	if not isinstance(raw_date, str) or not ISO_DATE.fullmatch(raw_date.strip()):
		frappe.throw(message, frappe.ValidationError)
	cleaned = raw_date.strip()
	try:
		return date.fromisoformat(cleaned).isoformat()
	except ValueError:
		frappe.throw(message, frappe.ValidationError)


def stored_date(stored_value) -> str | None:
	if stored_value in (None, ""):
		return None
	return str(stored_value)[:10]


class FrappeAccountActions:
	"""Persistence adapter that calls the Press document methods for operator account actions."""

	def __init__(self, framework):
		self._framework = framework

	def today(self) -> str:
		return str(self._framework.utils.today())

	def lock_team(self, team_name: str) -> None:
		# Two requests for one team wait here, so only one of them can create the active extension.
		self._framework.db.get_value("Team", team_name, "name", for_update=True)

	def has_active_extension(self, team_name: str, today: str) -> bool:
		# Same filter as PaymentDueExtension.before_insert in Press.
		return bool(
			self._framework.db.exists(
				PAYMENT_DUE_EXTENSION_DOCTYPE,
				{"team": team_name, "docstatus": 1, "extension_date": (">=", today)},
			)
		)

	def save_invoice_due_date(self, invoice_document, due_date: str) -> None:
		# Invoice.save would run Press validate_dates, which resets due_date to period_end, and would
		# recalculate the totals of an issued invoice. Only the due date changes here. The endpoint has
		# already checked Invoice write permission.
		self._framework.db.set_value(INVOICE_DOCTYPE, invoice_document.name, "due_date", due_date)
		saved = stored_date(self._framework.db.get_value(INVOICE_DOCTYPE, invoice_document.name, "due_date"))
		if saved != due_date:
			frappe.throw(_("The new due date was not saved.", context="press_tr"), frappe.ValidationError)
		invoice_document.due_date = due_date

	def create_payment_due_extension(self, team_name: str, due_date: str, reason: str):
		extension = self._framework.get_doc(
			{
				"doctype": PAYMENT_DUE_EXTENSION_DOCTYPE,
				"team": team_name,
				"extension_date": due_date,
				"reason": reason,
			}
		)
		extension.insert()
		# The billing role has no submit right on this DocType, so desk and REST calls cannot activate
		# an extension. Only this endpoint submits it, after its operator check, as Press staff would.
		# Press PaymentDueExtension.on_submit sets Team.extend_payment_due_suspension.
		with self.as_press_job():
			extension.submit()
		return extension

	def mark_invoice_uncollectible(self, invoice_document) -> None:
		# Same change as press/press/doctype/invoice/mark_as_uncollectible.py.
		invoice_document.status = UNCOLLECTIBLE_STATUS
		invoice_document.save()

	@contextmanager
	def as_press_job(self):
		"""Run a Press action with the rights of the Press job or staff user that normally runs it.

		Press runs Team.suspend_sites from its own scheduled job as Administrator. Site.suspend and
		Site.unsuspend then save the Site and insert Site Activity and Agent Job rows, which the billing
		role cannot write. A Payment Due Extension is submitted by Press staff. The caller is authorized
		before this block, and the session is restored after.
		"""
		previous_session = self._framework.session.copy()
		self._framework.set_user("Administrator")
		try:
			yield
		finally:
			self._framework.set_user(previous_session["user"])
			self._framework.session.update(previous_session)

	def suspend_team_sites(self, team_document, reason: str):
		with self.as_press_job():
			return team_document.suspend_sites(reason=reason)

	def unsuspend_team_sites(self, team_document, reason: str):
		with self.as_press_job():
			return team_document.unsuspend_sites(reason=reason)

	def site_status(self, site_name: str):
		return self._framework.db.get_value(SITE_DOCTYPE, site_name, "status")

	def add_operator_comment(self, document, operator_user: str, reason: str) -> None:
		FrappeBillingLedger(self._framework).add_operator_comment(document, operator_user, reason)


class OperatorAccountService:
	"""Domain service for operator payment due, suspension and uncollectible actions."""

	def __init__(self, actions: FrappeAccountActions):
		self._actions = actions

	@staticmethod
	def require_open_invoice(invoice_document) -> None:
		if (
			getattr(invoice_document, "status", None) != OPEN_INVOICE_STATUS
			or getattr(invoice_document, "docstatus", None) != 0
		):
			frappe.throw(_("Only an unpaid invoice can be changed.", context="press_tr"), frappe.ValidationError)

	def extend_payment_due(self, *, operator_user: str, invoice_document, due_date: str, reason: str) -> dict:
		self.require_open_invoice(invoice_document)
		today = self._actions.today()
		if due_date < today:
			frappe.throw(_("The new due date must be today or later.", context="press_tr"), frappe.ValidationError)
		current_due = stored_date(getattr(invoice_document, "due_date", None))
		if current_due is not None and due_date <= current_due:
			frappe.throw(
				_("The new due date must be later than the current due date.", context="press_tr"),
				frappe.ValidationError,
			)
		team_name = invoice_document.team
		self._actions.lock_team(team_name)
		if self._actions.has_active_extension(team_name, today):
			raise PaymentDueExtensionConflictError(
				_("This team already has an active payment due extension.", context="press_tr")
			)
		self._actions.save_invoice_due_date(invoice_document, due_date)
		extension = self._actions.create_payment_due_extension(team_name, due_date, reason)
		self._actions.add_operator_comment(invoice_document, operator_user, reason)
		self._actions.add_operator_comment(extension, operator_user, reason)
		return {
			"invoice": invoice_document.name,
			"team": team_name,
			"due_date": due_date,
			"payment_due_extension": extension.name,
		}

	def _site_result(self, team_document, sites, wanted_status: str, label: str) -> dict:
		names = [str(site) for site in sites or []]
		failed = [name for name in names if self._actions.site_status(name) != wanted_status]
		return {
			"team": team_document.name,
			"status": "partial" if failed else label,
			"sites": names,
			"failed_sites": failed,
		}

	def suspend_team(self, *, operator_user: str, team_document, reason: str) -> dict:
		# Press Team.suspend_sites logs a failed site and continues. failed_sites reports it.
		sites = self._actions.suspend_team_sites(team_document, reason)
		self._actions.add_operator_comment(team_document, operator_user, reason)
		return self._site_result(team_document, sites, "Suspended", "suspended")

	def unsuspend_team(self, *, operator_user: str, team_document, reason: str) -> dict:
		# Press Team.unsuspend_sites stops at the first failing site, and the request rolls back.
		sites = self._actions.unsuspend_team_sites(team_document, reason)
		self._actions.add_operator_comment(team_document, operator_user, reason)
		return self._site_result(team_document, sites, "Active", "active")

	def mark_as_uncollectible(self, *, operator_user: str, invoice_document, reason: str) -> dict:
		self.require_open_invoice(invoice_document)
		self._actions.mark_invoice_uncollectible(invoice_document)
		self._actions.add_operator_comment(invoice_document, operator_user, reason)
		return {
			"invoice": invoice_document.name,
			"team": invoice_document.team,
			"status": UNCOLLECTIBLE_STATUS,
		}
