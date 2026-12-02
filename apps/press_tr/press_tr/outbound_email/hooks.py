"""Frappe hooks for G-17 and G-47 (O-69).

- `send_queued` is the `override_email_send` hook. Frappe calls it once per recipient inside its Email Queue
  loop. Frappe still writes the recipient status, the retry count and the error.
- `localize_subject` is the `make_email_body_message` hook. It replaces known Press subjects.
"""

import frappe
from outbound_mail import queue

from press_tr.outbound_email import messages


def send_queued(email_queue, sender, recipient, message):
	return queue.send_queued(frappe, email_queue, sender, recipient, message, per_plan=True)


def localize_subject(email):
	subject = messages.localized_subject(email.subject, translate=frappe._)
	if subject:
		email.subject = subject
		email.set_header("Subject", subject)
