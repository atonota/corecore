# SPDX-License-Identifier: MIT
"""Versioned and localized prompt templates for the model gateway (CC-150, CC-P301).

Prompt templates are stored per site with a stable template identifier, a BCP 47
locale tag, a positive integer version, and an explicit publication status. Live
completions select published versions according to the calling user's locale in
exact-tag, language-root, and en-GB order, and pin the selected version at the
start of the operation so drafts or concurrent edits never mix into an active request.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

import frappe

from platform_core.model_gateway.policy import Denied

DOCTYPE = "PLT AI Prompt Template"
DRAFT = "draft"
PUBLISHED = "published"
ARCHIVED = "archived"
DEFAULT_LOCALE = "en-GB"
STATUSES = frozenset({DRAFT, PUBLISHED, ARCHIVED})
TEMPLATE_ROLES = frozenset({"system", "user"})
TEMPLATE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,139}\Z")
LOCALE_TAG_PATTERN = re.compile(r"[a-z]{2,3}(?:-[A-Z][a-z]{3})?(?:-(?:[A-Z]{2}|[0-9]{3}))?\Z")
PLACEHOLDER_PATTERN = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
MAX_VERSION = 1_000_000
MAX_TEMPLATE_VERSIONS = 500
RECORD_FIELDS = ("template_id", "locale", "version", "status", "message_role", "prompt_content")


def valid_template_id(template_id: object) -> bool:
	"""Return True when template_id uses the supported ASCII identifier format."""
	return isinstance(template_id, str) and bool(TEMPLATE_ID_PATTERN.fullmatch(template_id))


def valid_version(version: object) -> bool:
	"""Return True when version is a positive integer within gateway bounds."""
	return type(version) is int and 1 <= version <= MAX_VERSION


def normalize_locale(raw_locale: object, *, allow_extensions: bool = False) -> str | None:
	"""Canonicalize a BCP 47 locale tag such as tr, tr-TR, or en-GB, or return None."""
	if not isinstance(raw_locale, str):
		return None
	cleaned = raw_locale.strip().replace("_", "-")
	if not cleaned or not cleaned.isascii():
		return None
	subtags = cleaned.split("-")
	if allow_extensions:
		for position, subtag in enumerate(subtags):
			if position >= 1 and len(subtag) == 1 and subtag.isalnum():
				subtags = subtags[:position]
				break
	if not subtags or any(not subtag for subtag in subtags):
		return None
	formatted = [subtags[0].lower()]
	for subtag in subtags[1:]:
		if len(subtag) == 4 and subtag.isalpha():
			formatted.append(subtag.title())
		elif len(subtag) == 2 and subtag.isalpha():
			formatted.append(subtag.upper())
		else:
			formatted.append(subtag)
	canonical = "-".join(formatted)
	return canonical if LOCALE_TAG_PATTERN.fullmatch(canonical) else None


def valid_locale(raw_locale: object) -> bool:
	"""Return True when raw_locale is a supported BCP 47 locale tag."""
	return normalize_locale(raw_locale) is not None


def locale_fallback_chain(raw_locale: object) -> tuple[str, ...]:
	"""Build the ordered selection chain: exact tag, language root, then en-GB."""
	active_tag = normalize_locale(raw_locale, allow_extensions=True) or DEFAULT_LOCALE
	language_root = active_tag.split("-", 1)[0]
	return tuple(dict.fromkeys((active_tag, language_root, DEFAULT_LOCALE)))


def valid_variables(bindings: object) -> bool:
	"""Return True when bindings is None or a string-to-string mapping."""
	return bindings is None or (
		isinstance(bindings, dict)
		and all(isinstance(key, str) and isinstance(entry, str) for key, entry in bindings.items())
	)


def validate_request_inputs(
	template_id: object,
	template_version: object = None,
	template_variables: object = None,
) -> None:
	"""Reject malformed template request arguments before touching site records."""
	if template_id is None:
		if template_version is not None or template_variables is not None:
			raise Denied(400, "invalid_request")
		return
	if not valid_template_id(template_id):
		raise Denied(400, "invalid_request")
	if template_version is not None and not valid_version(template_version):
		raise Denied(400, "invalid_request")
	if not valid_variables(template_variables):
		raise Denied(400, "invalid_request")


class UserLocaleReader(ABC):
	"""Read the active calling user's BCP 47 locale tag."""

	@abstractmethod
	def current_locale(self) -> str:
		"""Return the normalized BCP 47 locale tag for the current caller."""


