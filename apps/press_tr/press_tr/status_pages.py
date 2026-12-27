# SPDX-License-Identifier: AGPL-3.0
# ruff: noqa: RUF001
"""Product status pages and localized status announcement templates (AJA-5457, CC-P316).

The tenant app is not installed on the Press host. These pages replace the stock "404", "message" and
"error" pages, so a visitor sees the product page and not the framework. The pages show only the
product texts below for an error. The raw error text may name the software behind the host, so it
never reaches the page.

Operations also sends outage, scheduled maintenance and service recovery announcements from the same
module (CC-P316). Each announcement renders its template in the recipient's open language and formats
dates and times in the recipient's time zone without creating a background status page service.
"""

import hashlib
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import parseaddr
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import strip_html_tags

# Copy of contracts/locales.json. contracts/tests/test_locale_contract.py checks parity.
OPEN_LANGUAGES = ("en", "tr")
DEFAULT_LOCALE = "en-GB"
LOCALE_ORDER = ("recipient", "tenant", "default")
DEFAULT_TIME_ZONE = "UTC"
OPERATOR_ROLE = "System Manager"
EMAIL_SUPPRESSION_DOCTYPE = "PTR Email Suppression"
PANEL_SAVEPOINT = "ptr_panel_announcement"
ANNOUNCEMENT_CONTEXT = "press_tr.announcement"
ANNOUNCEMENT_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates" / "announcements"

OUTAGE_KEY = "status.outage_announcement"
MAINTENANCE_KEY = "status.maintenance_announcement"
RECOVERY_KEY = "status.recovery_announcement"

MONTHS = {
	"en": (
		"January",
		"February",
		"March",
		"April",
		"May",
		"June",
		"July",
		"August",
		"September",
		"October",
		"November",
		"December",
	),
	"tr": (
		"Ocak",
		"Şubat",
		"Mart",
		"Nisan",
		"Mayıs",
		"Haziran",
		"Temmuz",
		"Ağustos",
		"Eylül",
		"Ekim",
		"Kasım",
		"Aralık",
	),
}
MONTH_FIRST_REGIONS = frozenset({"US"})
RTL_SCRIPTS = frozenset({"Adlm", "Arab", "Hebr", "Mand", "Nkoo", "Rohg", "Samr", "Syrc", "Thaa"})
RTL_LANGUAGES = frozenset({"ar", "ckb", "dv", "fa", "he", "ps", "sd", "ug", "ur", "yi"})
TIME_ZONE_PATTERN = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")
ISO_INSTANT_PATTERN = re.compile(
	r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$"
)
JINJA_COMMENT_PATTERN = re.compile(r"\{#.*?#\}", re.DOTALL)
JINJA_EXPRESSION_PATTERN = re.compile(r"\{\{\s*(.*?)\s*\}\}", re.DOTALL)
TRANSLATED_CALL_PATTERN = re.compile(
	r'^_\(\s*(["\'])(?P<source>.*?)\1\s*,\s*context\s*=\s*(["\'])(?P<context>.*?)\3\s*\)'
	r'(?P<format_tail>\.format\(service=service\))?\s*\|\s*e$',
	re.DOTALL,
)
VARIABLE_FILTER_PATTERN = re.compile(r"^(?P<field>[a-z][a-z0-9_]*)\s*\|\s*e$")


def error_texts(status: int) -> tuple[str, str]:
	if status == 403:
		return (
			_("You cannot open this page", context="press_tr"),
			_(
				"You do not have permission to see this page. Sign in with the right account and try again.",
				context="press_tr",
			),
		)
	if status == 404:
		return (
			_("Page not found", context="press_tr"),
			_("This address has no page. Check the address and try again.", context="press_tr"),
		)
	return (
		_("Something went wrong", context="press_tr"),
		_("The page could not be shown. Try again later.", context="press_tr"),
	)


