# SPDX-License-Identifier: MIT
"""CC-P710 (Utopia HYB-MKT02): pure domain port and conditional campaign transition rules."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

TERMINAL_STATUSES = frozenset({"Unsubscribed", "Completed"})


class CampaignTransitionPermissionError(PermissionError):
	"""Session role is not permitted to inspect or transition campaign journeys."""

	http_status_code = 403


class TenantScopeError(PermissionError):
	"""Requested tenant does not match the active site scope."""

	http_status_code = 403


@dataclass(frozen=True, slots=True)
class TransitionRule:
	source_campaign: str
	next_campaign: str | None = None
	recipient_type: str = "Lead"


@dataclass(frozen=True, slots=True)
class ConversionSignal:
	tenant_id: str
	event_key: str
	recipient_type: str
	recipient: str
	converted: bool
	start_date: str


@dataclass(frozen=True, slots=True)
class JourneySnapshot:
	name: str
	campaign_name: str
	recipient_type: str
	recipient: str
	status: str


@dataclass(frozen=True, slots=True)
class TransitionOutcome:
	stopped: tuple[str, ...]
	started: str | None
	reason: str


@runtime_checkable
class CampaignJourneyPort(Protocol):
	"""Domain port over the single campaign data owner without exposing external record classes."""

	def authorize(self, tenant_id: str, *, creates_journey: bool) -> None: ...
	def journeys_for(self, tenant_id: str, campaign_name: str, recipient_type: str, recipient: str) -> Iterable[JourneySnapshot]: ...
	def stop_journey(self, tenant_id: str, journey_name: str) -> None: ...
	def start_journey(self, tenant_id: str, campaign_name: str, recipient_type: str, recipient: str, start_date: str) -> str: ...


@runtime_checkable
class CampaignAdvisorPort(Protocol):
	"""Read-only AI suggestion port; never writes records or receives recipient contact data."""

	def propose_next_campaign(self, source_campaign: str, choices: tuple[str, ...], summary: str) -> dict[str, str]: ...


def apply_conversion_transition(
	signal: ConversionSignal,
	rule: TransitionRule,
	*,
	port: CampaignJourneyPort,
	seen_events: set[tuple[str, str, str]] | None = None,
) -> TransitionOutcome:
	"""Stop active source journeys on conversion and open at most one follow-up journey."""
	port.authorize(signal.tenant_id, creates_journey=bool(rule.next_campaign))
	if not signal.converted or not signal.recipient or signal.recipient_type != rule.recipient_type:
		return TransitionOutcome((), None, "not_converted")
	dedup_key = (signal.tenant_id, signal.event_key, rule.source_campaign)
	if seen_events is not None and dedup_key in seen_events:
		return TransitionOutcome((), None, "duplicate_event")

	stopped: list[str] = []
	for journey in port.journeys_for(signal.tenant_id, rule.source_campaign, signal.recipient_type, signal.recipient):
		if journey.status not in TERMINAL_STATUSES:
			port.stop_journey(signal.tenant_id, journey.name)
			stopped.append(journey.name)

	started: str | None = None
	if rule.next_campaign:
		# Check all statuses because upstream Email Campaign only checks In Progress and Scheduled.
		existing = tuple(port.journeys_for(signal.tenant_id, rule.next_campaign, signal.recipient_type, signal.recipient))
		if not existing:
			started = port.start_journey(signal.tenant_id, rule.next_campaign, signal.recipient_type, signal.recipient, signal.start_date)

	if seen_events is not None:
		seen_events.add(dedup_key)
	return TransitionOutcome(tuple(stopped), started, "transitioned" if (stopped or started) else "already_settled")


def suggest_next_campaign(
	source_campaign: str, choices: Iterable[str], summary: str, *, advisor: CampaignAdvisorPort
) -> dict[str, object]:
	"""Propose a follow-up campaign without writing data or sharing contact identifiers."""
	cleaned_summary = str(summary or "").strip()
	if "@" in cleaned_summary:
		raise ValueError("Summary must not share recipient email or contact identifiers.")
	allowed = tuple(choice for choice in choices if isinstance(choice, str) and choice and choice != source_campaign)
	if not allowed:
		raise ValueError("At least one candidate campaign is required.")
	proposal = advisor.propose_next_campaign(source_campaign, allowed, cleaned_summary)
	chosen = proposal.get("next_campaign")
	if chosen not in allowed:
		raise ValueError("Suggested campaign is not one of the allowed candidates.")
	return {"next_campaign": chosen, "reason": str(proposal.get("reason") or ""), "needs_human_approval": True}
