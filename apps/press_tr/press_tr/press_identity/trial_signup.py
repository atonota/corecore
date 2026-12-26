# SPDX-License-Identifier: AGPL-3.0
"""Trial requests of people without a session (G-79, design AJA-3547, decision AJA-3554).

Keycloak registration is closed. The trial page sends the email and the product to
`press_tr.api.trial.request_signup`. This module keeps a pending record and asks identity-sync
for the account in a background job. identity-sync opens a Keycloak account without a password
or sends the link again. Press never learns which of the two happened, and the person never does.

The pending record and the logs carry a keyed digest of the email, never the address. The job
gets the record name only. The address waits in the cache for the job and is removed by it.
The account deletion removes the record and the waiting address. A job that runs after it finds
neither of them and asks identity-sync for nothing, so a deleted account is not opened again.
Frappe writes the variables of every frame into the Error Log, so no error leaves this module
while a variable still holds the address.
"""

import hmac
import json
import time

import frappe
import requests
from frappe import _
from werkzeug.exceptions import ServiceUnavailable

from press_tr.press_identity.deletion import service_token
from press_tr.terms import TEAM_FIELDS as CONSENT_FIELDS

TRIAL_SIGNUP = "PTR Trial Signup"
PENDING, STARTED, EXPIRED = "Pending", "Started", "Expired"
# PO decision: one address gets at most 3 links in one hour.
EMAIL_LIMIT, EMAIL_WINDOW = 3, 3600
# PO decision: 200 trial requests in one day. `press_trial_signup_daily_limit` changes the value.
DAILY_LIMIT, DAY = 200, 86400
# The link lives one hour. The pending record lives one day, so a late sign-in still finds it.
ADDRESS_TTL = 3600
RECORD_HOURS = 24
CONNECT_TIMEOUT, READ_TIMEOUT = 10, 30
RESULTS = frozenset({"created", "resent", "skipped"})
# identity-sync answers 503 while it handles another request. The same request id is safe to repeat.
RETRY_WAITS = (2, 5)
RETRY_STATUSES = frozenset({502, 503, 504})


def email_digest(email: str) -> str:
	"""A keyed digest of the address. Nobody without the site key can test a guessed address.

	The key has no fallback. A fallback key could change later, and then the account deletion
	could no longer find the older records.
	"""
	key = frappe.conf.press_trial_signup_hmac_key
	if not key:
		raise ServiceUnavailable(_("Configure a stable site key for trial requests.", context="press_tr"))
	message = b"press_tr:trial-signup:" + email.strip().lower().encode()
	return hmac.digest(key.encode(), message, "sha256").hex()


def _known_digest(email: str) -> str | None:
	# Without the key no trial record was ever written, so there is nothing to read or remove.
	return email_digest(email) if frappe.conf.press_trial_signup_hmac_key else None


def _counted(name: str, limit: int, seconds: int) -> bool:
	"""Count one request in the window. Return False once the count is over the limit."""
	key = frappe.cache.make_key(name)
	count = frappe.cache.incr(key)
	# A lost expire would keep the counter forever. Every request checks it again.
	if count == 1 or frappe.cache.ttl(key) < 0:
		frappe.cache.expire(key, seconds)
	return count <= limit


def _daily_limit() -> int:
	configured = frappe.conf.press_trial_signup_daily_limit
	if configured is None:
		return DAILY_LIMIT
	try:
		return max(int(configured), 0)
	except (TypeError, ValueError):
		# A broken setting closes the trial form. It never opens it without a limit.
		return 0


def _address_key(record: str) -> str:
	return frappe.cache.make_key(f"press_tr:trial-signup:{record}")


def request_trial_signup(email: str, product: str, consent: dict | None = None) -> None:
	"""Keep a pending record and queue the identity-sync call. Over a limit nothing happens.

	The caller answers the same way in every case. Over a limit the request stops quietly.
	``consent`` holds the team fields of the accepted privacy notice and the marketing box
	(CC-P214). The record keeps them until the trial starts and they move to the team.
	"""
	digest = email_digest(email)
	try:
		_request(digest, email, product, consent)
	except Exception as error:
		reason = type(error).__name__
		del email, error
		frappe.logger("press_tr").warning("Trial request failed: %s", reason)
		raise ServiceUnavailable(_("Trial sign-up is not open yet.", context="press_tr")) from None


def _request(digest: str, email: str, product: str, consent: dict | None) -> None:
	now = frappe.utils.now_datetime()
	# Old requests go here. No scheduled job is needed.
	frappe.db.delete(TRIAL_SIGNUP, {"expires_at": ("<", now)})
	if not _counted(f"press_tr:trial-email:{digest}", EMAIL_LIMIT, EMAIL_WINDOW):
		return
	if not _counted(f"press_tr:trial-day:{now.strftime('%Y%m%d')}", _daily_limit(), DAY):
		return
	doc = frappe.get_doc(
		{
			"doctype": TRIAL_SIGNUP,
			"email_digest": digest,
			"product": product,
			"status": PENDING,
			"link_status": "Queued",
			"expires_at": frappe.utils.add_to_date(now, hours=RECORD_HOURS),
			"consent": frappe.as_json(consent) if consent else None,
		}
	)
	# ignore-permissions: a guest request opens this pending record, and only this flow writes it.
	doc.insert(ignore_permissions=True)
	frappe.cache.setex(_address_key(doc.name), ADDRESS_TTL, email.strip().lower())
	frappe.enqueue(
		"press_tr.press_identity.trial_signup.send_trial_signup",
		queue="short",
		enqueue_after_commit=True,
		record=doc.name,
	)