def fill(context, status: int, title: str | None = None, text: str | None = None) -> None:
	"""Set the values that press_tr/templates/status_page.html reads."""
	context.http_status_code = status
	context.lang = frappe.local.lang or "en"
	if status >= 400:
		title, text = error_texts(status)
	elif not title:
		title = _("Message", context="press_tr")
	context.status_title = title
	context.status_text = text or ""


def message_status() -> int:
	"""Status of the "message" page. A permission error inside a page renders it without a status."""
	if isinstance(sys.exc_info()[1], frappe.PermissionError):
		return 403
	return int(frappe.local.response.get("http_status_code") or 200)


def fill_message(context) -> None:
	title = strip_html_tags(getattr(frappe.local, "message_title", "") or "").strip()
	text = strip_html_tags(getattr(frappe.local, "message", "") or "").strip()
	fill(context, message_status(), title, text)


def _clean_service_name(service: str) -> str:
	if not isinstance(service, str) or not service.strip():
		raise ValueError("A non-empty service name is required.")
	return service.strip()


def parse_announcement_instant(instant: datetime | str) -> datetime:
	"""Return a UTC-aware datetime from an aware datetime or an ISO 8601 instant with offset."""
	if isinstance(instant, str):
		text = instant.strip()
		if not ISO_INSTANT_PATTERN.match(text):
			raise ValueError("Instant text must be ISO 8601 with an explicit UTC offset.")
		normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
		parsed = datetime.fromisoformat(normalized)
		return parsed.astimezone(UTC)
	if not isinstance(instant, datetime) or isinstance(instant, bool):
		raise ValueError("Instant must be a timezone-aware datetime or ISO 8601 string.")
	offset = instant.utcoffset()
	if instant.tzinfo is None or offset is None:
		raise ValueError("Instant datetime must carry an explicit time zone.")
	return instant.astimezone(UTC)


def normalize_open_locale(raw_locale: object) -> str | None:
	"""Normalize a locale tag such as tr, tr-TR or en-GB when its language is open."""
	if not isinstance(raw_locale, str) or not raw_locale.strip():
		return None
	parts = raw_locale.strip().replace("_", "-").split("-")
	language = parts[0].lower()
	if language not in OPEN_LANGUAGES:
		return None
	formatted_parts = [language]
	for subtag in parts[1:]:
		if not subtag:
			return None
		formatted_parts.append(subtag.title() if len(subtag) == 4 else subtag.upper())
	return "-".join(formatted_parts)


def choose_announcement_locale(recipient_language: object, tenant_language: object) -> str:
	"""Select recipient language first, then tenant language, then en-GB (contracts/locales.json)."""
	candidates = {
		"recipient": normalize_open_locale(recipient_language),
		"tenant": normalize_open_locale(tenant_language),
		"default": DEFAULT_LOCALE,
	}
	for step in LOCALE_ORDER:
		chosen = candidates.get(step)
		if chosen:
			return chosen
	return DEFAULT_LOCALE


def direction_for_locale(locale: str) -> str:
	"""Return 'rtl' for right-to-left scripts or languages, else 'ltr'."""
	parts = locale.replace("_", "-").split("-")
	language = parts[0].lower() if parts else "en"
	script = next((part.title() for part in parts[1:] if len(part) == 4), None)
	if script is not None:
		return "rtl" if script in RTL_SCRIPTS else "ltr"
	return "rtl" if language in RTL_LANGUAGES else "ltr"


def is_valid_time_zone(zone_name: object) -> bool:
	if not isinstance(zone_name, str) or not TIME_ZONE_PATTERN.match(zone_name.strip()):
		return False
	try:
		ZoneInfo(zone_name.strip())
	except (KeyError, OSError, ValueError):
		return False
	return True


