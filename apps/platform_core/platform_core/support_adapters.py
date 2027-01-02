# SPDX-License-Identifier: MIT
"""Production Frappe adapters for the customer support service (CC-P234, CC-P315, CC-P495).

Split out of `platform_core.customer_support`, which re-exports every public name.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn
from uuid import uuid4

import frappe

import platform_core
from platform_core.access import files as access_files
from platform_core.identity import site_membership
from platform_core.site_guard import normalize_site_name, verify_current_request
from platform_core.support_queue_config import (
	COMMUNICATION_DOCTYPE,
	DEFAULT_CUSTOMER_LANGUAGE,
	DEFAULT_CUSTOMER_TIME_ZONE,
	DEFAULT_SUPPORT_QUEUES_FILE,
	FALLBACK_OPEN_LANGUAGES,
	FILE_DOCTYPE,
	FILE_KEY_SUBFOLDER,
	LOCALES_CONTRACT_FILENAME,
	MAX_TICKET_MESSAGES,
	SUPPORT_QUEUES_FILENAME,
	TICKET_DOCTYPE,
	CustomerLocaleProfile,
	QueueRoutingDecision,
	HELPDESK_TEAM_DOCTYPE,
	SupportQueueConfig,
	is_valid_time_zone,
	normalize_language_tag,
	read_support_queue_config_file,
)
from platform_core.support_records import (
	HelpdeskTicketGateway,
	OpenLanguageDirectory,
	SupportMessageRecord,
	SupportQueueConfigSource,
	SupportScopeGateway,
	SupportTicketRecord,
	TenantSupportScope,
	TicketReplyRecord,
	_deny_access,
	_translate,
	require_helpdesk_installed,
)
from platform_core.upload_guard import (
	ContentMismatchError,
	DisallowedContentTypeError,
	FileContentInspector,
	FileContentVerifier,
	SiteAllowedFileTypes,
)
from platform_core.version_check import update_with_version


class FrappeSupportScopeGateway:
	"""Production `SupportScopeGateway` enforcing site guard, company membership and permissions."""

	def require_scope(self) -> TenantSupportScope:
		verify_current_request(after_auth=True)
		session = getattr(frappe.local, "session", None)
		raw_user = (
			getattr(session, "user", None) if session is not None else getattr(frappe.session, "user", None)
		)
		user = str(raw_user or "").strip()
		site = normalize_site_name(getattr(frappe.local, "site", None))
		company = site_membership.site_organization()
		if not user or user == "Guest" or not site or not company:
			_deny_access()
		if user != "Administrator" and not site_membership.active_membership(user, company):
			_deny_access()
		require_helpdesk_installed()
		return TenantSupportScope(company=company, site=site, user=user)

	def require_create_scope(self) -> TenantSupportScope:
		scope = self.require_scope()
		if not bool(frappe.has_permission(TICKET_DOCTYPE, "create", user=scope.user)):
			_deny_access()
		return scope

	def require_ticket_access(self, ticket_name: str) -> TenantSupportScope:
		scope = self.require_scope()
		readable = bool(frappe.has_permission(TICKET_DOCTYPE, "read", doc=ticket_name, user=scope.user))
		writable = bool(frappe.has_permission(TICKET_DOCTYPE, "write", doc=ticket_name, user=scope.user))
		if not (readable and writable):
			_deny_access()
		return scope


class FrappeCustomerLocaleReader:
	"""Production `CustomerLocaleReader` reading `User.language` and `User.time_zone`."""

	def __init__(
		self,
		*,
		default_language: str = DEFAULT_CUSTOMER_LANGUAGE,
		default_time_zone: str = DEFAULT_CUSTOMER_TIME_ZONE,
	) -> None:
		parsed_default = normalize_language_tag(default_language)
		if parsed_default is None:
			raise ValueError("default_language must be a valid BCP 47 language tag.")
		if not is_valid_time_zone(default_time_zone):
			raise ValueError("default_time_zone must be a valid IANA time zone.")
		self._default_language_tag, self._default_base_language = parsed_default
		self._default_time_zone = default_time_zone.strip()

	def _resolve_language(self, user: str) -> tuple[str, str]:
		database = getattr(frappe, "db", None)
		user_language = (
			database.get_value("User", user, "language")
			if database is not None and callable(getattr(database, "get_value", None))
			else None
		)
		if isinstance(user_language, str) and user_language.strip():
			parsed_user_lang = normalize_language_tag(user_language)
			if parsed_user_lang is not None:
				return parsed_user_lang
			return "und", "und"

		tenant_language = (
			database.get_single_value("System Settings", "language")
			if database is not None and callable(getattr(database, "get_single_value", None))
			else None
		)
		parsed_tenant_lang = normalize_language_tag(tenant_language)
		if parsed_tenant_lang is not None:
			return parsed_tenant_lang
		return self._default_language_tag, self._default_base_language

	def _resolve_time_zone(self, user: str) -> str:
		database = getattr(frappe, "db", None)
		user_zone = (
			database.get_value("User", user, "time_zone")
			if database is not None and callable(getattr(database, "get_value", None))
			else None
		)
		if isinstance(user_zone, str) and is_valid_time_zone(user_zone):
			return user_zone.strip()

		tenant_zone = (
			database.get_single_value("System Settings", "time_zone")
			if database is not None and callable(getattr(database, "get_single_value", None))
			else None
		)
		if isinstance(tenant_zone, str) and is_valid_time_zone(tenant_zone):
			return tenant_zone.strip()

		frappe_utils_mod = getattr(frappe, "utils", None)
		system_tz_fn = getattr(frappe_utils_mod, "get_system_timezone", None)
		if callable(system_tz_fn):
			system_zone = system_tz_fn()
			if isinstance(system_zone, str) and is_valid_time_zone(system_zone):
				return system_zone.strip()
		return self._default_time_zone

	def read_customer_locale(self, user: str) -> CustomerLocaleProfile:
		language_tag, base_language = self._resolve_language(user)
		return CustomerLocaleProfile(
			language=language_tag,
			base_language=base_language,
			time_zone=self._resolve_time_zone(user),
		)


class ContractOpenLanguageDirectory:
	"""Reads `open_languages` from `contracts/locales.json`, falling back only in isolated wheels."""

	def __init__(self, contract_path: Path | None = None) -> None:
		self._contract_path = contract_path

	def _locate_contract(self) -> Path | None:
		if self._contract_path is not None:
			return self._contract_path if self._contract_path.is_file() else None
		here = Path(__file__).resolve()
		for ancestor in (here.parents[1], here.parents[3]):
			candidate = ancestor / "contracts" / LOCALES_CONTRACT_FILENAME
			if candidate.is_file():
				return candidate
		return None

	def open_languages(self) -> frozenset[str]:
		located = self._locate_contract()
		if located is None:
			return FALLBACK_OPEN_LANGUAGES
		contract_doc = json.loads(located.read_text(encoding="utf-8"))
		raw_list = contract_doc.get("open_languages", [])
		return frozenset(
			str(code).strip().lower() for code in raw_list if isinstance(code, str) and str(code).strip()
		)


class FileSupportQueueConfigLoader:
	"""Loads `SupportQueueConfig` from the site's `support_queues.json` or the bundled config file."""

	def __init__(
		self,
		config_path: Path | Callable[[], Path] | None = None,
	) -> None:
		self._config_path = config_path

	def _resolve_path(self) -> Path:
		if callable(self._config_path):
			candidate_path = Path(self._config_path())
			if candidate_path.is_file():
				return candidate_path
			return DEFAULT_SUPPORT_QUEUES_FILE
		if isinstance(self._config_path, Path):
			return self._config_path
		active_site = getattr(getattr(frappe, "local", None), "site", None)
		site_path_fn = getattr(frappe, "get_site_path", None)
		if active_site and callable(site_path_fn):
			try:
				site_candidate = Path(site_path_fn(SUPPORT_QUEUES_FILENAME))
			except Exception:
				site_candidate = None
			if site_candidate is not None and site_candidate.is_file():
				return site_candidate
		return DEFAULT_SUPPORT_QUEUES_FILE

	def load_config(self) -> SupportQueueConfig:
		return read_support_queue_config_file(self._resolve_path())


