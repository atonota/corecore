# SPDX-License-Identifier: MIT
"""CC-P688: SDK ubiquitous language glossary and bounded-context validation."""

import json
import operator
import re
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from platform_core.sdk import SDK_VERSION, Module, sdk_message
from platform_core.sdk.capabilities import parse_range

GLOSSARY_FILE = Path(__file__).resolve().parents[1] / "config" / "domain_glossary.json"
DEFAULT_LOCALE = "en-GB"
LEGACY_SDK_RANGE = ">=1.0.0,<2.0.0"
AUTHORIZED_ROLES = frozenset({"System Manager", "Tenant Admin"})
_RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_OPERATORS = {
	">=": operator.ge,
	"<=": operator.le,
	"==": operator.eq,
	"!=": operator.ne,
	">": operator.gt,
	"<": operator.lt,
}


class DomainGlossaryError(ValueError):
	"""Base error for ubiquitous language violations."""


class ConflictingDomainTermError(DomainGlossaryError):
	"""Two terms or owners conflict within the same bounded context."""


class UndefinedDomainTermError(DomainGlossaryError):
	"""A business term or record type is not defined in the bounded context."""


class IncompatibleGlossaryAppError(DomainGlossaryError):
	"""An installed app violates the version range, SDK range or licence policy."""


def _fold(text: str) -> str:
	return text.strip().replace("I", "ı").replace("İ", "i").lower()


def _normalize_locale(raw_locale: str | None) -> str:
	if not isinstance(raw_locale, str) or not raw_locale.strip():
		return DEFAULT_LOCALE
	cleaned = raw_locale.strip().replace("_", "-")
	if cleaned.lower().startswith("tr"):
		return "tr"
	return DEFAULT_LOCALE if cleaned.lower().startswith("en") else cleaned


def _version_in_range(version: str | None, version_range: str) -> bool:
	if not isinstance(version, str) or not _RELEASE.fullmatch(version.strip()):
		return False
	current = tuple(int(part) for part in version.strip().split("."))
	try:
		clauses = parse_range(version_range)
	except ValueError:
		return False
	return all(_OPERATORS[sign](current, bound) for sign, bound in clauses)


@dataclass(frozen=True, slots=True)
class DomainTerm:
	context: str
	concept: str
	meaning: str
	owner: str
	doctype: str
	api: str
	labels: Mapping[str, str]
	conflicting: tuple[str, ...] = ()

	def label(self, locale: str | None = None) -> str:
		chosen = _normalize_locale(locale)
		return self.labels.get(chosen) or self.labels[DEFAULT_LOCALE]

	def as_dict(self, locale: str | None = None, override_label: str | None = None) -> dict[str, object]:
		payload: dict[str, object] = {
			"context": self.context,
			"concept": self.concept,
			"meaning": self.meaning,
			"owner": self.owner,
			"doctype": self.doctype,
			"api": self.api,
			"labels": dict(self.labels),
			"conflicting": list(self.conflicting),
		}
		if locale is not None or override_label is not None:
			payload["label"] = override_label or self.label(locale)
		return payload


