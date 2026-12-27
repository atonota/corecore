"""G-138 help content rules. Pure functions without Frappe, so every step is unit tested.

Fallback order: tenant topic, application topic, the Frappe field `description`,
then the generic "no help" answer with a request-help action. A field the user
cannot read gets no help from any step.
"""

import re
from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

TENANT = "Tenant"
APP = "App"
PUBLISHED = "Published"
IN_REVIEW = "In Review"
FIELD = "Field"
COMPONENT = "Component"
ROUTE = "Route"
LAYERS = ((TENANT, "tenant"), (APP, "app"))
NO_HELP_MESSAGE = "No help is available for this field."
NO_PAGE_HELP_MESSAGE = "No help is available for this page."
REQUEST_HELP = "request_help"
HELP_URL_FIELDS = ("tour_url", "doc_url", "support_url")
# CC-P314: a version without a note in the reader's language shows its British English note.
RELEASE_NOTE_FALLBACK_LANGUAGE = "en-GB"
DEFAULT_RELEASE_NOTES = 10
MAX_RELEASE_NOTES = 50


def _text(value) -> str:
	return value.strip() if isinstance(value, str) else ""


def _base_language(language: str) -> str:
	return language.split("-", 1)[0]


def is_safe_help_url(value: str | None) -> bool:
	"""Allow HTTPS and site-relative paths, without browser URL normalization tricks."""
	if value is None:
		return True
	if not isinstance(value, str):
		return False
	if not value.strip():
		return True
	if "\\" in value or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
		return False
	if value.startswith("//"):
		return False
	try:
		parts = urlsplit(value)
		# Accessing hostname and port also rejects malformed authority values.
		host, _port = parts.hostname, parts.port
	except ValueError:
		return False
	if parts.scheme:
		return (
			value.lower().startswith("https://")
			and parts.scheme == "https"
			and bool(host)
			and parts.username is None
			and parts.password is None
		)
	return not parts.netloc and bool(parts.path) and ":" not in parts.path.split("/", 1)[0]


def _matches_field(topic: Mapping, doctype: str, fieldname: str) -> bool:
	return (
		topic.get("status") == PUBLISHED
		and topic.get("target_type") == FIELD
		and topic.get("document_type") == doctype
		and topic.get("fieldname") == fieldname
	)


def _language_rank(entry_language: str, language: str) -> int | None:
	"""Help language order: exact language 2, base language 1, language-neutral 0, otherwise None."""
	if not entry_language:
		return 0
	if entry_language == language:
		return 2
	if entry_language == _base_language(language):
		return 1
	return None


def _rank(topic: Mapping, language: str, version: str | None, roles: set[str]) -> tuple | None:
	"""Return the sort key of a topic that applies, or None when it does not apply."""
	language_rank = _language_rank(_text(topic.get("language")), language)
	if language_rank is None:
		return None
	topic_version = _text(topic.get("version"))
	if topic_version and topic_version != (version or ""):
		return None
	target_roles = set(topic.get("roles") or ())
	if target_roles and not target_roles & roles:
		return None
	return (language_rank, 1 if topic_version else 0, str(topic.get("modified") or ""))


def safe_support_url(link) -> str | None:
	"""The tenant's general support link (F8). Blank or unsafe values give no link."""
	return link.strip() if isinstance(link, str) and link.strip() and is_safe_help_url(link) else None


def _no_help(message: str, support_url) -> dict:
	"""Generic answer without a help topic. Only the tenant support link may be filled."""
	return {
		**_answer("none", message=message, actions=(REQUEST_HELP,)),
		"support_url": safe_support_url(support_url),
	}


def _answer(source: str, *, topic: Mapping | None = None, content=None, message=None, actions=()) -> dict:
	return {
		"source": source,
		"topic": topic.get("name") if topic else None,
		"title": topic.get("title") if topic else None,
		"content": content,
		"message": message,
		"actions": list(actions),
		**{
			key: (_text(topic.get(key)) or None) if topic and is_safe_help_url(topic.get(key)) else None
			for key in HELP_URL_FIELDS
		},
	}


