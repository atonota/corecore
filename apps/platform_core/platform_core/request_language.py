# SPDX-License-Identifier: MIT
"""Keep the request language inside the open languages (owner decision D-19).

Frappe sets `frappe.local.lang` from `_lang`, the stored user language or the browser. It does not
know which languages the product opens. A user who picked German before it closed would then see
Frappe's German texts and formats next to the company language that the locale chain chooses.
This hook replaces a closed request language with the language of the chain, so the whole answer
uses one language. The stored `User.language` is not changed.
"""

import frappe

from platform_core.locale_chain import is_open_language, resolve_locale_chain


def keep_open_language(**_job) -> None:
	"""`before_request` and `auth_hooks` entry. An open language stays as Frappe chose it."""
	if is_open_language(getattr(frappe.local, "lang", None)):
		return
	user = getattr(getattr(frappe.local, "session", None), "user", None) or "Guest"
	frappe.local.lang = resolve_locale_chain(user, site=frappe).language_tag
