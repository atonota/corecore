# SPDX-License-Identifier: AGPL-3.0
"""Tell a Suite page who is signed in, without a cookie.

Suite's screens read the person from readable cookies. The core keeps those cookies inside the server
(`platform_core.identity.info_cookies`), so Suite would think that nobody is signed in and would
send the person to the sign-in page again and again. This hook writes the three values into the
Suite page itself. No cookie leaves the server. The values only choose what the screen shows: the
server still checks the session on every request.
"""

import json
from hashlib import sha256
from html import escape
from pathlib import Path
from urllib.parse import quote

from suite_modules.products import is_suite_page

HEAD = b"<head>"
BACK_FILE = Path(__file__).parent / "public" / "back_to_panel.js"
# Browsers keep files under `/assets` for a long time. The version changes only when the file changes.
BACK_VERSION = sha256(BACK_FILE.read_bytes()).hexdigest()[:12]
BACK_WORDS = {
	"tr": {
		"label": "Panele dön",
		"short": "Panel",
		"opening": "Panel açılıyor",
		"opening-short": "Açılıyor",
		"unsaved": "Kaydedilmemiş bir yazınız olabilir. Yine de çıkmak istiyor musunuz?",
	},
	"en": {
		"label": "Back to the panel",
		"short": "Panel",
		"opening": "Loading the panel",
		"opening-short": "Loading",
		"unsaved": "Some of your changes may not be saved. Do you still want to leave?",
	},
}
"""Short texts are for narrow places. The full text always contains the short one."""


def person_script(values: dict[str, str]) -> str:
	"""Return a script that adds the values to what the page reads from `document.cookie`."""
	cookie_text = "; ".join(f"{name}={quote(text or '', safe='')}" for name, text in values.items())
	return (
		"<script>(()=>{const own=Object.getOwnPropertyDescriptor(Document.prototype,'cookie'),"
		f"person={json.dumps(cookie_text)};"
		"Object.defineProperty(document,'cookie',{configurable:true,"
		"get(){const c=own.get.call(document);return c?c+'; '+person:person},"
		"set(v){own.set.call(document,v)}})})()</script>"
	)


def back_script(lang: str | None) -> str:
	"""Return the script tag that adds the link back to the core's panel."""
	code = (lang or "").replace("_", "-").split("-", 1)[0].lower()
	code = code if code in BACK_WORDS else "en"
	words = "".join(f' data-{name}="{escape(word)}"' for name, word in BACK_WORDS[code].items())
	return (
		f'<script defer src="/assets/suite_modules/back_to_panel.js?v={BACK_VERSION}"'
		f'{words} data-lang="{code}"></script>'
	)


def add_person(page: bytes, values: dict[str, str], extra: str = "") -> bytes:
	return page.replace(HEAD, HEAD + (person_script(values) + extra).encode(), 1)


def after_request(response=None, request=None) -> None:
	import frappe

	if response is None or request is None or response.status_code != 200 or response.is_streamed:
		return
	if response.mimetype != "text/html" or b"/assets/suite/frontend/" not in response.data:
		return
	user = frappe.session.user if getattr(frappe.local, "session", None) else "Guest"
	if user == "Guest":
		return
	full_name, image = frappe.db.get_value("User", user, ["full_name", "user_image"])
	response.data = add_person(
		response.data,
		{"user_id": user, "full_name": full_name, "user_image": image},
		back_script(frappe.local.lang) if is_suite_page(request.path) else "",
	)


def ensure_page_token() -> None:
	"""Create the session's form token once, also when several Suite pages open at the same moment.

	The Suite page writes this token into the session row. Without the lock, parallel pages make
	different tokens and only the last one works. MariaDB 11.8 also refuses the second of two
	parallel writes (error 1020), so that page would answer with a 500.
	"""
	import frappe

	session = frappe.local.session_obj
	if session.data.data.csrf_token:
		return
	key = f"suite_page_token:{session.sid_hash}"
	with frappe.cache.lock(f"{key}:lock", timeout=10, blocking_timeout=5):
		# The session row is not a safe place to look: a parallel request can still write its old copy.
		token = frappe.cache.get_value(key, expires=True) or frappe.generate_hash()
		frappe.cache.set_value(key, token, expires_in_sec=600)
		session.data.data.csrf_token = token
		try:
			frappe.db.rollback()
			session.update(force=True)
		except frappe.QueryDeadlockError:
			frappe.db.rollback()
