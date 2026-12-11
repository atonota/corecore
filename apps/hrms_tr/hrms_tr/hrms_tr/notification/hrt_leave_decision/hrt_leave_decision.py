"""Subject of the leave decision notification (G-107)."""

from frappe import _


def get_context(context):
	# The subject field holds 140 characters, so the two sentences are chosen here.
	if context["doc"].status == "Approved":
		decision = _("Your leave request was approved.", context="hrms_tr")
	else:
		decision = _("Your leave request was rejected.", context="hrms_tr")
	return {"decision": decision}
