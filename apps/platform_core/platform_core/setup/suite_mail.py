# SPDX-License-Identifier: MIT
"""SU-14: Suite's mail dependencies are checked apart, and a site without mail keeps its other products.

Contract: `contracts/platform_core-suite-mail.openapi.yaml`. Suite is pinned at the commit below
(docs/decisions/0053-suite-trial.md). Its README section "Mail Servers, Mailroom and Suite Cloud"
and `suite/mail/__init__.py` name what mail needs:

- jmap: Mail and Calendar need only the JMAP URL in Mail Settings (`suite.mail.is_server_configured`).
- stalwart: that JMAP server is a Stalwart cluster. The site holds only its URL and no admin
  credentials, so the cluster counts as set up exactly when the JMAP URL is.
- mailroom: mail administration and Mail accounts need the mail directory
  (`suite.mail.is_directory_configured`).
- suite_cloud: the plan, site suspension and Meet calls need the three Suite Cloud keys of the site
  config (`suite.mail.is_configured`).

Drive, Writer, Sheets, Slides and Draw need none of them. The check only reads settings through
Suite's own functions. It opens no connection, sends no email and changes no Suite file.
"""

from __future__ import annotations

from importlib import import_module

import frappe

SUITE_APP = "suite"
SUITE_COMMIT = "66a0209221d1eaee26042cdaadda8d26ff3a6f1a"
SUITE_CHECKS = {
	"jmap": "is_server_configured",
	"mailroom": "is_directory_configured",
	"suite_cloud": "is_configured",
}
PRODUCT_NEEDS = {
	"drive": (),
	"writer": (),
	"sheets": (),
	"slides": (),
	"draw": (),
	"mail": ("jmap", "stalwart"),
	"calendar": ("jmap", "stalwart"),
	"mail_admin": ("mailroom",),
	"meet": ("suite_cloud",),
}
READY, MISSING, ERROR, NOT_INSTALLED = "ready", "missing", "error", "not_installed"


def check_dependency(name: str) -> str:
	"""Ask Suite whether one dependency is set up. A failure stays in this dependency only."""
	try:
		mail = import_module("suite.mail")
		return READY if getattr(mail, SUITE_CHECKS[name])() else MISSING
	except Exception:
		# The error text may carry settings values, so only the state leaves this function.
		return ERROR


def read_mail_dependencies() -> dict:
	"""Report each mail dependency and, for each Suite product, whether it can be used now."""
	installed = SUITE_APP in (frappe.get_installed_apps() or ())
	dependencies = {name: check_dependency(name) if installed else NOT_INSTALLED for name in SUITE_CHECKS}
	dependencies["stalwart"] = dependencies["jmap"]
	products = {}
	for product, needs in PRODUCT_NEEDS.items():
		missing = [name for name in needs if dependencies[name] != READY]
		products[product] = {"available": installed and not missing, "missing": missing}
	return {
		"suite_installed": installed,
		"suite_commit": SUITE_COMMIT,
		"dependencies": {name: dependencies[name] for name in ("jmap", "stalwart", "mailroom", "suite_cloud")},
		"products": products,
	}


@frappe.whitelist(methods=["GET"])
def get_mail_dependencies() -> dict:
	"""Return the state of JMAP, Stalwart, Mailroom and Suite Cloud and which Suite products work. System Manager only."""
	frappe.only_for("System Manager")
	# Frappe's own object permission: only roles that may read System Settings see site setup.
	if not frappe.has_permission("System Settings", "read"):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	return read_mail_dependencies()