class SystemSupportClock:
	"""Production UTC clock collaborator for queue working-hours evaluation."""

	def now(self) -> datetime:
		return datetime.now(UTC)


class SupportQueueRouter:
	"""Follow-the-sun queue selector driven by open languages and queue working-hours rules."""

	def __init__(
		self,
		*,
		config_source: SupportQueueConfigSource,
		language_directory: OpenLanguageDirectory,
	) -> None:
		if config_source is None or language_directory is None:
			raise TypeError("SupportQueueRouter requires config_source and language_directory.")
		self._config_source = config_source
		self._language_directory = language_directory

	def route(
		self,
		locale_profile: CustomerLocaleProfile,
		*,
		opened_at: datetime,
	) -> QueueRoutingDecision:
		if not isinstance(opened_at, datetime) or opened_at.tzinfo is None or opened_at.utcoffset() is None:
			raise ValueError("SupportQueueRouter.route requires a timezone-aware opened_at datetime.")
		config = self._config_source.load_config()
		decision = self._select_queue(config, locale_profile, opened_at)
		teams = {queue_rule.queue: queue_rule.helpdesk_team for queue_rule in config.queues}
		return QueueRoutingDecision(decision.queue, decision.reason, teams.get(decision.queue, ""))

	def _select_queue(
		self, config: SupportQueueConfig, locale_profile: CustomerLocaleProfile, opened_at: datetime
	) -> QueueRoutingDecision:
		open_codes = self._language_directory.open_languages()
		if locale_profile.base_language not in open_codes:
			return QueueRoutingDecision(
				queue=config.default_queue,
				reason="language_not_open",
			)

		for queue_rule in config.queues:
			if queue_rule.matches_language(locale_profile.language) and queue_rule.is_open_at(opened_at):
				return QueueRoutingDecision(
					queue=queue_rule.queue,
					reason="language_match",
				)

		for fallback_code in config.fallback_languages:
			fallback_base = fallback_code.split("-", 1)[0]
			if fallback_base not in open_codes or fallback_base == locale_profile.base_language:
				continue
			for queue_rule in config.queues:
				if queue_rule.matches_language(fallback_code) and queue_rule.is_open_at(opened_at):
					return QueueRoutingDecision(
						queue=queue_rule.queue,
						reason="follow_the_sun_fallback",
					)

		return QueueRoutingDecision(
			queue=config.default_queue,
			reason="default_fallback",
		)


