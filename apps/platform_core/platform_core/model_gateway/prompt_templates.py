# SPDX-License-Identifier: MIT
"""Versioned prompt templates for the model gateway (CC-150).

Prompt templates are stored per site with a stable template identifier, a
positive integer version, and an explicit publication status. Live completions
resolve only published versions and pin the selected version at the start of
the operation so drafts or concurrent edits never mix into an active request.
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
STATUSES = frozenset({DRAFT, PUBLISHED, ARCHIVED})
TEMPLATE_ROLES = frozenset({"system", "user"})
TEMPLATE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,139}\Z")
PLACEHOLDER_PATTERN = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
MAX_VERSION = 1_000_000
MAX_TEMPLATE_VERSIONS = 500
RECORD_FIELDS = ("template_id", "version", "status", "message_role", "prompt_content")


def valid_template_id(template_id: object) -> bool:
	"""Return True when template_id uses the supported ASCII identifier format."""
	return isinstance(template_id, str) and bool(TEMPLATE_ID_PATTERN.fullmatch(template_id))


def valid_version(version: object) -> bool:
	"""Return True when version is a positive integer within gateway bounds."""
	return type(version) is int and 1 <= version <= MAX_VERSION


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


@dataclass(frozen=True, slots=True)
class PromptTemplate:
	"""One stored version of a prompt template."""

	template_id: str
	version: int
	content: str
	status: str = DRAFT
	role: str = "system"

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

	def message(self) -> dict[str, str]:
		return {"role": self.role, "content": self.rendered_content}

	def compose_messages(self, caller_messages: list) -> list:
		return [self.message(), *caller_messages]

	def stamp_response(self, completion_payload: dict) -> dict:
		return {
			**completion_payload,
			"template_id": self.template_id,
			"template_version": self.version,
		}


class PromptTemplateStore(ABC):
	"""Read interface for versioned prompt templates."""

	@abstractmethod
	def get_version(self, template_id: str, version: int) -> PromptTemplate | None:
		"""Return one specific version of template_id, or None when absent."""

	@abstractmethod
	def list_published(self, template_id: str) -> tuple[PromptTemplate, ...]:
		"""Return all published versions of template_id ordered by version."""


class InMemoryPromptTemplateStore(PromptTemplateStore):
	"""Isolated in-memory prompt template store that protects published versions."""

	def __init__(self, initial: tuple[PromptTemplate, ...] | list[PromptTemplate] = ()) -> None:
		self._records: dict[tuple[str, int], PromptTemplate] = {}
		for entry in initial:
			self.save(entry)

	def save(self, template: PromptTemplate) -> PromptTemplate:
		if not isinstance(template, PromptTemplate):
			raise TypeError("InMemoryPromptTemplateStore expects PromptTemplate instances.")
		record_key = (template.template_id, template.version)
		existing = self._records.get(record_key)
		if existing is not None and existing.is_published:
			if (
				template.content != existing.content
				or template.role != existing.role
				or template.status == DRAFT
			):
				raise ValueError("A published prompt template version cannot be modified.")
		self._records[record_key] = template
		return template

	def publish(self, template_id: str, version: int) -> PromptTemplate:
		existing = self._records.get((template_id, version))
		if existing is None:
			raise KeyError((template_id, version))
		published = PromptTemplate(
			template_id=existing.template_id,
			version=existing.version,
			content=existing.content,
			status=PUBLISHED,
			role=existing.role,
		)
		self._records[(template_id, version)] = published
		return published

	def get_version(self, template_id: str, version: int) -> PromptTemplate | None:
		return self._records.get((template_id, version))

	def list_published(self, template_id: str) -> tuple[PromptTemplate, ...]:
		matches = [
			entry
			for (stored_id, _stored_version), entry in self._records.items()
			if stored_id == template_id and entry.is_published
		]
		matches.sort(key=lambda entry: entry.version)
		return tuple(matches)


def _row_to_template(row) -> PromptTemplate:
	raw_version = getattr(row, "version", None)
	try:
		return PromptTemplate(
			template_id=getattr(row, "template_id", ""),
			version=raw_version,
			content=getattr(row, "prompt_content", ""),
			status=getattr(row, "status", DRAFT),
			role=getattr(row, "message_role", "system") or "system",
		)
	except ValueError:
		raise Denied(503, "gateway_unavailable") from None


class SitePromptTemplateStore(PromptTemplateStore):
	"""Read prompt template versions from the current tenant site through an injected reader."""

	def __init__(self, record_reader) -> None:
		if not callable(record_reader):
			raise TypeError("SitePromptTemplateStore requires a callable record_reader.")
		self._record_reader = record_reader

	def get_version(self, template_id: str, version: int) -> PromptTemplate | None:
		rows = self._record_reader(
			{"template_id": template_id, "version": version},
			limit=1,
		)
		if not rows:
			return None
		return _row_to_template(rows[0])

	def list_published(self, template_id: str) -> tuple[PromptTemplate, ...]:
		rows = self._record_reader(
			{"template_id": template_id, "status": PUBLISHED},
			limit=MAX_TEMPLATE_VERSIONS,
		)
		templates = [_row_to_template(row) for row in rows]
		published_only = [entry for entry in templates if entry.is_published]
		published_only.sort(key=lambda entry: entry.version)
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
	"""Resolve and pin an eligible published prompt template for one operation."""

	def __init__(self, store: PromptTemplateStore) -> None:
		if (
			store is None
			or not callable(getattr(store, "get_version", None))
			or not callable(getattr(store, "list_published", None))
		):
			raise TypeError("PromptTemplateService requires a PromptTemplateStore.")
		self._store = store

	def pin(
		self,
		template_id: str,
		*,
		version: int | None = None,
		variables: dict[str, str] | None = None,
	) -> PinnedPrompt:
		validate_request_inputs(template_id, version, variables)
		if version is not None:
			selected = self._store.get_version(template_id, version)
			if selected is None or not selected.is_published:
				raise Denied(400, "template_not_published")
		else:
			eligible = [
				candidate
				for candidate in self._store.list_published(template_id)
				if candidate.is_published
			]
			if not eligible:
				raise Denied(400, "template_not_published")
			selected = max(eligible, key=lambda candidate: candidate.version)
		rendered = selected.render(variables)
		return PinnedPrompt(
			template_id=selected.template_id,
			version=selected.version,
			role=selected.role,
			rendered_content=rendered,
		)


def for_current_site() -> PromptTemplateService:
	"""Build a PromptTemplateService wired to the current Frappe site."""
	return PromptTemplateService(SitePromptTemplateStore.for_current_site())
