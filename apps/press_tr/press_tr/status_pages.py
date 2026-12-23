# SPDX-License-Identifier: AGPL-3.0
"""Product status pages of the Press host (white label, AJA-5457).

The tenant app is not installed on the Press host. These pages replace the stock "404", "message" and
"error" pages, so a visitor sees the product page and not the framework. The pages show only the
product texts below for an error. The raw error text may name the software behind the host, so it
never reaches the page.
"""

import sys

import frappe
from frappe import _
from frappe.utils import strip_html_tags


def error_texts(status: int) -> tuple[str, str]:
	if status == 403:
		return (
			_("You cannot open this page", context="press_tr"),
			_(
				"You do not have permission to see this page. Sign in with the right account and try again.",
				context="press_tr",
			),
		)
	if status == 404:
		return (
			_("Page not found", context="press_tr"),
			_("This address has no page. Check the address and try again.", context="press_tr"),
		)
	return (
		_("Something went wrong", context="press_tr"),
		_("The page could not be shown. Try again later.", context="press_tr"),
	)


def fill(context, status: int, title: str | None = None, text: str | None = None) -> None:
	"""Set the values that press_tr/templates/status_page.html reads."""
	context.http_status_code = status
	context.lang = frappe.local.lang or "en"
	if status >= 400:
		title, text = error_texts(status)
	elif not title:
		title = _("Message", context="press_tr")
	context.status_title = title
	context.status_text = text or ""


def message_status() -> int:
	"""Status of the "message" page. A permission error inside a page renders it without a status."""
	if isinstance(sys.exc_info()[1], frappe.PermissionError):
		return 403
	return int(frappe.local.response.get("http_status_code") or 200)


def fill_message(context) -> None:
	title = strip_html_tags(getattr(frappe.local, "message_title", "") or "").strip()
	text = strip_html_tags(getattr(frappe.local, "message", "") or "").strip()
	fill(context, message_status(), title, text)