class SupportUploadAccessGateway:
	"""`UploadAccessGateway` enforcing private ticket attachments and `upload_guard` verification."""

	def __init__(
		self,
		*,
		scope_gateway: SupportScopeGateway,
		helpdesk_gateway: HelpdeskTicketGateway,
		content_verifier: FileContentVerifier | None = None,
	) -> None:
		if scope_gateway is None or helpdesk_gateway is None:
			raise TypeError("SupportUploadAccessGateway requires scope_gateway and helpdesk_gateway.")
		self._scope_gateway = scope_gateway
		self._helpdesk_gateway = helpdesk_gateway
		self._content_verifier = content_verifier or FileContentVerifier(
			SiteAllowedFileTypes(),
			FileContentInspector(),
		)

	def active_site(self) -> str:
		return normalize_site_name(getattr(frappe.local, "site", None))

	def current_user(self) -> str:
		session = getattr(frappe.local, "session", None)
		raw_user = (
			getattr(session, "user", None) if session is not None else getattr(frappe.session, "user", None)
		)
		return str(raw_user or "Guest")

	def max_file_size(self) -> int:
		return access_files.get_max_file_size()

	def deny(self, message: str) -> NoReturn:
		frappe.throw(frappe._(message, context=access_files.TRANSLATION_CONTEXT), frappe.PermissionError)

	def reject_input(self, message: str, *format_args: object) -> NoReturn:
		translated = frappe._(message, context=access_files.TRANSLATION_CONTEXT)
		if format_args:
			translated = translated.format(*format_args)
		frappe.throw(translated, frappe.ValidationError)

	def authorize_upload(
		self,
		*,
		company_site: str,
		user: str,
		is_private: bool,
		attached_to_doctype: str | None,
		attached_to_name: str | None,
	) -> None:
		if not is_private:
			_deny_access()
		if attached_to_doctype != TICKET_DOCTYPE or not attached_to_name:
			_deny_access()
		scope = self._scope_gateway.require_ticket_access(attached_to_name)
		if normalize_site_name(company_site) != scope.site or user != scope.user:
			_deny_access()
		ticket_record = self._helpdesk_gateway.read_ticket(attached_to_name)
		if (
			ticket_record is None
			or ticket_record.company != scope.company
			or normalize_site_name(ticket_record.site) != scope.site
		):
			_deny_access()

	def verify_file_content(self, *, file_name: str, content: bytes) -> None:
		from frappe.core.doctype.file.exceptions import FileTypeNotAllowed

		try:
			self._content_verifier.verify(file_name, content)
		except ContentMismatchError:
			extension = os.path.splitext(file_name or "")[1].lstrip(".").upper()
			frappe.throw(
				_translate("The content of the file does not match the {0} file type.").format(extension),
				FileTypeNotAllowed,
			)
		except DisallowedContentTypeError as disallowed:
			frappe.throw(
				_translate("The {0} file type is not allowed.").format(disallowed.detected_type),
				FileTypeNotAllowed,
			)