class DomainGlossary:
	"""Bounded-context dictionary keeping each context's terms distinct and conflict-free."""

	def __init__(self, entries: Iterable[Mapping[str, object]]) -> None:
		by_context: dict[str, list[DomainTerm]] = {}
		for raw_entry in entries:
			labels = dict(raw_entry.get("labels") or {})  # type: ignore[arg-type]
			term = DomainTerm(
				context=str(raw_entry.get("context") or "").strip(),
				concept=str(raw_entry.get("concept") or "").strip(),
				meaning=str(raw_entry.get("meaning") or "").strip(),
				owner=str(raw_entry.get("owner") or "").strip(),
				doctype=str(raw_entry.get("doctype") or "").strip(),
				api=str(raw_entry.get("api") or "").strip(),
				labels=labels,
				conflicting=tuple(str(word).strip() for word in (raw_entry.get("conflicting") or ()) if str(word).strip()),  # type: ignore[union-attr]
			)
			if not all((term.context, term.concept, term.meaning, term.owner, term.doctype, term.api)):
				raise UndefinedDomainTermError(sdk_message("Undefined business term in this bounded context."))
			if not labels.get("en-GB") or not labels.get("tr"):
				raise UndefinedDomainTermError(sdk_message("Undefined business term in this bounded context."))
			existing = by_context.setdefault(term.context, [])
			folded_conflicts = {_fold(word) for word in term.conflicting}
			for candidate_label in labels.values():
				if _fold(candidate_label) in folded_conflicts:
					raise ConflictingDomainTermError(sdk_message("Conflicting domain term in this bounded context."))
			for peer in existing:
				peer_labels = {_fold(word) for word in peer.labels.values()}
				own_labels = {_fold(word) for word in labels.values()}
				if peer.concept == term.concept or peer.doctype == term.doctype or (peer_labels & own_labels):
					raise ConflictingDomainTermError(sdk_message("Conflicting domain term in this bounded context."))
			existing.append(term)
		self._by_context = {ctx: tuple(rows) for ctx, rows in by_context.items()}

	def terms(self, context: str | None = None) -> tuple[DomainTerm, ...]:
		if context is not None:
			return self._by_context.get(context, ())
		return tuple(term for rows in self._by_context.values() for term in rows)

	def resolve(self, context: str, term_name: str, *, locale: str | None = None) -> DomainTerm:
		rows = self._by_context.get(context)
		if not rows or not isinstance(term_name, str) or not term_name.strip():
			raise UndefinedDomainTermError(sdk_message("Undefined business term in this bounded context."))
		folded = _fold(term_name)
		for candidate in rows:
			if any(folded == _fold(conflict) for conflict in candidate.conflicting):
				raise ConflictingDomainTermError(sdk_message("Conflicting domain term in this bounded context."))
		for candidate in rows:
			candidates = {
				_fold(candidate.concept),
				_fold(candidate.doctype),
				*(_fold(label) for label in candidate.labels.values()),
			}
			if locale is not None and _fold(candidate.label(locale)) == folded:
				return candidate
			if folded in candidates:
				return candidate
		raise UndefinedDomainTermError(sdk_message("Undefined business term in this bounded context."))

	def validate_doctype(
		self,
		context: str,
		schema: Mapping[str, object],
		*,
		writer: str | None = None,
	) -> DomainTerm:
		"""Validate a Frappe DocType JSON mapping against the bounded context's terms."""
		doctype_name = str(schema.get("name") or "").strip()
		matched = self.resolve(context, doctype_name)
		if writer is not None and writer != matched.owner:
			raise ConflictingDomainTermError(sdk_message("Conflicting domain term in this bounded context."))
		context_conflicts = {_fold(word) for entry in self._by_context[context] for word in entry.conflicting}
		for field in schema.get("fields") or ():  # type: ignore[union-attr]
			if isinstance(field, Mapping):
				label = str(field.get("label") or "").strip()
				if label and _fold(label) in context_conflicts:
					raise ConflictingDomainTermError(sdk_message("Conflicting domain term in this bounded context."))
		for extra_term in schema.get("business_terms") or ():  # type: ignore[union-attr]
			self.resolve(context, str(extra_term))
		return matched


@cache
def _glossary_spec() -> dict[str, object]:
	return json.loads(GLOSSARY_FILE.read_text(encoding="utf-8"))


@cache
def default_domain_glossary() -> DomainGlossary:
	return DomainGlossary(_glossary_spec()["terms"])  # type: ignore[arg-type]


