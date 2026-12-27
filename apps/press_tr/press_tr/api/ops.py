# SPDX-License-Identifier: AGPL-3.0
"""CC-P202 and CC-P203: HTTP endpoints for billing operator money and account actions.

CC-P204: ``refund_invoice`` refunds a paid invoice with an iyzico refund request.
CC-P328: ``settle_withholding`` closes a short-paid invoice with a withholding tax certificate.
"""

from decimal import Decimal

import frappe
from frappe import _

from press_tr.press_billing import operator_reads
from press_tr.press_billing.credit_accounting import (
	CreditAccountingService,
	CreditMovementClassifier,
	CreditRefundExceedsBalanceError,
	FrappeCreditAccountingLedger,
	FrappeCreditAccountingSettingsStore,
)
from press_tr.press_billing.ops import (
	BALANCE_TRANSACTION_DOCTYPE,
	BANK_TRANSFER_DOCTYPE,
	INVOICE_DOCTYPE,
	PAYMENT_DUE_EXTENSION_DOCTYPE,
	BankReferenceConflictError,
	FrappeAccountActions,
	FrappeBillingLedger,
	OperatorAccountService,
	OperatorAuthorizer,
	OperatorBillingService,
	PaymentDueExtensionConflictError,
	parse_due_date,
	require_document_name,
	require_reason,
	require_team_name,
)
from press_tr.press_billing.refunds import (
	REFUND_DOCTYPE,
	FrappeRefundLedger,
	IyzicoRefundGateway,
	IyzicoRefundService,
	require_invoice_name,
)
from press_tr.press_billing.withholding import (
	CERTIFICATE_DOCTYPE,
	FrappeWithholdingLedger,
	WithholdingSettlementService,
	require_transfer_name,
)
from press_tr.press_identity import operators

__all__ = [
	"BankReferenceConflictError",
	"CreditRefundExceedsBalanceError",
	"PaymentDueExtensionConflictError",
	"allocate_credit",
	"create_support_access_on_behalf",
	"customer_billing",
	"customer_overview",
	"export_credit_accounting",
	"extend_payment_due",
	"list_pending_transfers",
	"mark_as_uncollectible",
	"record_bank_transfer",
	"refund_credit",
	"refund_invoice",
	"search_customers",
	"settle_withholding",
	"suspend_team",
	"unsuspend_team",
]


@frappe.whitelist(methods=["POST"])
def create_support_access_on_behalf(site: str, reason: str) -> dict:
	"""Ask the site owner for ordinary support access without issuing a session."""
	from press_tr.support import service

	frappe.only_for("Press Support Agent")
	if not frappe.has_permission("Support Access", ptype="create"):
		frappe.throw(
			_("Valid customer consent is required for support access.", context="press_tr"),
			frappe.PermissionError,
		)
	return service.request_access(site=site, reason=reason)


@frappe.whitelist(methods=["POST"])
def record_bank_transfer(
	team: str | None = None,
	amount: str | int | float | Decimal | None = None,
	bank_account: str | None = None,
	bank_reference: str | None = None,
	reason: str | None = None,
	currency: str | None = None,
) -> dict:
	"""Record one received bank transfer for a team and add its credit once."""
	authorizer = OperatorAuthorizer(frappe, operators)
	operator_user = authorizer.require_billing_operator()
	team_name = require_team_name(team)
	team_document = frappe.get_doc("Team", team_name)
	team_document.check_permission("read")
	if (
		not frappe.has_permission(BANK_TRANSFER_DOCTYPE, "read")
		or not frappe.has_permission(BANK_TRANSFER_DOCTYPE, "create")
		or not frappe.has_permission(BANK_TRANSFER_DOCTYPE, "write")
		or not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "create")
		or not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "submit")
	):
		frappe.throw(
			_("Financial changes require a billing operator.", context="press_tr"),
			frappe.PermissionError,
		)
	service = OperatorBillingService(authorizer, FrappeBillingLedger(frappe))
	return service.record_bank_transfer(
		operator_user=operator_user,
		team_document=team_document,
		amount=amount,
		bank_account=bank_account,
		bank_reference=bank_reference,
		reason=reason,
		currency=currency,
	)