class SiteUserLocaleReader(UserLocaleReader):
	"""Resolve caller locale from User.language, System Settings.language, then en-GB."""

	def __init__(self, user_language_reader, tenant_language_reader) -> None:
		if not callable(user_language_reader) or not callable(tenant_language_reader):
			raise TypeError("SiteUserLocaleReader requires callable language readers.")
		self._user_language_reader = user_language_reader
		self._tenant_language_reader = tenant_language_reader

	def current_locale(self) -> str:
		active_user = getattr(getattr(frappe, "session", None), "user", None)
		if isinstance(active_user, str) and active_user.strip() and active_user != "Guest":
			if user_tag := normalize_locale(
				self._user_language_reader(active_user),
				allow_extensions=True,
			):
				return user_tag
		if tenant_tag := normalize_locale(self._tenant_language_reader(), allow_extensions=True):
			return tenant_tag
		return DEFAULT_LOCALE

	@classmethod
	def for_current_site(cls) -> SiteUserLocaleReader:
		def read_user_language(active_user: str):
			get_value = getattr(getattr(frappe, "db", None), "get_value", None)
			return get_value("User", active_user, "language") if callable(get_value) else None

		def read_tenant_language():
			get_single = getattr(getattr(frappe, "db", None), "get_single_value", None)
			return get_single("System Settings", "language") if callable(get_single) else None

		return cls(read_user_language, read_tenant_language)


@dataclass(frozen=True, slots=True)
class PromptTemplate:
	"""One stored localized version of a prompt template."""

	template_id: str
	version: int
	content: str
	status: str = DRAFT
	role: str = "system"
	locale: str = DEFAULT_LOCALE

	def __post_init__(self) -> None:
		if not valid_template_id(self.template_id):
			raise ValueError("Invalid prompt template identifier.")
		if not valid_version(self.version):
			raise ValueError("Prompt template version must be a positive integer.")
		if not isinstance(self.content, str) or not self.content.strip():
			raise ValueError("Prompt template content must be non-empty text.")
		if self.status not in STATUSES:
			raise ValueError("Unsupported prompt template publication status.")
		if self.role not in TEMPLATE_ROLES:
			raise ValueError("Unsupported prompt template message role.")
		normalized_locale = normalize_locale(self.locale)
		if normalized_locale is None:
			raise ValueError("Invalid prompt template locale.")
		object.__setattr__(self, "locale", normalized_locale)

	@property
	def is_published(self) -> bool:
		return self.status == PUBLISHED

	def placeholders(self) -> frozenset[str]:
		return frozenset(PLACEHOLDER_PATTERN.findall(self.content))

	def render(self, bindings: dict[str, str] | None = None) -> str:
		if not valid_variables(bindings):
			raise Denied(400, "invalid_request")
		provided = bindings or {}
		if self.placeholders() != frozenset(provided):
			raise Denied(400, "invalid_request")
		if not provided:
			return self.content
		return PLACEHOLDER_PATTERN.sub(lambda match: provided[match.group(1)], self.content)


@dataclass(frozen=True, slots=True)
class PinnedPrompt:
	"""Immutable template snapshot fixed for the lifetime of one gateway operation."""

	template_id: str
	version: int
	role: str
	rendered_content: str
	locale: str = DEFAULT_LOCALE

	def message(self) -> dict[str, str]:
		return {"role": self.role, "content": self.rendered_content}

	def compose_messages(self, caller_messages: list) -> list:
		return [self.message(), *caller_messages]

	def stamp_response(self, completion_payload: dict) -> dict:
		return {
			**completion_payload,
			"template_id": self.template_id,
			"template_version": self.version,
			"template_locale": self.locale,
		}


