# SPDX-License-Identifier: AGPL-3.0
"""CC-P214 (G-23): the team record keeps every acceptance of the binding texts.

A card payment and a plan payment need three accepted texts: the distance sales contract, the
preliminary information form and the KVKK privacy notice. The trial request needs the privacy
notice. The marketing consent is a separate, optional box with its own fields.

The address and the version of every text come from the site config. The texts are never in the
code. A text without an address or a version closes the flow that needs it.

The team record keeps the version, the moment and the IP address of the last acceptance of each
text. An empty marketing box is kept too: the consent is "No", with its own moment and address.
"""

import frappe
from frappe import _

TEAM = "Team"
DISTANCE_SALES = "distance_sales_contract"
PRELIMINARY_INFORMATION = "preliminary_information"
PRIVACY_NOTICE = "privacy_notice"
MARKETING = "marketing_consent"
# The three texts a payment needs, in the order of the payment page.
PAYMENT_TEXTS = (DISTANCE_SALES, PRELIMINARY_INFORMATION, PRIVACY_NOTICE)
TRIAL_TEXTS = (PRIVACY_NOTICE,)
# Every team field this module writes. The trial record may carry only these.
TEAM_FIELDS = frozenset(
	[
		*(f"custom_ptr_{kind}_{part}" for kind in PAYMENT_TEXTS for part in ("version", "accepted_at", "accepted_ip")),
		*(f"custom_ptr_marketing_consent{part}" for part in ("", "_version", "_at", "_ip")),
	]
)


class TermsNotAcceptedError(frappe.ValidationError):
	http_status_code = 417


class TermsUnavailableError(frappe.ValidationError):
	http_status_code = 503


def text(kind):
	"""The address and the version of one text from the site config, or None when one is missing."""
	url, version = SETTINGS[kind]()
	if not isinstance(url, str) or not url or not isinstance(version, str) or not version:
		return None
	return {"url": url, "version": version}


def _privacy_notice():
	# The trial page named the privacy notice address with its own key before CC-P214. It still counts.
	url = getattr(frappe.conf, "press_privacy_notice_url", None) or getattr(
		frappe.conf, "press_trial_privacy_notice_url", None
	)
	return url, getattr(frappe.conf, "press_privacy_notice_version", None)


# Every key is written out, so the deploy settings scan sees which site config keys are read.
SETTINGS = {
	DISTANCE_SALES: lambda: (
		getattr(frappe.conf, "press_distance_sales_contract_url", None),
		getattr(frappe.conf, "press_distance_sales_contract_version", None),
	),
	PRELIMINARY_INFORMATION: lambda: (
		getattr(frappe.conf, "press_preliminary_information_url", None),
		getattr(frappe.conf, "press_preliminary_information_version", None),
	),
	PRIVACY_NOTICE: _privacy_notice,
	MARKETING: lambda: (
		getattr(frappe.conf, "press_marketing_consent_url", None),
		getattr(frappe.conf, "press_marketing_consent_version", None),
	),
}


def texts(kinds):
	"""The configured texts of a flow. A missing text closes the flow with 503."""
	found = {kind: text(kind) for kind in kinds}
	if not all(found.values()):
		raise TermsUnavailableError(_("The contract texts are not set up.", context="press_tr"))
	return found


def acceptance(kinds, accepted, marketing_consent):
	"""Check the boxes of one request and return the values to keep, without writing them.

	``accepted`` must be ``True``: the person ticked the box of the required texts. The marketing
	box may be ``True``, ``False`` or missing. A missing box is "No".
	"""
	required = texts(kinds)
	if accepted is not True:
		raise TermsNotAcceptedError(_("Accept the contract texts to continue.", context="press_tr"))
	if marketing_consent not in (True, False, None):
		raise TermsNotAcceptedError(_("The marketing consent must be yes or no.", context="press_tr"))
	marketing = text(MARKETING)
	if marketing_consent is True and marketing is None:
		# A yes without a shown text is no proof. The box is not offered without the text.
		raise TermsNotAcceptedError(_("The marketing consent text is not set up.", context="press_tr"))
	moment = frappe.utils.now_datetime()
	address = request_ip()
	values = {}
	for kind, shown in required.items():
		values[f"custom_ptr_{kind}_version"] = shown["version"]
		values[f"custom_ptr_{kind}_accepted_at"] = moment
		values[f"custom_ptr_{kind}_accepted_ip"] = address
	values["custom_ptr_marketing_consent"] = 1 if marketing_consent is True else 0
	values["custom_ptr_marketing_consent_version"] = marketing["version"] if marketing else None
	values["custom_ptr_marketing_consent_at"] = moment
	values["custom_ptr_marketing_consent_ip"] = address
	return values


def request_ip():
	"""The IP address of the request. Without it the acceptance has no proof and is refused."""
	address = getattr(frappe.local, "request_ip", None)
	if not isinstance(address, str) or not address:
		raise TermsNotAcceptedError(_("The acceptance needs a web request.", context="press_tr"))
	return address


def save(team, values):
	"""Write the kept values to the team record. The caller commits."""
	if values:
		frappe.db.set_value(TEAM, team, values)