@frappe.whitelist(methods=["POST"])
def allocate_credit(
	team: str | None = None,
	amount: str | int | float | Decimal | None = None,
	source: str | None = None,
	reason: str | None = None,
) -> dict:
	"""Allocate positive credit to a team with an explicit source and mandatory reason."""
	authorizer = OperatorAuthorizer(frappe, operators)
	operator_user = authorizer.require_billing_operator()
	team_name = require_team_name(team)
	team_document = frappe.get_doc("Team", team_name)
	team_document.check_permission("read")
	if not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "create") or not frappe.has_permission(
		BALANCE_TRANSACTION_DOCTYPE, "submit"
	):
		frappe.throw(
			_("Financial changes require a billing operator.", context="press_tr"),
			frappe.PermissionError,
		)
	service = OperatorBillingService(authorizer, FrappeBillingLedger(frappe))
	return service.allocate_credit(
		operator_user=operator_user,
		team_document=team_document,
		amount=amount,
		source=source,
		reason=reason,
	)


def _deny_financial_change() -> None:
	frappe.throw(
		_("Financial changes require a billing operator.", context="press_tr"),
		frappe.PermissionError,
	)


def _invoice_name(invoice: str | None) -> str:
	return require_document_name(invoice, _("Choose the invoice to change.", context="press_tr"))


def _account_service() -> OperatorAccountService:
	return OperatorAccountService(FrappeAccountActions(frappe))


@frappe.whitelist(methods=["POST"])
def extend_payment_due(
	invoice: str | None = None,
	due_date: str | None = None,
	reason: str | None = None,
) -> dict:
	"""Move the due date of one unpaid invoice and record an active Payment Due Extension."""
	operator_user = OperatorAuthorizer(frappe, operators).require_billing_operator()
	normalized_reason = require_reason(reason)
	normalized_date = parse_due_date(due_date)
	invoice_document = frappe.get_doc(INVOICE_DOCTYPE, _invoice_name(invoice))
	invoice_document.check_permission("write")
	if not frappe.has_permission(PAYMENT_DUE_EXTENSION_DOCTYPE, "create"):
		_deny_financial_change()
	return _account_service().extend_payment_due(
		operator_user=operator_user,
		invoice_document=invoice_document,
		due_date=normalized_date,
		reason=normalized_reason,
	)


@frappe.whitelist(methods=["POST"])
def suspend_team(team: str | None = None, reason: str | None = None) -> dict:
	"""Suspend the paid sites of one team through Press Team.suspend_sites."""
	operator_user = OperatorAuthorizer(frappe, operators).require_billing_operator()
	normalized_reason = require_reason(reason)
	team_document = frappe.get_doc("Team", require_team_name(team))
	team_document.check_permission("read")
	return _account_service().suspend_team(
		operator_user=operator_user,
		team_document=team_document,
		reason=normalized_reason,
	)


@frappe.whitelist(methods=["POST"])
def unsuspend_team(team: str | None = None, reason: str | None = None) -> dict:
	"""Start the suspended sites of one team again through Press Team.unsuspend_sites."""
	operator_user = OperatorAuthorizer(frappe, operators).require_billing_operator()
	normalized_reason = require_reason(reason)
	team_document = frappe.get_doc("Team", require_team_name(team))
	team_document.check_permission("read")
	return _account_service().unsuspend_team(
		operator_user=operator_user,
		team_document=team_document,
		reason=normalized_reason,
	)


@frappe.whitelist(methods=["POST"])
def mark_as_uncollectible(invoice: str | None = None, reason: str | None = None) -> dict:
	"""Mark one unpaid invoice as Uncollectible with a mandatory reason."""
	operator_user = OperatorAuthorizer(frappe, operators).require_billing_operator()
	normalized_reason = require_reason(reason)
	invoice_document = frappe.get_doc(INVOICE_DOCTYPE, _invoice_name(invoice))
	invoice_document.check_permission("write")
	return _account_service().mark_as_uncollectible(
		operator_user=operator_user,
		invoice_document=invoice_document,
		reason=normalized_reason,
	)