def resolve_field_help(
	*,
	doctype: str,
	fieldname: str,
	readable: bool,
	topics: Iterable[Mapping],
	description: str | None,
	language: str,
	version: str | None,
	roles: Iterable[str],
	support_url: str | None = None,
) -> dict:
	"""Pick the help of one field. `readable` is the user's read permission on the field.

	`support_url` is the tenant's general support link. It is used only without a help topic.
	"""
	if not readable:
		return _answer("unavailable")
	role_set = set(roles)
	ranked: dict[str, list] = {layer: [] for layer, _source in LAYERS}
	for topic in topics:
		if not _matches_field(topic, doctype, fieldname) or topic.get("layer") not in ranked:
			continue
		rank = _rank(topic, language or "", version, role_set)
		if rank is not None:
			ranked[topic["layer"]].append((rank, topic))
	for layer, source in LAYERS:
		if ranked[layer]:
			best = max(ranked[layer], key=lambda item: item[0])[1]
			return _answer(source, topic=best, content=best.get("content"))
	if _text(description):
		return {
			**_answer("description", content=description.strip()),
			"support_url": safe_support_url(support_url),
		}
	return _no_help(NO_HELP_MESSAGE, support_url)


def resolve_component_help(
	*,
	component_id: str,
	topics: Iterable[Mapping],
	language: str,
	versions: Mapping[str, str | None],
	roles: Iterable[str],
) -> dict | None:
	"""Apply the field-topic ranking to component topics from the current site only."""
	role_set = set(roles)
	ranked: dict[str, list] = {layer: [] for layer, _source in LAYERS}
	for topic in topics:
		if (
			topic.get("status") != PUBLISHED
			or topic.get("target_type") != COMPONENT
			or topic.get("component_id") != component_id
			or topic.get("layer") not in ranked
		):
			continue
		rank = _rank(topic, language or "", versions.get(topic.get("app")), role_set)
		if rank is not None:
			ranked[topic["layer"]].append((rank, topic))
	for layer, source in LAYERS:
		if ranked[layer]:
			best = max(ranked[layer], key=lambda item: item[0])[1]
			return {"component_id": component_id, **_answer(source, topic=best, content=best.get("content"))}
	return None


def _route_segments(route: str) -> list[str]:
	path = route.split("?", 1)[0].split("#", 1)[0].strip()
	return [part for part in path.split("/") if part]


def _is_placeholder(segment: str) -> bool:
	return segment == "*" or (segment.startswith(":") and len(segment) > 1)


def route_matches(pattern: str, route: str) -> bool:
	"""Match a route to a pattern. `*` and `:name` match exactly one path segment.

	Trailing slashes, the query string and the fragment of the route are ignored.
	"""
	if not _text(pattern) or not _text(route):
		return False
	expected, actual = _route_segments(pattern), _route_segments(route)
	return len(expected) == len(actual) and all(
		_is_placeholder(want) or want == got for want, got in zip(expected, actual, strict=True)
	)


def resolve_route_help(
	*,
	route: str,
	topics: Iterable[Mapping],
	language: str,
	versions: Mapping[str, str | None],
	roles: Iterable[str],
	support_url: str | None = None,
) -> dict:
	"""Pick the page help of one route (F9). Without a topic, return the generic answer (F8).

	Order: tenant before application, then the pattern with more literal segments, then
	the field-help language, version and recency ranking.
	"""
	role_set = set(roles)
	ranked: dict[str, list] = {layer: [] for layer, _source in LAYERS}
	for topic in topics:
		pattern = topic.get("route_pattern") or ""
		if (
			topic.get("status") != PUBLISHED
			or topic.get("target_type") != ROUTE
			or topic.get("layer") not in ranked
			or not route_matches(pattern, route)
		):
			continue
		rank = _rank(topic, language or "", versions.get(topic.get("app")), role_set)
		if rank is not None:
			literal = sum(not _is_placeholder(part) for part in _route_segments(pattern))
			ranked[topic["layer"]].append(((literal, *rank), topic))
	for layer, source in LAYERS:
		if ranked[layer]:
			best = max(ranked[layer], key=lambda candidate: candidate[0])[1]
			answer = _answer(source, topic=best, content=best.get("content"))
			return {"route": route, "route_pattern": best.get("route_pattern"), **answer}
	return {"route": route, "route_pattern": None, **_no_help(NO_PAGE_HELP_MESSAGE, support_url)}


