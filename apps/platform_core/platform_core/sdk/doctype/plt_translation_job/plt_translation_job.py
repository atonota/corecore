# SPDX-License-Identifier: MIT
"""Translation job split by risk tier (CC-P299). The rule lives in `platform_core.sdk.translation_jobs`."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from platform_core.sdk import translation_jobs as rules

CONTEXT = "PLT Translation Job"
FIELDS = (
	"name",
	"source_text",
	"target_language",
	"content_type",
	"tier",
	"status",
	"origin",
	"translated_text",
	"quality_score",
	*rules.STAMPS,
)


class UserLanguages:
	"""Read the language of a user from the site's own User record."""

	def language_of(self, user):
		return frappe.db.get_value("User", user, "language")


def policy():
	threshold = frappe.conf.get("translation_quality_threshold") or rules.DEFAULT_QUALITY_THRESHOLD
	return rules.TranslationJobPolicy(UserLanguages(), threshold)


def _snapshot(doc):
	if doc is None:
		return None
	values = {field: doc.get(field) for field in FIELDS}
	if values["quality_score"] == "":
		values["quality_score"] = None
	return values


def _message(error):
	"""Return the translated message for a rule error. Each message is a literal for the catalog."""
	messages = {
		rules.MachineTranslationRefusedError: _(
			"Machine translation is closed for tier 1 text.", context=CONTEXT
		),
		rules.ContentTierMismatchError: _("Legal, price and brand text must be tier 1.", context=CONTEXT),
		rules.InvalidTransitionError: _(
			"This status change is not a step of the translation job.", context=CONTEXT
		),
		rules.MissingTranslationError: _("Enter the translated text first.", context=CONTEXT),
		rules.MachineDraftRequiredError: _(
			"A tier 2 job needs a machine draft before review.", context=CONTEXT
		),
		rules.NotLocalReviewerError: _(
			"Only the local reviewer of the target market approves the job.", context=CONTEXT
		),
		rules.SameApproverError: _(
			"A tier 1 job needs a second approval by a different person.", context=CONTEXT
		),
		rules.QualityBelowThresholdError: _(
			"The quality score is below the threshold. A human must approve the job.", context=CONTEXT
		),
		rules.FrozenFieldError: _("A reviewed translation and its approvals cannot change.", context=CONTEXT),
		rules.InvalidValueError: _("A value of the translation job is not allowed.", context=CONTEXT),
	}
	return messages.get(type(error), _("The translation job cannot be saved.", context=CONTEXT))


class PLTTranslationJob(Document):
	"""The desk and the REST API change `status` with a plain save. Apps call the step methods.

	Both paths run `validate`, so the approver stamps always name the session user.
	"""

	def validate(self):
		"""Check the tier rule on every save, so no write path skips it."""
		before = self.get_doc_before_save()
		try:
			stamps = policy().check(_snapshot(before), _snapshot(self), frappe.session.user)
		except rules.TranslationJobError as error:
			permission = isinstance(error, (rules.NotLocalReviewerError, rules.SameApproverError))
			frappe.throw(_message(error), frappe.PermissionError if permission else frappe.ValidationError)
		self.update(stamps)
		old = before.get("status") if before else rules.DRAFT
		if self.status == rules.PUBLISHED and old != rules.PUBLISHED:
			self.published_at = now_datetime()

	def request_machine_draft(self):
		"""Mark that the translation starts from a machine draft. Tier 1 is refused before any engine runs."""
		try:
			policy().check_machine_request(_snapshot(self))
		except rules.TranslationJobError as error:
			frappe.throw(_message(error), frappe.ValidationError)
		self.origin = rules.MACHINE
		self.save()
		return self.status

	def mark_reviewed(self):
		"""Record the human correction of the draft."""
		return self._move(rules.REVIEWED)

	def approve(self):
		"""Approve as the local reviewer of the target market."""
		return self._move(rules.APPROVED)

	def publish(self):
		"""Publish the job. Tier 1 needs a second approver; tier 3 may skip humans above the threshold."""
		return self._move(rules.PUBLISHED)

	def _move(self, status):
		# A repeated step is not a new approval, so it is refused instead of saved as a no-op.
		if self.status == status:
			frappe.throw(_message(rules.InvalidTransitionError()), frappe.ValidationError)
		self.status = status
		self.save()
		return self.status