class PromptTemplateStore(ABC):
	"""Read interface for versioned and localized prompt templates."""

	@abstractmethod
	def get_version(
		self,
		template_id: str,
		version: int,
		locale: str = DEFAULT_LOCALE,
	) -> PromptTemplate | None:
		"""Return one specific localized version of template_id, or None when absent."""

	@abstractmethod
	def list_published(self, template_id: str) -> tuple[PromptTemplate, ...]:
		"""Return all published versions of template_id ordered by version."""


class InMemoryPromptTemplateStore(PromptTemplateStore):
	"""Isolated in-memory prompt template store that protects published versions."""

	def __init__(self, initial: tuple[PromptTemplate, ...] | list[PromptTemplate] = ()) -> None:
		self._records: dict[tuple[str, str, int], PromptTemplate] = {}
		for entry in initial:
			self.save(entry)

	def save(self, template: PromptTemplate) -> PromptTemplate:
		if not isinstance(template, PromptTemplate):
			raise TypeError("InMemoryPromptTemplateStore expects PromptTemplate instances.")
		record_key = (template.template_id, template.locale, template.version)
		existing = self._records.get(record_key)
		if existing is not None and existing.is_published:
			if (
				template.content != existing.content
				or template.role != existing.role
				or template.locale != existing.locale
				or template.status == DRAFT
			):
				raise ValueError("A published prompt template version cannot be modified.")
		self._records[record_key] = template
		return template

	def publish(self, template_id: str, version: int, locale: str = DEFAULT_LOCALE) -> PromptTemplate:
		normalized_locale = normalize_locale(locale)
		if normalized_locale is None:
			raise ValueError("Invalid prompt template locale.")
		record_key = (template_id, normalized_locale, version)
		existing = self._records.get(record_key)
		if existing is None:
			raise KeyError(record_key)
		published = PromptTemplate(
			template_id=existing.template_id,
			version=existing.version,
			content=existing.content,
			status=PUBLISHED,
			role=existing.role,
			locale=existing.locale,
		)
		self._records[record_key] = published
		return published

	def get_version(
		self,
		template_id: str,
		version: int,
		locale: str = DEFAULT_LOCALE,
	) -> PromptTemplate | None:
		normalized_locale = normalize_locale(locale)
		if normalized_locale is None:
			return None
		return self._records.get((template_id, normalized_locale, version))

	def list_published(self, template_id: str) -> tuple[PromptTemplate, ...]:
		matches = [
			entry
			for (stored_id, _stored_locale, _stored_version), entry in self._records.items()
			if stored_id == template_id and entry.is_published
		]
		matches.sort(key=lambda entry: (entry.version, entry.locale))
		return tuple(matches)


def _row_to_template(row) -> PromptTemplate:
	raw_version = getattr(row, "version", None)
	raw_locale = getattr(row, "locale", None)
	resolved_locale = (
		DEFAULT_LOCALE
		if raw_locale is None or (isinstance(raw_locale, str) and not raw_locale.strip())
		else raw_locale
	)
	try:
		return PromptTemplate(
			template_id=getattr(row, "template_id", ""),
			version=raw_version,
			content=getattr(row, "prompt_content", ""),
			status=getattr(row, "status", DRAFT),
			role=getattr(row, "message_role", "system") or "system",
			locale=resolved_locale,
		)
	except ValueError:
		raise Denied(503, "gateway_unavailable") from None