def _version_key(version: str) -> tuple:
	"""Sort key of a version: numeric segments compare as numbers, so 1.10.0 is after 1.9.0."""
	return tuple(
		(1, int(part), "") if part.isdigit() else (0, 0, part) for part in re.split(r"[.+-]", version)
	)


def resolve_release_notes(*, notes: Iterable[Mapping], language: str, limit: int) -> list[dict]:
	"""Pick one release note per version for a reader (CC-P314), newest version first.

	A note is chosen with the help language order: exact language, then base language. A
	version without such a note shows its `en-GB` note, marked with `fallback`. A version
	without either note is left out. Among equal notes the most recently modified one wins.
	"""
	best: dict[str, tuple] = {}
	for note in notes:
		version, content = _text(note.get("version")), _text(note.get("content"))
		note_language = _text(note.get("language"))
		if not version or not content or not note_language:
			continue
		rank = _language_rank(note_language, language or "")
		if rank is None:
			if note_language != RELEASE_NOTE_FALLBACK_LANGUAGE:
				continue
			rank = -1
		key = (rank, str(note.get("modified") or ""))
		if version not in best or key > best[version][0]:
			best[version] = (key, note)
	newest = sorted(best, key=_version_key, reverse=True)[: max(limit, 0)]
	return [
		{
			"version": version,
			"note": best[version][1].get("name"),
			"language": _text(best[version][1].get("language")),
			"content": _text(best[version][1].get("content")),
			"fallback": best[version][0][0] < 0,
		}
		for version in newest
	]


def target_errors(topic: Mapping, *, field_exists: bool = False, field_is_custom: bool = False) -> list[str]:
	"""List the target problems of a topic. Help on a custom field belongs to the tenant."""
	kind = topic.get("target_type")
	if kind == FIELD:
		missing = [key for key in ("document_type", "fieldname") if not _text(topic.get(key))]
		if missing:
			return missing
		if not field_exists:
			return ["field_missing"]
		if field_is_custom and topic.get("layer") != TENANT:
			return ["custom_field_layer"]
		return []
	if kind == COMPONENT:
		return [] if _text(topic.get("component_id")) else ["component_id"]
	if kind == ROUTE:
		return [] if _text(topic.get("route_pattern")) else ["route_pattern"]
	return ["target_type"]


def layer_errors(layer: str | None, stored_layer: str | None, *, platform_editor: bool) -> list[str]:
	"""List the layer problems of a save. `stored_layer` is None for a new topic.

	Application content belongs to the platform. Another editor, such as the tenant
	administrator, writes tenant content only and cannot move a topic between the layers.
	"""
	if platform_editor:
		return []
	if layer != TENANT or stored_layer not in (None, TENANT):
		return ["app_layer_closed"]
	return []


def publish_errors(status: str | None, stored_status: str | None) -> list[str]:
	"""List the review problems of a save. `stored_status` is None for a new topic.

	A topic becomes published only from the review state. A published topic stays published.
	"""
	if status == PUBLISHED and stored_status not in (IN_REVIEW, PUBLISHED):
		return ["publish_without_review"]
	return []


def _ratio(part: int, total: int) -> float | None:
	return round(part / total, 4) if total else None


def coverage_report(fields: Iterable[Mapping], topics: Iterable[Mapping]) -> dict:
	"""Share of fields with help. A published topic or a field description counts as help."""
	with_topic = {
		(topic.get("document_type"), topic.get("fieldname"))
		for topic in topics
		if topic.get("status") == PUBLISHED and topic.get("target_type") == FIELD
	}
	total = topic_count = description_count = 0
	missing = []
	for field in fields:
		total += 1
		key = (field.get("doctype"), field.get("fieldname"))
		if key in with_topic:
			topic_count += 1
		elif _text(field.get("description")):
			description_count += 1
		else:
			missing.append(
				{"doctype": key[0], "fieldname": key[1], "is_custom": bool(field.get("is_custom"))}
			)
	covered = topic_count + description_count
	return {
		"total": total,
		"with_topic": topic_count,
		"with_description_only": description_count,
		"covered": covered,
		"without_help": total - covered,
		"ratio": _ratio(covered, total),
		"topic_ratio": _ratio(topic_count, total),
		"missing": missing,
	}
