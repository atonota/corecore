# SPDX-License-Identifier: MIT
"""Risk tiers of a translation job and the steps that publish it (CC-P299).

A translation job carries one source text into one target language. The job's tier sets how much
human work the text needs before it is published:

- Tier 1 is legal, price and brand text. Machine translation is closed for this tier. Two different
  people approve the text: the market's local reviewer approves it, and another person publishes it.
- Tier 2 starts from a machine draft. A human corrects the draft, then the local reviewer approves it.
- Tier 3 is published without a human approval when its quality score reaches the threshold.
  Below the threshold it follows the human steps of tier 2.

The states are `Draft`, `Reviewed`, `Approved` and `Published`. Only the local reviewer of the
target market moves a job to `Approved`. The local reviewer is a user whose language is the target
language. The language is read through a `ReviewerDirectory`, so the rule needs no Frappe bench.

This module only decides. It calls no translation engine (out of scope for CC-P299) and writes no
file. `TranslationJobPolicy.check` runs on every save of `PLT Translation Job`, so no write path
skips the rule.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

DRAFT, REVIEWED, APPROVED, PUBLISHED = "Draft", "Reviewed", "Approved", "Published"
STATES = (DRAFT, REVIEWED, APPROVED, PUBLISHED)
HUMAN, MACHINE = "Human", "Machine"
TIER_STRICT, TIER_ASSISTED, TIER_AUTOMATIC = "1", "2", "3"
TIERS = (TIER_STRICT, TIER_ASSISTED, TIER_AUTOMATIC)
# Legal, price and brand text is always tier 1 (CC-P299).
TIER_STRICT_CONTENT = ("Legal", "Price", "Brand")
# Score scale is 0 to 1. A site can set its own value with `translation_quality_threshold`.
DEFAULT_QUALITY_THRESHOLD = 0.9
# These fields describe what is translated. They do not change after the draft is reviewed.
FROZEN_AFTER_DRAFT = ("source_text", "target_language", "tier", "content_type", "translated_text", "origin")
# Each approval stamp is written once, by the step itself.
STAMPS = ("reviewed_by", "first_approver", "second_approver")


class TranslationJobError(Exception):
	"""A save that breaks the translation job rule."""


class MachineTranslationRefusedError(TranslationJobError):
	"""Machine translation is asked for a tier 1 job."""


class ContentTierMismatchError(TranslationJobError):
	"""Legal, price or brand text is given a tier other than 1."""


class InvalidTransitionError(TranslationJobError):
	"""The state change is not one of the job's steps."""


class MissingTranslationError(TranslationJobError):
	"""The job moves on without a translated text."""


class MachineDraftRequiredError(TranslationJobError):
	"""A tier 2 job is reviewed without a machine draft."""


class NotLocalReviewerError(TranslationJobError):
	"""The approver is not the local reviewer of the target market."""


class SameApproverError(TranslationJobError):
	"""The second tier 1 approval comes from the person who gave the first."""


class QualityBelowThresholdError(TranslationJobError):
	"""A job is published without a human approval and its score is below the threshold."""


class FrozenFieldError(TranslationJobError):
	"""A reviewed job's text or an approval stamp is changed."""


class InvalidValueError(TranslationJobError):
	"""A tier, state, origin or score is outside its allowed values."""


class ReviewerDirectory(Protocol):
	def language_of(self, user: str) -> str | None:
		"""Return the language code of the user, or None when the user has none."""


def market(language: str | None) -> str:
	"""Return the primary language subtag, so `tr-TR` and `tr` name the same market."""
	return (language or "").replace("_", "-").split("-")[0].strip().lower()


