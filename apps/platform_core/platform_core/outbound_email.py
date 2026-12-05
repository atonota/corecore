"""Apply the shared outbound delivery policy to tenant Email Queue messages."""

import frappe
from outbound_mail import queue


def send_queued(email_queue, sender, recipient, message):
	return queue.send_queued(frappe, email_queue, sender, recipient, message)
