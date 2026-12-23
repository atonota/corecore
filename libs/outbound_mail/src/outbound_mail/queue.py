"""Adapt the Email Queue and cache contracts to the shared delivery rules."""

import datetime
from functools import partial

from outbound_mail import delivery

QUOTA_TTL_SECONDS = 2 * 24 * 60 * 60


def reserve_daily(frappe, *, site, plan, limit, per_plan=False):
	"""Take one unit from today's counter. Redis INCR is atomic, so parallel workers cannot overshoot."""
	day = datetime.datetime.now(datetime.UTC).date().isoformat()
	# Tenant plan changes update the limit without resetting usage for the day.
	scope = f"{plan}:{day}" if per_plan else day
	key = frappe.cache.make_key(f"{delivery.QUOTA_FEATURE}:{scope}")
	count = frappe.cache.incr(key)
	if count == 1:
		frappe.cache.expire(key, QUOTA_TTL_SECONDS)
	return count <= limit


def _account(doc):
	login = None
	if not doc.no_smtp_authentication:
		login = doc.login_id if doc.login_id_is_different and doc.login_id else doc.email_id
	return {
		"email_id": doc.email_id,
		"smtp_server": doc.smtp_server,
		"smtp_port": doc.smtp_port,
		"use_tls": doc.use_tls,
		"use_ssl_for_outgoing": doc.use_ssl_for_outgoing,
		"login_id": login,
		"password": doc._password if login else None,
		"always_use_account_email_id_as_sender": doc.always_use_account_email_id_as_sender,
	}


def send_queued(frappe, email_queue, sender, recipient, message, *, per_plan=False):
	# Frappe skips delivery in tests unless a test asks for it. Keep that behaviour.
	if frappe.in_test and not frappe.flags.testing_email:
		return
	account = email_queue.get_email_account(raise_error=True)
	delivery.deliver(
		site=frappe.local.site,
		sender=delivery.address_of(sender),
		recipient=recipient,
		message=message,
		account=_account(account),
		policy=frappe.conf.get(delivery.POLICY_KEY) or {},
		reserve=partial(reserve_daily, frappe, per_plan=per_plan),
	)
