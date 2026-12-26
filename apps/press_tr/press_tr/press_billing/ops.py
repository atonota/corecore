# SPDX-License-Identifier: AGPL-3.0
"""CC-P202: billing operator bank transfer recording and manual credit allocation.

Implements section 9 of ``contracts/idempotency.md`` and manual credit allocation for registered
human operators who hold the ``Press Ops Billing`` role.
"""

import html
import math
import re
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
		return team_document.allocate_credit_amount(float(amount), source=source, remark=remark)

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