class TranslationJobPolicy:
	"""Check one save of a translation job and return the stamps the save writes."""

	def __init__(self, reviewers: ReviewerDirectory, quality_threshold: float = DEFAULT_QUALITY_THRESHOLD):
		self.reviewers = reviewers
		self.quality_threshold = float(quality_threshold)

	def check_machine_request(self, job: Mapping[str, Any]) -> None:
		"""Refuse a machine translation for tier 1 text before any engine is asked."""
		if self._tier(job) == TIER_STRICT:
			raise MachineTranslationRefusedError(job.get("name"))

	def auto_publishable(self, job: Mapping[str, Any]) -> bool:
		"""Tell whether a tier 3 job may skip the human steps."""
		score = job.get("quality_score")
		return (
			self._tier(job) == TIER_AUTOMATIC and score is not None and float(score) >= self.quality_threshold
		)

	def check(self, before: Mapping[str, Any] | None, after: Mapping[str, Any], user: str) -> dict[str, str]:
		"""Check the change from `before` to `after` made by `user`.

		`before` is None for a new job. The result holds the approval stamps the controller writes.
		"""
		self._check_values(after)
		if self._tier(after) == TIER_STRICT and after.get("origin") == MACHINE:
			raise MachineTranslationRefusedError(after.get("name"))
		if after.get("content_type") in TIER_STRICT_CONTENT and self._tier(after) != TIER_STRICT:
			raise ContentTierMismatchError(after.get("content_type"))
		old = before.get("status") if before else DRAFT
		new = after.get("status") or DRAFT
		self._check_frozen(before, after, old)
		if old == new:
			if before is None and new != DRAFT:
				raise InvalidTransitionError(f"{old} -> {new}")
			return {}
		if not (after.get("translated_text") or "").strip():
			raise MissingTranslationError(after.get("name"))
		step = (old, new)
		if step == (DRAFT, REVIEWED):
			return self._review(after, user)
		if step == (REVIEWED, APPROVED):
			return self._approve(after, user)
		if new == PUBLISHED and old in (DRAFT, REVIEWED) and self._tier(after) == TIER_AUTOMATIC:
			if not self.auto_publishable(after):
				raise QualityBelowThresholdError(after.get("quality_score"))
			return {}
		if step == (APPROVED, PUBLISHED):
			return self._publish(after, user)
		raise InvalidTransitionError(f"{old} -> {new}")

	def _review(self, job: Mapping[str, Any], user: str) -> dict[str, str]:
		if self._tier(job) == TIER_ASSISTED and job.get("origin") != MACHINE:
			raise MachineDraftRequiredError(job.get("name"))
		return {"reviewed_by": user}

	def _approve(self, job: Mapping[str, Any], user: str) -> dict[str, str]:
		target = market(job.get("target_language"))
		if not target or not user or user == "Guest" or market(self.reviewers.language_of(user)) != target:
			raise NotLocalReviewerError(user)
		return {"first_approver": user}

	def _publish(self, job: Mapping[str, Any], user: str) -> dict[str, str]:
		if self._tier(job) != TIER_STRICT:
			return {}
		if not user or user == "Guest" or user == job.get("first_approver"):
			raise SameApproverError(user)
		return {"second_approver": user}

	def _check_frozen(self, before: Mapping[str, Any] | None, after: Mapping[str, Any], old: str) -> None:
		if before is None:
			if any(after.get(stamp) for stamp in STAMPS):
				raise FrozenFieldError("stamp")
			return
		for stamp in STAMPS:
			if (before.get(stamp) or "") != (after.get(stamp) or ""):
				raise FrozenFieldError(stamp)
		if old == DRAFT:
			return
		for field in FROZEN_AFTER_DRAFT:
			if _text(before.get(field)) != _text(after.get(field)):
				raise FrozenFieldError(field)
		if old == PUBLISHED and _text(before.get("quality_score")) != _text(after.get("quality_score")):
			raise FrozenFieldError("quality_score")

	def _check_values(self, job: Mapping[str, Any]) -> None:
		if self._tier(job) not in TIERS:
			raise InvalidValueError("tier")
		if (job.get("status") or DRAFT) not in STATES:
			raise InvalidValueError("status")
		if (job.get("origin") or HUMAN) not in (HUMAN, MACHINE):
			raise InvalidValueError("origin")
		score = job.get("quality_score")
		if score is not None and not 0 <= float(score) <= 1:
			raise InvalidValueError("quality_score")

	@staticmethod
	def _tier(job: Mapping[str, Any]) -> str:
		return str(job.get("tier") or "").strip()


def _text(field_value: Any) -> str:
	return "" if field_value is None else str(field_value)