@dataclass(frozen=True, slots=True)
class OutageAnnouncement:
	"""Operational notice that an unexpected outage started on a named service."""

	service: str
	started_at: datetime | str
	event_key: str | None = None

	def __post_init__(self) -> None:
		object.__setattr__(self, "service", _clean_service_name(self.service))
		object.__setattr__(self, "started_at", parse_announcement_instant(self.started_at))

	@property
	def key(self) -> str:
		return OUTAGE_KEY

	@property
	def kind(self) -> str:
		return "outage"

	@property
	def template_file(self) -> str:
		return "outage.html"


@dataclass(frozen=True, slots=True)
class MaintenanceAnnouncement:
	"""Operational notice for a scheduled maintenance window on a named service."""

	service: str
	starts_at: datetime | str
	ends_at: datetime | str
	event_key: str | None = None

	def __post_init__(self) -> None:
		clean_service = _clean_service_name(self.service)
		parsed_start = parse_announcement_instant(self.starts_at)
		parsed_end = parse_announcement_instant(self.ends_at)
		if parsed_end <= parsed_start:
			raise ValueError("Maintenance end time must be later than the start time.")
		object.__setattr__(self, "service", clean_service)
		object.__setattr__(self, "starts_at", parsed_start)
		object.__setattr__(self, "ends_at", parsed_end)

	@property
	def key(self) -> str:
		return MAINTENANCE_KEY

	@property
	def kind(self) -> str:
		return "maintenance"

	@property
	def template_file(self) -> str:
		return "maintenance.html"


@dataclass(frozen=True, slots=True)
class RecoveryAnnouncement:
	"""Operational notice that a service issue has been resolved."""

	service: str
	resolved_at: datetime | str
	event_key: str | None = None

	def __post_init__(self) -> None:
		object.__setattr__(self, "service", _clean_service_name(self.service))
		object.__setattr__(self, "resolved_at", parse_announcement_instant(self.resolved_at))

	@property
	def key(self) -> str:
		return RECOVERY_KEY

	@property
	def kind(self) -> str:
		return "recovery"

	@property
	def template_file(self) -> str:
		return "recovery.html"


StatusAnnouncement = OutageAnnouncement | MaintenanceAnnouncement | RecoveryAnnouncement


@dataclass(frozen=True, slots=True)
class LocalizedRecipient:
	"""Resolved open locale and IANA time zone for one notification recipient."""

	address: str
	locale: str
	time_zone: str


@dataclass(frozen=True, slots=True)
class FormattedMoment:
	"""One instant converted to a recipient's time zone and formatted in the recipient's language."""

	date_text: str
	time_text: str
	utc_offset: str
	time_zone_label: str


@dataclass(frozen=True, slots=True)
class RenderedAnnouncement:
	"""Localized subject, plain summary and HTML document of one status announcement."""

	key: str
	kind: str
	template_path: str
	locale: str
	text_direction: str
	time_zone: str
	subject: str
	text: str
	html: str


@dataclass(frozen=True, slots=True)
class AnnouncementDelivery:
	"""Delivery outcome for one recipient of an operational status announcement."""

	recipient: str
	key: str
	event_key: str
	locale: str
	time_zone: str
	subject: str
	delivered: bool


class RecipientProfileReader:
	"""Resolve each recipient's open notification language and IANA time zone from settings."""

	def __init__(self, db, system_timezone: Callable[[], str | None] | None = None):
		self._db = db
		self._system_timezone = system_timezone

	def resolve(self, recipient: str) -> LocalizedRecipient:
		if not isinstance(recipient, str) or not recipient.strip():
			raise ValueError("A non-empty recipient address is required.")
		address = recipient.strip()
		user_language = self._db.get_value("User", address, "language")
		tenant_language = self._db.get_single_value("System Settings", "language")
		locale = choose_announcement_locale(user_language, tenant_language)
		return LocalizedRecipient(
			address=address,
			locale=locale,
			time_zone=self._resolve_time_zone(address),
		)

	def _resolve_time_zone(self, address: str) -> str:
		user_zone = self._db.get_value("User", address, "time_zone")
		site_zone = self._system_timezone() if self._system_timezone is not None else None
		if not site_zone:
			site_zone = self._db.get_single_value("System Settings", "time_zone")
		for candidate_zone in (user_zone, site_zone):
			if is_valid_time_zone(candidate_zone):
				return candidate_zone.strip()
		return DEFAULT_TIME_ZONE