def send_trial_signup(record: str) -> None:
	"""Background job: ask identity-sync for the account. The log names the record, never the person."""
	key = _address_key(record)
	try:
		# AJA-6194: the account deletion may have removed the record while the job waited.
		# This is the first read of the job, so it sees the newest committed state.
		outcome = _ask_with_retries(record, key) if frappe.db.exists(TRIAL_SIGNUP, record) else None
	except Exception as error:
		outcome = ("Failed", type(error).__name__)
	try:
		frappe.cache.delete(key)
		if outcome:
			_finish(record, *outcome)
	except Exception as error:
		frappe.logger("press_tr").warning("Trial signup %s was not recorded: %s", record, type(error).__name__)


def _ask_with_retries(record: str, key: str) -> tuple[str, str | None]:
	outcome = ("Failed", "not_tried")
	for attempt in range(len(RETRY_WAITS) + 1):
		if attempt:
			time.sleep(RETRY_WAITS[attempt - 1])
		try:
			# Every try reads the address again. The account deletion removes it from the cache,
			# and the cache shows that at once, also to a job that is already waiting for its next try.
			email = frappe.cache.get(key)
			if isinstance(email, bytes):
				email = email.decode()
			outcome = _ask(record, email) if email else ("Failed", "address_missing")
		except Exception as error:
			outcome = ("Retry", type(error).__name__)
		email = None
		if outcome[0] != "Retry":
			return outcome
	return ("Failed", outcome[1])


def _ask(record: str, email: str) -> tuple[str, str | None]:
	token = service_token(frappe.conf.press_service_client_secret)
	response = requests.post(
		f"{frappe.conf.identity_sync_url.rstrip('/')}/v1/trial-signups",
		headers={"Authorization": f"Bearer {token}"},
		json={"email": email, "request_id": record},
		timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
		allow_redirects=False,
	)
	if response.status_code in RETRY_STATUSES:
		return ("Retry", f"status_{response.status_code}")
	if response.status_code != 200:
		return ("Failed", f"status_{response.status_code}")
	answer = response.json()
	if not isinstance(answer, dict) or answer.get("status") not in RESULTS:
		return ("Failed", "bad_answer")
	return ("Sent", None)


def _finish(record: str, link_status: str, reason: str | None) -> None:
	frappe.db.set_value(TRIAL_SIGNUP, record, "link_status", link_status)
	if reason:
		frappe.logger("press_tr").warning("Trial signup %s failed: %s", record, reason)


def pending_product(email: str) -> str | None:
	"""The product of the newest open trial request of this address, or None.

	Open requests past their time are closed here. No scheduled job does it.
	"""
	digest = _known_digest(email)
	if digest is None:
		return None
	now = frappe.utils.now_datetime()
	frappe.db.set_value(
		TRIAL_SIGNUP, {"email_digest": digest, "status": PENDING, "expires_at": ("<=", now)}, "status", EXPIRED
	)
	rows = frappe.get_all(
		TRIAL_SIGNUP,
		filters={"email_digest": digest, "status": PENDING, "expires_at": (">", now)},
		fields=["name", "product"],
		order_by="creation desc",
		limit=1,
	)
	return rows[0].product if rows else None


def pending_consent(email: str, product: str) -> dict:
	"""CC-P214: the kept consent of the newest open trial request of this address and product.

	An empty dict when there is none. Only the team fields of ``press_tr.terms`` are returned.
	"""
	digest = _known_digest(email)
	if digest is None:
		return {}
	rows = frappe.get_all(
		TRIAL_SIGNUP,
		filters={"email_digest": digest, "product": product, "status": PENDING},
		fields=["consent"],
		order_by="creation desc",
		limit=1,
	)
	try:
		kept = json.loads(rows[0].consent) if rows and rows[0].consent else {}
	except (TypeError, ValueError):
		kept = {}
	if not isinstance(kept, dict):
		return {}
	return {field: answer for field, answer in kept.items() if field in CONSENT_FIELDS}


def finish_pending(email: str, product: str) -> None:
	"""Close the open trial requests of this address for the started product."""
	digest = _known_digest(email)
	if digest is None:
		return
	# list-limit: every open request of one address for the started product must close.
	for name in frappe.get_all(
		TRIAL_SIGNUP,
		filters={"email_digest": digest, "product": product, "status": PENDING},
		pluck="name",
	):
		frappe.db.set_value(TRIAL_SIGNUP, name, "status", STARTED)


def forget(email: str) -> None:
	"""O-27: the account deletion removes the trial requests of the address too.

	The address of a queued request waits in the cache for up to one hour. It goes first, so a
	waiting job has nothing to send (AJA-6194).
	"""
	digest = _known_digest(email)
	if digest is None:
		return
	# list-limit: account deletion must clear every cached address of this email digest.
	for name in frappe.get_all(TRIAL_SIGNUP, filters={"email_digest": digest}, pluck="name"):
		frappe.cache.delete(_address_key(name))
	frappe.db.delete(TRIAL_SIGNUP, {"email_digest": digest})