@frappe.whitelist(methods=["POST"])
def refund_invoice(
	invoice: str | None = None,
	amount: str | int | float | Decimal | None = None,
	reason: str | None = None,
) -> dict:
	"""Refund all or part of a paid invoice through iyzico, once per ``Idempotency-Key``."""
	authorizer = OperatorAuthorizer(frappe, operators)
	operator_user = authorizer.require_billing_operator()
	invoice_document = frappe.get_doc(INVOICE_DOCTYPE, require_invoice_name(invoice))
	invoice_document.check_permission("write")
	if (
		not frappe.has_permission(REFUND_DOCTYPE, "create")
		or not frappe.has_permission(REFUND_DOCTYPE, "write")
		or not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "create")
		or not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "submit")
	):
		frappe.throw(
			_("Financial changes require a billing operator.", context="press_tr"),
			frappe.PermissionError,
		)
	service = IyzicoRefundService(FrappeRefundLedger(frappe), IyzicoRefundGateway())
	return service.refund_invoice(
		operator_user=operator_user,
		invoice_document=invoice_document,
		amount=amount,
		reason=reason,
		idempotency_key=frappe.get_request_header("Idempotency-Key"),
	)


@frappe.whitelist(methods=["POST"])
def settle_withholding(
	bank_transfer: str | None = None,
	bank_description: str | None = None,
	certificate_number: str | None = None,
	certificate_amount: str | int | float | Decimal | None = None,
	certificate_file: str | None = None,
	reason: str | None = None,
	invoice: str | None = None,
) -> dict:
	"""Mark one unpaid invoice paid with a recorded bank transfer and a withholding certificate."""
	operator_user = OperatorAuthorizer(frappe, operators).require_billing_operator()
	transfer_name = require_transfer_name(bank_transfer)
	invoice_name = None if invoice in (None, "") else _invoice_name(invoice)
	if (
		not frappe.has_permission(BANK_TRANSFER_DOCTYPE, "read")
		or not frappe.has_permission(CERTIFICATE_DOCTYPE, "create")
		or not frappe.has_permission(CERTIFICATE_DOCTYPE, "write")
		or not frappe.has_permission(INVOICE_DOCTYPE, "write")
		or not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "create")
		or not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "submit")
	):
		_deny_financial_change()
	ledger = FrappeWithholdingLedger(frappe)
	transfer = ledger.bank_transfer(transfer_name)
	if transfer is None:
		frappe.throw(_("Choose the recorded bank transfer.", context="press_tr"), frappe.DoesNotExistError)
	team_document = frappe.get_doc("Team", transfer.team)
	team_document.check_permission("read")
	return WithholdingSettlementService(ledger).settle(
		operator_user=operator_user,
		team_document=team_document,
		transfer=transfer,
		invoice_name=invoice_name,
		bank_description=bank_description,
		certificate_number=certificate_number,
		certificate_amount=certificate_amount,
		certificate_file=certificate_file,
		reason=reason,
	)


def _credit_accounting_service() -> CreditAccountingService:
	settings_store = FrappeCreditAccountingSettingsStore(frappe)
	classifier = CreditMovementClassifier(settings_store)
	return CreditAccountingService(
		settings_store=settings_store,
		ledger=FrappeCreditAccountingLedger(frappe, classifier),
		classifier=classifier,
	)