class AnnouncementClockFormatter:
	"""Format UTC instants into a recipient's time zone and language."""

	def format_date(self, calendar_day: date, locale: str) -> str:
		parts = locale.replace("_", "-").split("-")
		language = parts[0].lower() if parts else "en"
		if language not in MONTHS:
			raise ValueError(f"Month names are missing for open language: {language!r}")
		region = next((part.upper() for part in parts[1:] if len(part) == 2), "")
		month_name = MONTHS[language][calendar_day.month - 1]
		if region in MONTH_FIRST_REGIONS:
			return f"{month_name} {calendar_day.day}, {calendar_day.year}"
		return f"{calendar_day.day} {month_name} {calendar_day.year}"

	def format_time(self, wall_time: datetime) -> str:
		return f"{wall_time.hour:02d}:{wall_time.minute:02d}"

	def format_utc_offset(self, wall_time: datetime) -> str:
		offset = wall_time.utcoffset()
		total_minutes = int(offset.total_seconds() // 60) if offset is not None else 0
		sign = "+" if total_minutes >= 0 else "-"
		hours, minutes = divmod(abs(total_minutes), 60)
		return f"UTC{sign}{hours:02d}:{minutes:02d}"

	def format_offset_label(self, wall_time: datetime, time_zone: str) -> str:
		return f"{time_zone} ({self.format_utc_offset(wall_time)})"

	def format_instant(self, instant: datetime, *, locale: str, time_zone: str) -> FormattedMoment:
		if not is_valid_time_zone(time_zone):
			raise ValueError(f"Unsupported IANA time zone: {time_zone!r}")
		utc_instant = parse_announcement_instant(instant)
		local_wall = utc_instant.astimezone(ZoneInfo(time_zone))
		utc_offset = self.format_utc_offset(local_wall)
		return FormattedMoment(
			date_text=self.format_date(local_wall.date(), locale),
			time_text=self.format_time(local_wall),
			utc_offset=utc_offset,
			time_zone_label=f"{time_zone} ({utc_offset})",
		)


class StatusAnnouncementRenderer:
	"""Render the outage, maintenance and recovery HTML templates in the recipient's locale."""

	def __init__(
		self,
		*,
		clock_formatter: AnnouncementClockFormatter,
		translate: Callable[..., str],
		templates_dir: Path = ANNOUNCEMENT_TEMPLATES_DIR,
	):
		self._clock = clock_formatter
		self._translate = translate
		self._templates_dir = templates_dir

	def render(
		self,
		announcement: StatusAnnouncement,
		*,
		locale: str,
		time_zone: str,
	) -> RenderedAnnouncement:
		clean_locale = normalize_open_locale(locale) or DEFAULT_LOCALE
		direction = direction_for_locale(clean_locale)
		template_path = self._templates_dir / announcement.template_file
		template_source = template_path.read_text(encoding="utf-8")
		subject, summary_text, fields = self._build_context(
			announcement,
			locale=clean_locale,
			direction=direction,
			time_zone=time_zone,
		)
		rendered_html = self._evaluate_template(
			template_source,
			locale=clean_locale,
			fields=fields,
		)
		return RenderedAnnouncement(
			key=announcement.key,
			kind=announcement.kind,
			template_path=f"templates/announcements/{announcement.template_file}",
			locale=clean_locale,
			text_direction=direction,
			time_zone=time_zone,
			subject=subject,
			text=summary_text,
			html=rendered_html,
		)

	def _localize(self, english_source: str, locale: str) -> str:
		try:
			return self._translate(english_source, lang=locale, context=ANNOUNCEMENT_CONTEXT)
		except TypeError:
			return self._translate(english_source, context=ANNOUNCEMENT_CONTEXT)

	def _build_context(
		self,
		announcement: StatusAnnouncement,
		*,
		locale: str,
		direction: str,
		time_zone: str,
	) -> tuple[str, str, dict[str, str]]:
		base_fields: dict[str, str] = {
			"lang": locale,
			"text_direction": direction,
			"service": announcement.service,
		}
		if isinstance(announcement, OutageAnnouncement):
			started = self._clock.format_instant(
				announcement.started_at,
				locale=locale,
				time_zone=time_zone,
			)
			subject = self._localize("Service outage: {service}", locale).format(
				service=announcement.service
			)
			lead = self._localize(
				"We detected a service outage affecting {service}.",
				locale,
			).format(service=announcement.service)
			start_label = self._localize("Start time", locale)
			summary = f"{lead} {start_label}: {started.date_text}, {started.time_text} ({started.time_zone_label})."
			base_fields.update(
				{
					"subject": subject,
					"start_date": started.date_text,
					"start_time": started.time_text,
					"time_zone_label": started.time_zone_label,
				}
			)
			return subject, summary, base_fields

		if isinstance(announcement, MaintenanceAnnouncement):
			starts = self._clock.format_instant(
				announcement.starts_at,
				locale=locale,
				time_zone=time_zone,
			)
			ends = self._clock.format_instant(
				announcement.ends_at,
				locale=locale,
				time_zone=time_zone,
			)
			if starts.utc_offset == ends.utc_offset:
				shown_start_time = starts.time_text
				shown_end_time = ends.time_text
				shown_zone_label = starts.time_zone_label
			else:
				shown_start_time = f"{starts.time_text} ({starts.utc_offset})"
				shown_end_time = f"{ends.time_text} ({ends.utc_offset})"
				shown_zone_label = f"{time_zone} ({starts.utc_offset}, {ends.utc_offset})"
			subject = self._localize("Scheduled maintenance: {service}", locale).format(
				service=announcement.service
			)
			lead = self._localize(
				"We will carry out scheduled maintenance on {service}.",
				locale,
			).format(service=announcement.service)
			start_label = self._localize("Start time", locale)
			end_label = self._localize("End time", locale)
			summary = (
				f"{lead} {start_label}: {starts.date_text}, {shown_start_time}. "
				f"{end_label}: {ends.date_text}, {shown_end_time} ({shown_zone_label})."
			)
			base_fields.update(
				{
					"subject": subject,
					"start_date": starts.date_text,
					"start_time": shown_start_time,
					"end_date": ends.date_text,
					"end_time": shown_end_time,
					"time_zone_label": shown_zone_label,
				}
			)
			return subject, summary, base_fields

		if isinstance(announcement, RecoveryAnnouncement):
			resolved = self._clock.format_instant(
				announcement.resolved_at,
				locale=locale,
				time_zone=time_zone,
			)
			subject = self._localize("Service restored: {service}", locale).format(
				service=announcement.service
			)
			lead = self._localize(
				"The issue affecting {service} is resolved and the service is working again.",
				locale,
			).format(service=announcement.service)
			resolved_label = self._localize("Resolved time", locale)
			summary = (
				f"{lead} {resolved_label}: {resolved.date_text}, {resolved.time_text} "
				f"({resolved.time_zone_label})."
			)
			base_fields.update(
				{
					"subject": subject,
					"resolved_date": resolved.date_text,
					"resolved_time": resolved.time_text,
					"time_zone_label": resolved.time_zone_label,
				}
			)
			return subject, summary, base_fields

		raise TypeError(f"Unsupported announcement type: {type(announcement).__name__}")

	def _evaluate_template(
		self,
		template_source: str,
		*,
		locale: str,
		fields: dict[str, str],
	) -> str:
		without_comments = JINJA_COMMENT_PATTERN.sub("", template_source)

		def replace_expression(match: re.Match[str]) -> str:
			expression = match.group(1).strip()
			translated_match = TRANSLATED_CALL_PATTERN.match(expression)
			if translated_match is not None:
				source_text = translated_match.group("source")
				context_name = translated_match.group("context")
				if context_name != ANNOUNCEMENT_CONTEXT:
					raise ValueError(f"Unexpected translation context in template: {context_name}")
				localized = self._localize(source_text, locale)
				if translated_match.group("format_tail"):
					localized = localized.format(service=fields["service"])
				return escape(localized, quote=True)

			variable_match = VARIABLE_FILTER_PATTERN.match(expression)
			if variable_match is not None:
				field_name = variable_match.group("field")
				if field_name not in fields:
					raise KeyError(f"Missing template variable: {field_name}")
				return escape(str(fields[field_name]), quote=True)

			raise ValueError(f"Unsupported template expression: {expression}")

		return JINJA_EXPRESSION_PATTERN.sub(replace_expression, without_comments)


class FrappeAnnouncementMailChannel:
	"""Queue localized status announcements once per recipient and event key."""

	def __init__(
		self,
		*,
		db,
		sendmail: Callable[..., object],
		site_name: Callable[[], str],
		email_blocked: Callable[[str], bool] | None = None,
	):
		self._db = db
		self._sendmail = sendmail
		self._site_name = site_name
		self._email_blocked = email_blocked

	def build_message_id(self, event_key: str, recipient: str) -> str:
		digest = hashlib.sha256(f"{event_key}\n{recipient}".encode("utf-8")).hexdigest()[:32]
		host = self._site_name() or "press.local"
		return f"status-announcement-{digest}@{host}"

	def send(
		self,
		*,
		recipient: str,
		event_key: str,
		rendered: RenderedAnnouncement,
	) -> bool:
		if self._email_blocked is not None and self._email_blocked(recipient):
			return False
		delivery_id = self.build_message_id(event_key, recipient)
		if self._db.exists("Email Queue", {"message_id": delivery_id}):
			return False
		self._sendmail(
			recipients=[recipient],
			subject=rendered.subject,
			message=rendered.html,
			message_id=delivery_id,
			email_headers={"Content-Language": rendered.locale},
		)
		return True


class StatusAnnouncementService:
	"""Coordinate recipient profile lookup, localized template rendering and e-mail queueing."""

	def __init__(
		self,
		*,
		profile_reader: RecipientProfileReader,
		renderer: StatusAnnouncementRenderer,
		mail_channel: FrappeAnnouncementMailChannel,
	):
		self._profile_reader = profile_reader
		self._renderer = renderer
		self._mail_channel = mail_channel

	def render_for_recipient(
		self,
		recipient: str,
		announcement: StatusAnnouncement,
	) -> RenderedAnnouncement:
		profile = self._profile_reader.resolve(recipient)
		return self._renderer.render(
			announcement,
			locale=profile.locale,
			time_zone=profile.time_zone,
		)

	def send_to_recipient(
		self,
		recipient: str,
		announcement: StatusAnnouncement,
		*,
		event_key: str | None = None,
	) -> AnnouncementDelivery:
		profile = self._profile_reader.resolve(recipient)
		rendered = self._renderer.render(
			announcement,
			locale=profile.locale,
			time_zone=profile.time_zone,
		)
		resolved_key = (event_key or announcement.event_key or self._default_event_key(announcement)).strip()
		if not resolved_key:
			raise ValueError("An event key is required to send a status announcement.")
		sent = self._mail_channel.send(
			recipient=profile.address,
			event_key=resolved_key,
			rendered=rendered,
		)
		return AnnouncementDelivery(
			recipient=profile.address,
			key=announcement.key,
			event_key=resolved_key,
			locale=rendered.locale,
			time_zone=rendered.time_zone,
			subject=rendered.subject,
			delivered=sent,
		)

	def send_announcement(
		self,
		recipients: Iterable[str],
		announcement: StatusAnnouncement,
		*,
		event_key: str | None = None,
	) -> tuple[AnnouncementDelivery, ...]:
		unique_recipients = dict.fromkeys(
			address.strip() for address in recipients if isinstance(address, str) and address.strip()
		)
		return tuple(
			self.send_to_recipient(address, announcement, event_key=event_key)
			for address in unique_recipients
		)

	@staticmethod
	def _default_event_key(announcement: StatusAnnouncement) -> str:
		if isinstance(announcement, OutageAnnouncement):
			return f"{announcement.key}:{announcement.service}:{announcement.started_at.isoformat()}"
		if isinstance(announcement, MaintenanceAnnouncement):
			return (
				f"{announcement.key}:{announcement.service}:"
				f"{announcement.starts_at.isoformat()}:{announcement.ends_at.isoformat()}"
			)
		return f"{announcement.key}:{announcement.service}:{announcement.resolved_at.isoformat()}"


def _is_recipient_blocked(db, address: str) -> bool:
	normalized = parseaddr(str(address or ""))[1].strip().lower()
	if not normalized:
		return False
	digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
	return bool(db.exists(EMAIL_SUPPRESSION_DOCTYPE, digest))


def default_announcement_service(frappe_module=None) -> StatusAnnouncementService:
	"""Construct the default StatusAnnouncementService wired to Frappe adapters."""
	runtime = frappe_module or frappe
	runtime_utils = getattr(runtime, "utils", None)
	system_tz_fn = getattr(runtime_utils, "get_system_timezone", None)
	profile_reader = RecipientProfileReader(runtime.db, system_timezone=system_tz_fn)
	renderer = StatusAnnouncementRenderer(
		clock_formatter=AnnouncementClockFormatter(),
		translate=runtime._,
	)
	mail_channel = FrappeAnnouncementMailChannel(
		db=runtime.db,
		sendmail=runtime.sendmail,
		site_name=lambda: getattr(getattr(runtime, "local", None), "site", "") or "press.local",
		email_blocked=lambda address: _is_recipient_blocked(runtime.db, address),
	)
	return StatusAnnouncementService(
		profile_reader=profile_reader,
		renderer=renderer,
		mail_channel=mail_channel,
	)


def _publish_in_panel(announcement: StatusAnnouncement, event_key: str) -> None:
	"""Store the announcement for the panel. A failure is logged and never stops the emails."""
	from press_tr import service_announcements

	frappe.db.savepoint(PANEL_SAVEPOINT)
	try:
		service_announcements.record(announcement, event_key)
	except Exception as error:
		frappe.db.rollback(save_point=PANEL_SAVEPOINT)
		# The error text can hold the stored values, so only its type is logged.
		frappe.log_error(title="Panel announcement was not stored", message=type(error).__name__)


def send_status_announcement(
	recipients: Iterable[str],
	announcement: StatusAnnouncement,
	*,
	event_key: str | None = None,
	show_in_panel: bool = False,
) -> tuple[AnnouncementDelivery, ...]:
	"""Operational entry point: require System Manager before queueing announcements.

	With ``show_in_panel`` every signed-in customer also sees the announcement in the panel (CW-P47).
	Leave it off when the announcement or its service name is only for the listed recipients.
	"""
	frappe.only_for(OPERATOR_ROLE)
	if show_in_panel:
		_publish_in_panel(
			announcement,
			event_key
			or announcement.event_key
			or StatusAnnouncementService._default_event_key(announcement),
		)
	return default_announcement_service(frappe).send_announcement(
		recipients,
		announcement,
		event_key=event_key,
	)