class DomainProfileInspector:
	"""Verify installed app versions, SDK ranges and licences on a tenant site."""

	def __init__(
		self,
		installed_apps: Iterable[str],
		read_version: Callable[[str], str | None],
		read_license: Callable[[str], str | None],
		read_sdk_range: Callable[[str], str | None],
	) -> None:
		spec = _glossary_spec()
		self._upstream_ranges: dict[str, str] = dict(spec["supported_upstream_ranges"])  # type: ignore[arg-type]
		self._accepted_licenses = frozenset(spec["accepted_licenses"])  # type: ignore[arg-type]
		self._apps = tuple(installed_apps)
		self._read_version = read_version
		self._read_license = read_license
		self._read_sdk_range = read_sdk_range

	def check(self) -> dict[str, object]:
		apps_report = []
		for app in self._apps:
			version = self._read_version(app)
			license_name = self._read_license(app)
			license_ok = isinstance(license_name, str) and license_name.strip().lower() in self._accepted_licenses
			upstream_range = self._upstream_ranges.get(app)
			upstream_ok = True if upstream_range is None else _version_in_range(version, upstream_range)
			sdk_range = None if app in {"frappe", "platform_core", *self._upstream_ranges} else self._read_sdk_range(app)
			sdk_ok = True if sdk_range is None else _version_in_range(SDK_VERSION, sdk_range)
			compatible = license_ok and upstream_ok and sdk_ok and bool(version)
			apps_report.append(
				{
					"app": app,
					"installed_version": version,
					"supported_range": upstream_range,
					"sdk_version": SDK_VERSION,
					"sdk_supported_range": sdk_range,
					"license": license_name,
					"license_accepted": license_ok,
					"compatible": compatible,
				}
			)
		return {"sdk_version": SDK_VERSION, "apps": apps_report, "compatible": all(row["compatible"] for row in apps_report)}

	def ensure_compatible(self) -> dict[str, object]:
		report = self.check()
		if not report["compatible"]:
			raise IncompatibleGlossaryAppError(sdk_message("The domain profile is not compatible with this site."))
		return report

	@classmethod
	def for_current_site(cls) -> "DomainProfileInspector":
		import frappe

		installed = [app for app in (frappe.get_installed_apps() or ()) if isinstance(app, str)]

		def read_version(app: str) -> str | None:
			try:
				found = frappe.get_attr(f"{app}.__version__")
			except Exception:
				return None
			return found if isinstance(found, str) else None

		def read_license(app: str) -> str | None:
			try:
				declared = frappe.get_hooks("app_license", app_name=app) or []
			except Exception:
				return None
			return declared[-1] if declared and isinstance(declared[-1], str) else None

		def read_sdk_range(app: str) -> str | None:
			site_conf = getattr(frappe, "conf", None) or {}
			if hasattr(site_conf, "get") and isinstance(site_conf.get("ddd05_sdk_range"), str):
				return site_conf["ddd05_sdk_range"]
			source_finder = getattr(frappe, "get_app_source_path", None)
			if not callable(source_finder):
				return LEGACY_SDK_RANGE
			try:
				manifest = tomllib.loads(Path(source_finder(app, "pyproject.toml")).read_text(encoding="utf-8"))
			except Exception:
				return None
			table = (manifest.get("tool") or {}).get("platform_core")
			if table is None:
				return LEGACY_SDK_RANGE
			declared_range = table.get("sdk") if isinstance(table, Mapping) else None
			return declared_range.strip() if isinstance(declared_range, str) and declared_range.strip() else None

		return cls(installed, read_version, read_license, read_sdk_range)


class DomainGlossaryModule(Module):
	"""SDK module base returning the verified ubiquitous language catalogue of the current site."""

	actions = ("domain_glossary",)

	def permitted(self, action: str) -> bool:
		import frappe

		user = getattr(getattr(frappe, "session", None), "user", None)
		if not isinstance(user, str) or not user or user == "Guest":
			return False
		role_reader = getattr(frappe, "get_roles", None)
		roles = set(role_reader(user)) if callable(role_reader) else set()
		return bool(roles & AUTHORIZED_ROLES)

	def domain_glossary(self) -> dict[str, object]:
		import frappe

		profile = DomainProfileInspector.for_current_site().ensure_compatible()
		locale = _normalize_locale(getattr(getattr(frappe, "local", None), "lang", None))
		translator = getattr(frappe, "_", None)
		glossary = default_domain_glossary()
		terms_out = []
		for term in glossary.terms():
			english_label = term.label("en-GB")
			translated = translator(english_label, context=term.context) if callable(translator) else english_label
			chosen_label = translated if isinstance(translated, str) and translated != english_label else term.label(locale)
			if any(_fold(chosen_label) == _fold(conflict) for conflict in term.conflicting):
				raise ConflictingDomainTermError(sdk_message("Conflicting domain term in this bounded context."))
			terms_out.append(term.as_dict(locale=locale, override_label=chosen_label))
		return {"locale": locale, "profile": profile, "terms": terms_out}