class SitePromptTemplateStore(PromptTemplateStore):
	"""Read prompt template versions from the current tenant site through an injected reader."""

	def __init__(self, record_reader) -> None:
		if not callable(record_reader):
			raise TypeError("SitePromptTemplateStore requires a callable record_reader.")
		self._record_reader = record_reader

	def get_version(
		self,
		template_id: str,
		version: int,
		locale: str = DEFAULT_LOCALE,
	) -> PromptTemplate | None:
		target_locale = normalize_locale(locale)
		if target_locale is None:
			return None
		rows = self._record_reader(
			{"template_id": template_id, "version": version},
			limit=MAX_TEMPLATE_VERSIONS,
		)
		for row in rows:
			candidate = _row_to_template(row)
			if candidate.locale == target_locale:
				return candidate
		return None

	def list_published(self, template_id: str) -> tuple[PromptTemplate, ...]:
		rows = self._record_reader(
			{"template_id": template_id, "status": PUBLISHED},
			limit=MAX_TEMPLATE_VERSIONS,
		)
		templates = [_row_to_template(row) for row in rows]
		published_only = [entry for entry in templates if entry.is_published]
		published_only.sort(key=lambda entry: (entry.version, entry.locale))
		return tuple(published_only)

	@classmethod
	def for_current_site(cls) -> SitePromptTemplateStore:
		def read_site_rows(filters: dict, *, limit: int):
			return frappe.get_all(
				DOCTYPE,
				filters=filters,
				fields=list(RECORD_FIELDS),
				limit=limit,
			)

		return cls(read_site_rows)


class PromptTemplateService:
	"""Resolve and pin an eligible localized prompt template for one operation."""

	def __init__(
		self,
		store: PromptTemplateStore,
		locale_reader: UserLocaleReader | None = None,
	) -> None:
		if (
			store is None
			or not callable(getattr(store, "get_version", None))
			or not callable(getattr(store, "list_published", None))
		):
			raise TypeError("PromptTemplateService requires a PromptTemplateStore.")
		resolved_reader = SiteUserLocaleReader.for_current_site() if locale_reader is None else locale_reader
		if not callable(getattr(resolved_reader, "current_locale", None)):
			raise TypeError("PromptTemplateService requires a UserLocaleReader with current_locale().")
		self._store = store
		self._locale_reader = resolved_reader

	def current_locale(self) -> str:
		active_tag = normalize_locale(self._locale_reader.current_locale(), allow_extensions=True)
		if active_tag is None:
			raise Denied(503, "gateway_unavailable")
		return active_tag

	def pin(
		self,
		template_id: str,
		*,
		version: int | None = None,
		variables: dict[str, str] | None = None,
		locale: str | None = None,
	) -> PinnedPrompt:
		validate_request_inputs(template_id, version, variables)
		if locale is None:
			active_locale = self.current_locale()
		else:
			normalized_requested = normalize_locale(locale, allow_extensions=True)
			if normalized_requested is None:
				raise Denied(400, "invalid_request")
			active_locale = normalized_requested
		fallback_locales = locale_fallback_chain(active_locale)
		selected: PromptTemplate | None = None
		if version is not None:
			for candidate_locale in fallback_locales:
				candidate = self._store.get_version(template_id, version, locale=candidate_locale)
				if candidate is not None and candidate.is_published:
					selected = candidate
					break
		else:
			published_entries = [
				candidate
				for candidate in self._store.list_published(template_id)
				if candidate.is_published
			]
			for candidate_locale in fallback_locales:
				locale_matches = [
					candidate
					for candidate in published_entries
					if candidate.locale == candidate_locale
				]
				if locale_matches:
					selected = max(locale_matches, key=lambda candidate: candidate.version)
					break
		if selected is None:
			raise Denied(400, "template_not_published")
		rendered = selected.render(variables)
		return PinnedPrompt(
			template_id=selected.template_id,
			version=selected.version,
			role=selected.role,
			rendered_content=rendered,
			locale=selected.locale,
		)


def for_current_site(locale_reader: UserLocaleReader | None = None) -> PromptTemplateService:
	"""Build a PromptTemplateService wired to the current Frappe site."""
	return PromptTemplateService(
		SitePromptTemplateStore.for_current_site(),
		locale_reader=locale_reader,
	)
