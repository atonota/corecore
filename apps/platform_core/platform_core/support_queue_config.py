# SPDX-License-Identifier: MIT
"""Support constants and follow-the-sun queue configuration contract (CC-P315, CC-P495).

Split out of `platform_core.customer_support`, which re-exports every public name.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TICKET_DOCTYPE = "HD Ticket"
# Helpdesk is a separate app (CC-P385, docs/decisions/0048-helpdesk-telephony-trial.md); the core never requires it.
HELPDESK_APP = "helpdesk"
HELPDESK_TEAM_DOCTYPE = "HD Team"
COMMUNICATION_DOCTYPE = "Communication"
FILE_DOCTYPE = "File"
TRANSLATION_CONTEXT = "platform_core.support"
MAX_TICKET_ID_LENGTH = 140
MAX_SUBJECT_LENGTH = 140
MAX_MESSAGE_LENGTH = 20000
MAX_ATTACHMENTS_PER_REPLY = 20
# Upper bound of messages returned by `get_ticket`; the oldest messages come first.
MAX_TICKET_MESSAGES = 500
DEFAULT_TICKET_PAGE_LENGTH = 20
MAX_TICKET_PAGE_LENGTH = 50
CUSTOMER_EDITABLE_STATUSES = frozenset({"Open", "Closed"})
FILE_KEY_SUBFOLDER = ".support_file_keys"
DEFAULT_CUSTOMER_LANGUAGE = "en-GB"
DEFAULT_CUSTOMER_TIME_ZONE = "UTC"
FALLBACK_OPEN_LANGUAGES = frozenset({"en", "tr"})
SUPPORT_QUEUES_FILENAME = "support_queues.json"
DEFAULT_SUPPORT_QUEUES_FILE = Path(__file__).resolve().parent / "config" / SUPPORT_QUEUES_FILENAME
LOCALES_CONTRACT_FILENAME = "locales.json"
ALLOWED_CREATE_FIELDS = frozenset({"subject", "description"})
WEEKDAY_NAMES = (
	"monday",
	"tuesday",
	"wednesday",
	"thursday",
	"friday",
	"saturday",
	"sunday",
)
QUEUE_IDENTIFIER_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
LANGUAGE_TAG_PATTERN = re.compile(r"^([a-z]{2,3})(?:-([A-Z][a-z]{3}))?(?:-([A-Z]{2}|[0-9]{3}))?$")
TIME_ZONE_PATTERN = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+)+)$")
CLOCK_HHMM_PATTERN = re.compile(r"^([0-9]{2}):([0-9]{2})$")
TOP_LEVEL_QUEUE_CONFIG_KEYS = frozenset({"status", "default_queue", "fallback_languages", "queues"})
QUEUE_RULE_KEYS = frozenset(
	{"queue", "description", "languages", "time_zone", "working_days", "start_time", "end_time"}
)
# CC-P707: the Helpdesk `HD Team` of a queue. Its own `Assignment Rule` assigns the ticket.
OPTIONAL_QUEUE_RULE_KEYS = frozenset({"helpdesk_team"})
MAX_HELPDESK_TEAM_LENGTH = 140


class SupportQueueConfigError(ValueError):
	"""Raised when the support queue routing configuration file violates its contract."""


class DuplicateSupportQueueKeyError(SupportQueueConfigError):
	"""Raised when a JSON object in the support queue configuration file repeats a key."""


def _unique_json_pairs(raw_pairs: list[tuple[str, object]]) -> dict[str, object]:
	parsed_map: dict[str, object] = {}
	for pair_key, pair_content in raw_pairs:
		if pair_key in parsed_map:
			raise DuplicateSupportQueueKeyError(f"Support queue configuration repeats the key {pair_key!r}.")
		parsed_map[pair_key] = pair_content
	return parsed_map


def normalize_language_tag(raw_tag: object) -> tuple[str, str] | None:
	"""Normalize a BCP 47 tag into `(canonical_tag, lowercase_base_language)` or `None`."""
	if not isinstance(raw_tag, str) or not raw_tag.strip():
		return None
	tag_parts = raw_tag.strip().replace("_", "-").split("-")
	normalized_parts = [tag_parts[0].lower()]
	for segment in tag_parts[1:]:
		normalized_parts.append(segment.title() if len(segment) == 4 else segment.upper())
	candidate_tag = "-".join(normalized_parts)
	tag_match = LANGUAGE_TAG_PATTERN.fullmatch(candidate_tag)
	if tag_match is None:
		return None
	return candidate_tag, tag_match.group(1)


def is_valid_time_zone(raw_zone: object) -> bool:
	"""True when `raw_zone` is a valid IANA time zone name loadable by `ZoneInfo`."""
	if not isinstance(raw_zone, str) or not TIME_ZONE_PATTERN.fullmatch(raw_zone.strip()):
		return False
	try:
		ZoneInfo(raw_zone.strip())
	except (ValueError, KeyError, OSError):
		return False
	return True


def _parse_clock_minutes(raw_time: object, *, allow_end_of_day: bool) -> int:
	if not isinstance(raw_time, str):
		raise SupportQueueConfigError("Queue schedule times must be HH:MM strings.")
	clock_match = CLOCK_HHMM_PATTERN.fullmatch(raw_time.strip())
	if clock_match is None:
		raise SupportQueueConfigError(f"Invalid queue schedule time {raw_time!r}.")
	hours_num = int(clock_match.group(1), 10)
	minutes_num = int(clock_match.group(2), 10)
	if allow_end_of_day and hours_num == 24 and minutes_num == 0:
		return 24 * 60
	if hours_num > 23 or minutes_num > 59:
		raise SupportQueueConfigError(f"Out-of-range queue schedule time {raw_time!r}.")
	return hours_num * 60 + minutes_num


@dataclass(frozen=True, slots=True)
class CustomerLocaleProfile:
	"""Customer language and time zone resolved from user settings on the server."""

	language: str
	base_language: str
	time_zone: str


@dataclass(frozen=True, slots=True)
class SupportQueueRule:
	"""Working-hours and language rule for one follow-the-sun support queue."""

	queue: str
	description: str
	languages: tuple[str, ...]
	language_keys: frozenset[str]
	time_zone: str
	working_days: frozenset[str]
	start_minutes: int
	end_minutes: int
	helpdesk_team: str = ""

	def matches_language(self, language_code: str) -> bool:
		lowered = language_code.lower()
		base_code = lowered.split("-", 1)[0]
		return lowered in self.language_keys or base_code in self.language_keys

	def is_open_at(self, opened_at: datetime) -> bool:
		if not isinstance(opened_at, datetime) or opened_at.tzinfo is None or opened_at.utcoffset() is None:
			raise ValueError("Queue routing requires a timezone-aware datetime.")
		local_moment = opened_at.astimezone(ZoneInfo(self.time_zone))
		weekday_index = local_moment.weekday()
		weekday_name = WEEKDAY_NAMES[weekday_index]
		elapsed_seconds = (
			local_moment.hour * 3600
			+ local_moment.minute * 60
			+ local_moment.second
			+ (1 if local_moment.microsecond else 0)
		)
		start_seconds = self.start_minutes * 60
		end_seconds = self.end_minutes * 60
		if self.start_minutes < self.end_minutes:
			return weekday_name in self.working_days and start_seconds <= elapsed_seconds < end_seconds
		previous_weekday = WEEKDAY_NAMES[(weekday_index - 1) % 7]
		if weekday_name in self.working_days and elapsed_seconds >= start_seconds:
			return True
		return previous_weekday in self.working_days and elapsed_seconds < end_seconds


@dataclass(frozen=True, slots=True)
class SupportQueueConfig:
	"""Validated follow-the-sun queue routing configuration."""

	default_queue: str
	fallback_languages: tuple[str, ...]
	queues: tuple[SupportQueueRule, ...]


@dataclass(frozen=True, slots=True)
class QueueRoutingDecision:
	"""Selected support queue and the rule stage that chose it."""

	queue: str
	reason: str
	helpdesk_team: str = ""


def check_support_queue_config(raw_config: object) -> SupportQueueConfig:
	"""Validate parsed queue routing rules and construct a `SupportQueueConfig`."""
	if not isinstance(raw_config, Mapping):
		raise SupportQueueConfigError("Support queue configuration must be a JSON object.")
	unknown_top_keys = set(raw_config) - TOP_LEVEL_QUEUE_CONFIG_KEYS
	if unknown_top_keys:
		raise SupportQueueConfigError(
			f"Unknown top-level keys in support queue configuration: {sorted(unknown_top_keys)}."
		)
	default_queue = raw_config.get("default_queue")
	if not isinstance(default_queue, str) or not QUEUE_IDENTIFIER_PATTERN.fullmatch(default_queue):
		raise SupportQueueConfigError("default_queue must be a lowercase queue identifier.")

	raw_fallbacks = raw_config.get("fallback_languages", [])
	if not isinstance(raw_fallbacks, Sequence) or isinstance(raw_fallbacks, (str, bytes)):
		raise SupportQueueConfigError("fallback_languages must be a list of language tags.")
	fallback_languages: list[str] = []
	for lang_entry in raw_fallbacks:
		normalized_fallback = normalize_language_tag(lang_entry)
		if normalized_fallback is None:
			raise SupportQueueConfigError(f"Invalid fallback language {lang_entry!r}.")
		canonical_fallback = normalized_fallback[0].lower()
		if canonical_fallback not in fallback_languages:
			fallback_languages.append(canonical_fallback)

	raw_queues = raw_config.get("queues")
	if not isinstance(raw_queues, Sequence) or isinstance(raw_queues, (str, bytes)):
		raise SupportQueueConfigError("queues must be a list of queue rule objects.")
	queue_rules: list[SupportQueueRule] = []
	seen_queues: set[str] = set()
	for rule_entry in raw_queues:
		if not isinstance(rule_entry, Mapping) or set(rule_entry) - OPTIONAL_QUEUE_RULE_KEYS != QUEUE_RULE_KEYS:
			raise SupportQueueConfigError(f"Each queue entry requires exact keys {sorted(QUEUE_RULE_KEYS)}.")
		queue_id = rule_entry["queue"]
		if not isinstance(queue_id, str) or not QUEUE_IDENTIFIER_PATTERN.fullmatch(queue_id):
			raise SupportQueueConfigError(f"Invalid queue identifier {queue_id!r}.")
		if queue_id in seen_queues:
			raise SupportQueueConfigError(f"Duplicate queue identifier {queue_id!r}.")
		seen_queues.add(queue_id)

		rule_description = rule_entry["description"]
		if not isinstance(rule_description, str) or not rule_description.strip():
			raise SupportQueueConfigError(f"Queue {queue_id!r} requires a non-empty description.")

		raw_languages = rule_entry["languages"]
		if (
			not isinstance(raw_languages, Sequence)
			or isinstance(raw_languages, (str, bytes))
			or not raw_languages
		):
			raise SupportQueueConfigError(f"Queue {queue_id!r} requires at least one language.")
		normalized_languages: list[str] = []
		for lang_entry in raw_languages:
			parsed_lang = normalize_language_tag(lang_entry)
			if parsed_lang is None:
				raise SupportQueueConfigError(
					f"Queue {queue_id!r} has an invalid language tag {lang_entry!r}."
				)
			normalized_languages.append(parsed_lang[0])

		zone_name = rule_entry["time_zone"]
		if not isinstance(zone_name, str) or not is_valid_time_zone(zone_name):
			raise SupportQueueConfigError(f"Queue {queue_id!r} has an invalid IANA time zone {zone_name!r}.")

		raw_days = rule_entry["working_days"]
		if not isinstance(raw_days, Sequence) or isinstance(raw_days, (str, bytes)) or not raw_days:
			raise SupportQueueConfigError(f"Queue {queue_id!r} requires at least one working day.")
		seen_days: set[str] = set()
		for day_entry in raw_days:
			if not isinstance(day_entry, str) or day_entry not in WEEKDAY_NAMES:
				raise SupportQueueConfigError(f"Queue {queue_id!r} has an invalid working day {day_entry!r}.")
			if day_entry in seen_days:
				raise SupportQueueConfigError(f"Queue {queue_id!r} repeats working day {day_entry!r}.")
			seen_days.add(day_entry)

		start_minutes = _parse_clock_minutes(rule_entry["start_time"], allow_end_of_day=False)
		end_minutes = _parse_clock_minutes(rule_entry["end_time"], allow_end_of_day=True)
		if start_minutes == end_minutes:
			raise SupportQueueConfigError(f"Queue {queue_id!r} cannot have equal start_time and end_time.")
		team_name = rule_entry.get("helpdesk_team", "")
		if not isinstance(team_name, str) or len(team_name.strip()) > MAX_HELPDESK_TEAM_LENGTH:
			raise SupportQueueConfigError(f"Queue {queue_id!r} has an invalid helpdesk_team.")

		queue_rules.append(
			SupportQueueRule(
				queue=queue_id,
				description=rule_description.strip(),
				languages=tuple(normalized_languages),
				language_keys=frozenset(tag.lower() for tag in normalized_languages),
				time_zone=zone_name.strip(),
				working_days=frozenset(seen_days),
				start_minutes=start_minutes,
				end_minutes=end_minutes,
				helpdesk_team=team_name.strip(),
			)
		)

	return SupportQueueConfig(
		default_queue=default_queue,
		fallback_languages=tuple(fallback_languages),
		queues=tuple(queue_rules),
	)


def load_support_queue_config(raw_json_text: str) -> SupportQueueConfig:
	"""Parse and validate JSON text of a support queue configuration file."""
	if not isinstance(raw_json_text, str):
		raise SupportQueueConfigError("Support queue configuration text must be a string.")
	try:
		parsed_document = json.loads(raw_json_text, object_pairs_hook=_unique_json_pairs)
	except json.JSONDecodeError as decode_error:
		raise SupportQueueConfigError("Support queue configuration is not valid JSON.") from decode_error
	return check_support_queue_config(parsed_document)


def read_support_queue_config_file(path: Path = DEFAULT_SUPPORT_QUEUES_FILE) -> SupportQueueConfig:
	"""Read and validate a support queue configuration JSON file from disk."""
	return load_support_queue_config(Path(path).read_text(encoding="utf-8"))