@frappe.whitelist(methods=["POST"])
def refund_credit(
	team: str | None = None,
	amount: str | int | float | Decimal | None = None,
	reason: str | None = None,
	source: str | None = None,
) -> dict:
	"""Refund unused customer credit from the team's advance balance (CC-P349)."""
	operator_user = OperatorAuthorizer(frappe, operators).require_billing_operator()
	team_name = require_team_name(team)
	team_document = frappe.get_doc("Team", team_name)
	team_document.check_permission("read")
	if not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "create") or not frappe.has_permission(
		BALANCE_TRANSACTION_DOCTYPE, "submit"
	):
		frappe.throw(
			_("Financial changes require a billing operator.", context="press_tr"),
			frappe.PermissionError,
		)
	return _credit_accounting_service().refund_credit(
		operator_user=operator_user,
		team_document=team_document,
		amount=amount,
		reason=reason,
		source=source,
	)


@frappe.whitelist(methods=["POST"])
def export_credit_accounting(
	team: str | None = None,
	start_date: str | None = None,
	end_date: str | None = None,
	file_format: str | None = "csv",
	limit: int | str | None = None,
) -> dict:
	"""Export credit movements with their configured accounting classes on separate rows (CC-P349)."""
	OperatorAuthorizer(frappe, operators).require_billing_operator()
	if not frappe.has_permission(BALANCE_TRANSACTION_DOCTYPE, "read"):
		frappe.throw(
			_("Financial changes require a billing operator.", context="press_tr"),
			frappe.PermissionError,
		)
	cleaned_team = None
	if team not in (None, ""):
		cleaned_team = require_team_name(team)
		team_document = frappe.get_doc("Team", cleaned_team)
		team_document.check_permission("read")
	return _credit_accounting_service().export_accounting(
		team=cleaned_team,
		start_date=start_date,
		end_date=end_date,
		file_format=file_format,
		limit=limit,
	)


def _deny_operator_read() -> None:
	frappe.throw(_("Operator access is denied.", context="press_tr"), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def search_customers(query: str | None = None, limit: int = 20, start: int = 0) -> dict:
	"""CW-P37: find customer teams by name, with the number of their sites."""
	OperatorAuthorizer(frappe, operators).require_billing_operator()
	if not frappe.has_permission("Team", "read"):
		frappe.throw(_("Operator access is denied.", context="press_tr"), frappe.PermissionError)
	return operator_reads.search_customers(query, limit=limit, start=start)


@frappe.whitelist(methods=["POST"])
def customer_overview(team: str | None = None) -> dict:
	"""CW-P37: read one customer: team, sites, subscription, modules, collection stage and support."""
	OperatorAuthorizer(frappe, operators).require_billing_operator()
	team_document = frappe.get_doc("Team", _customer_team(team))
	team_document.check_permission("read")
	return operator_reads.customer_overview(team_document)


@frappe.whitelist(methods=["POST"])
def customer_billing(team: str | None = None) -> dict:
	"""CW-P38: read the balance, open invoices and collection stage of one customer."""
	OperatorAuthorizer(frappe, operators).require_billing_operator()
	team_document = frappe.get_doc("Team", _customer_team(team))
	team_document.check_permission("read")
	if not frappe.has_permission(INVOICE_DOCTYPE, "read") or not frappe.has_permission(
		BALANCE_TRANSACTION_DOCTYPE, "read"
	):
		_deny_operator_read()
	return operator_reads.customer_billing(team_document)


@frappe.whitelist(methods=["POST"])
def list_pending_transfers(limit: int = 20, after: str | None = None) -> dict:
	"""CW-P39: list recorded bank transfers that still wait for an invoice, and the receipt limit."""
	OperatorAuthorizer(frappe, operators).require_billing_operator()
	if not frappe.has_permission(BANK_TRANSFER_DOCTYPE, "read"):
		frappe.throw(_("Operator access is denied.", context="press_tr"), frappe.PermissionError)
	if not frappe.has_permission(INVOICE_DOCTYPE, "read") or not frappe.has_permission(
		BALANCE_TRANSACTION_DOCTYPE, "read"
	):
		_deny_operator_read()
	return operator_reads.list_pending_transfers(limit=limit, after=after)


def _customer_team(team: str | None) -> str:
	return require_document_name(team, _("Choose the customer team.", context="press_tr"))
