# SPDX-License-Identifier: MIT
"""Keep the request language inside the open languages (owner decision D-19).

Frappe sets `frappe.local.lang` from `_lang`, the stored user language or the browser. It does not
know which languages the product opens. A user who picked German before it closed would then see
Frappe's German texts and formats next to the company language that the locale chain chooses.
This hook replaces a closed request language with the language of the chain, so the whole answer
uses one language. The stored `User.language` is not changed.
"""

import frappe
from frappe.translate import get_user_lang

from platform_core.locale_chain import is_open_language, resolve_locale_chain


def keep_open_language(**_job) -> None:
	"""`before_request` and `auth_hooks` entry. An open language stays as Frappe chose it."""
	if is_open_language(getattr(frappe.local, "lang", None)):
		return
	user = getattr(getattr(frappe.local, "session", None), "user", None) or "Guest"
	frappe.local.lang = resolve_locale_chain(user, site=frappe).language_tag


def keep_open_job_language(**_job) -> None:
	"""`before_job` entry. A worker has no request, so Frappe reads the language of the job's user.

	Frappe does that at the first translated text, unless `lang_resolved` is set. A closed language
	is replaced here before that. A job whose user has an open language keeps Frappe's own way.
	"""
	job = getattr(frappe.local, "job", None)
	user = getattr(job, "user", None)
	if not user or is_open_language(get_user_lang(user)):
		return
	frappe.local.lang = resolve_locale_chain(user, site=frappe, with_session=False).language_tag
	job.lang_resolved = True