class DirectoryChunkUploadKeyStore:
	"""Stores temporary `(site, company, user, ticket, file_key) -> upload_id` bindings on disk."""

	def __init__(self, directory_resolver: Callable[[], Path] | None = None) -> None:
		self._directory_resolver = directory_resolver or self._default_directory

	@staticmethod
	def _default_directory() -> Path:
		return Path(frappe.get_site_path("private", access_files.UPLOAD_FOLDER))

	def _binding_path(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> Path:
		raw_material = "\n".join((scope.site, scope.company, scope.user, ticket_name, file_key))
		binding_digest = hashlib.sha256(raw_material.encode("utf-8")).hexdigest()
		base_dir = (self._directory_resolver().resolve() / FILE_KEY_SUBFOLDER).resolve()
		return base_dir / f"{binding_digest}.json"

	def resolve_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> str | None:
		binding_file = self._binding_path(scope=scope, ticket_name=ticket_name, file_key=file_key)
		if not binding_file.is_file():
			return None
		try:
			payload = json.loads(binding_file.read_text(encoding="utf-8"))
		except (OSError, ValueError):
			return None
		candidate_id = payload.get("upload_id") if isinstance(payload, dict) else None
		if isinstance(candidate_id, str) and access_files.UPLOAD_ID_PATTERN.fullmatch(candidate_id):
			return candidate_id
		return None

	def bind_upload_id(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
		upload_id: str,
	) -> None:
		binding_file = self._binding_path(scope=scope, ticket_name=ticket_name, file_key=file_key)
		parent_dir = binding_file.parent
		parent_dir.mkdir(parents=True, exist_ok=True)
		staging_file = parent_dir / f".part-{uuid4().hex}"
		encoded = json.dumps({"upload_id": upload_id}, separators=(",", ":")).encode("utf-8")
		try:
			staging_file.write_bytes(encoded)
			os.replace(staging_file, binding_file)
		except BaseException:
			if staging_file.exists():
				staging_file.unlink(missing_ok=True)
			raise

	def remove_binding(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		file_key: str,
	) -> None:
		binding_file = self._binding_path(scope=scope, ticket_name=ticket_name, file_key=file_key)
		if binding_file.exists():
			binding_file.unlink(missing_ok=True)


class FrappeHelpdeskTicketGateway:
	"""Production `HelpdeskTicketGateway` backed by Helpdesk `HD Ticket` and `File` records."""

	@staticmethod
	def _snapshot_from_doc(doc) -> SupportTicketRecord:
		return SupportTicketRecord(
			name=str(doc.name),
			company=str(getattr(doc, "custom_platform_company", "") or ""),
			site=normalize_site_name(getattr(doc, "custom_platform_site", "") or ""),
			subject=str(getattr(doc, "subject", "") or ""),
			description=str(getattr(doc, "description", "") or ""),
			status=str(getattr(doc, "status", "") or "Open"),
			modified=str(getattr(doc, "modified", "") or ""),
			raised_by=str(getattr(doc, "raised_by", "") or ""),
			customer_language=str(getattr(doc, "custom_plt_customer_language", "") or ""),
			customer_time_zone=str(getattr(doc, "custom_plt_customer_time_zone", "") or ""),
			support_queue=str(getattr(doc, "custom_plt_support_queue", "") or ""),
			app_version=str(getattr(doc, "custom_platform_version", "") or ""),
		)

	def create_ticket(
		self,
		*,
		scope: TenantSupportScope,
		subject: str,
		description: str,
		customer_language: str,
		customer_time_zone: str,
		support_queue: str,
		helpdesk_team: str = "",
	) -> SupportTicketRecord:
		ticket_doc = frappe.get_doc(
			{
				"doctype": TICKET_DOCTYPE,
				"subject": subject,
				"description": description,
				"status": "Open",
				"raised_by": scope.user,
				"custom_platform_company": scope.company,
				"custom_platform_site": scope.site,
				"custom_plt_customer_language": customer_language,
				"custom_plt_customer_time_zone": customer_time_zone,
				"custom_plt_support_queue": support_queue,
				"custom_platform_version": platform_core.__version__,
				# Set before the insert, so the team's `Assignment Rule` assigns the new ticket once.
				"agent_group": self._enabled_team(helpdesk_team),
			}
		)
		check_perm_fn = getattr(ticket_doc, "check_permission", None)
		if callable(check_perm_fn):
			check_perm_fn("create")
		inserted_doc = ticket_doc.insert()
		persisted_doc = inserted_doc if inserted_doc is not None else ticket_doc
		return self._snapshot_from_doc(persisted_doc)

	@staticmethod
	def _enabled_team(team_name: str) -> str | None:
		"""Return `team_name` when that Helpdesk `HD Team` exists and is enabled."""
		if not team_name:
			return None
		disabled = frappe.db.get_value(HELPDESK_TEAM_DOCTYPE, team_name, "disabled")
		return team_name if disabled is not None and not int(disabled) else None

	def read_ticket(self, ticket_name: str) -> SupportTicketRecord | None:
		if not frappe.db.exists(TICKET_DOCTYPE, ticket_name):
			return None
		doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
		return self._snapshot_from_doc(doc)

	def list_tickets(
		self,
		*,
		scope: TenantSupportScope,
		start: int,
		limit: int,
	) -> tuple[SupportTicketRecord, ...]:
		# `get_list` keeps Helpdesk's own record permissions on top of the tenant filters.
		rows = frappe.get_list(
			TICKET_DOCTYPE,
			filters={"custom_platform_company": scope.company, "custom_platform_site": scope.site},
			fields=[
				"name",
				"subject",
				"status",
				"modified",
				"raised_by",
				"custom_platform_company",
				"custom_platform_site",
				"custom_platform_version",
			],
			order_by="creation desc, name desc",
			start=start,
			page_length=limit,
		)
		return tuple(self._snapshot_from_doc(frappe._dict(row)) for row in rows)

	def list_messages(self, ticket_name: str) -> tuple[SupportMessageRecord, ...]:
		# Helpdesk v16.4.0 stores agent replies (`reply_via_agent`, "Sent") and customer replies
		# (`create_communication_via_contact`, "Received") as Communication records of type
		# "Communication". Comments and automated messages are other types and stay internal.
		rows = frappe.get_all(
			COMMUNICATION_DOCTYPE,
			filters={
				"reference_doctype": TICKET_DOCTYPE,
				"reference_name": ticket_name,
				"communication_type": "Communication",
			},
			fields=["name", "sent_or_received", "content", "creation"],
			order_by="creation asc",
			limit=MAX_TICKET_MESSAGES,
		)
		return tuple(
			SupportMessageRecord(
				name=str(row.get("name") or ""),
				author_role="team" if row.get("sent_or_received") == "Sent" else "customer",
				content=str(row.get("content") or ""),
				sent_at=str(row.get("creation") or ""),
			)
			for row in rows
		)

	def verify_private_attachments(
		self,
		ticket_name: str,
		attachment_ids: Sequence[str],
	) -> tuple[str, ...]:
		verified: list[str] = []
		for file_id in attachment_ids:
			if not frappe.db.exists(FILE_DOCTYPE, file_id):
				_deny_access()
			file_doc = frappe.get_doc(FILE_DOCTYPE, file_id)
			if (
				not bool(file_doc.get("is_private"))
				or file_doc.get("attached_to_doctype") != TICKET_DOCTYPE
				or str(file_doc.get("attached_to_name") or "") != ticket_name
				or not frappe.has_permission(FILE_DOCTYPE, "read", doc=file_doc)
			):
				_deny_access()
			verified.append(str(file_doc.name))
		return tuple(verified)

	def create_reply(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		message: str,
		attachments: tuple[str, ...],
	) -> TicketReplyRecord:
		ticket_doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
		if (
			str(getattr(ticket_doc, "custom_platform_company", "") or "") != scope.company
			or normalize_site_name(getattr(ticket_doc, "custom_platform_site", "") or "") != scope.site
		):
			_deny_access()
		ticket_doc.check_permission("write")

		escaped_body = html.escape(message, quote=True)
		contact_reply = getattr(ticket_doc, "create_communication_via_contact", None)
		if callable(contact_reply):
			created_entry = contact_reply(escaped_body)
			reply_name = str(getattr(created_entry, "name", "") or uuid4().hex)
		else:
			comment_doc = ticket_doc.add_comment("Comment", text=escaped_body)
			reply_name = str(getattr(comment_doc, "name", "") or uuid4().hex)

		return TicketReplyRecord(
			name=reply_name,
			ticket=str(ticket_doc.name),
			message=message,
			author=scope.user,
			attachments=attachments,
		)

	def update_ticket_with_version(
		self,
		*,
		scope: TenantSupportScope,
		ticket_name: str,
		version: str,
		changes: dict[str, str],
	) -> dict[str, str]:
		snapshot = self.read_ticket(ticket_name)
		if (
			snapshot is None
			or snapshot.company != scope.company
			or normalize_site_name(snapshot.site) != scope.site
		):
			_deny_access()

		def verify_locked_ticket(locked_doc, requested_changes: dict[str, str]) -> dict[str, str]:
			if (
				str(getattr(locked_doc, "custom_platform_company", "") or "") != scope.company
				or normalize_site_name(getattr(locked_doc, "custom_platform_site", "") or "") != scope.site
			):
				_deny_access()
			return requested_changes

		return update_with_version(
			TICKET_DOCTYPE,
			ticket_name,
			version,
			changes,
			prepare=verify_locked_ticket,
		)
