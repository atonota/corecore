# SPDX-License-Identifier: MIT
"""CC-P395: a described page becomes a Frappe Builder draft, and a human publishes it.

Frappe Builder stays unchanged. Its own assistant, Bob, keeps its model settings inside Builder and
calls the provider with its own adapter. Bob may stay on only if its model call shows in the
usage ledger of the model gateway. `probe_bob` makes one small call and checks the ledger. Without
a new ledger row Bob is closed: `is_bob_request` lets the request guard refuse Bob's methods.
Manual editing in Builder and human publishing keep working while Bob is closed.

`draft_page` sends the description through the gateway (model_gateway.api.complete). The model
answers with a title and sections only. The server turns them into Builder blocks of a few
registered elements and escapes every text, so model output never becomes markup. The blocks go
to `draft_blocks` of an unpublished Builder Page. Builder serves only published pages, so a
visitor cannot open the draft. Builder's own `publish` moves the draft blocks live.

Every language gets its own page, with the route "<language>/<slug>". A human approves each one.
CC-P438: pages with the same slug are the language versions of one page. Each version is published
on its own. With a history, every publish and restore is recorded with the person, the time and the
live blocks, so a human can bring back an earlier version. Live blocks that no release holds, such
as a publish from the Builder screen, are recorded before they are replaced. Every published version
then carries `hreflang` links to the published versions only. Drafts stay out of the links.

The module has no Frappe import, so the tests run without a bench. The site adapters are in
`platform_core.ai.builder_assistant_api`.
"""

import html
import json
import re
from uuid import uuid4

DRAFT = "draft"
# Builder blocks the server builds. A model answer cannot add another element.
ALLOWED_ELEMENTS = ("div", "section", "h1", "h2", "p")
LANGUAGE = re.compile(r"^[a-z]{2,3}(-[A-Z]{2})?$")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# Builder renders a page as a template, so these markers in a model answer would run as code.
TEMPLATE_MARKER = re.compile(r"\{[{%#]")
# The page head part that holds the language links. Other head HTML of the page stays.
HREFLANG_START = "<!-- platform_core:hreflang -->"
HREFLANG_END = "<!-- /platform_core:hreflang -->"
HREFLANG_BLOCK = re.compile(re.escape(HREFLANG_START) + ".*?" + re.escape(HREFLANG_END), re.S)
# Live blocks of a page that never had content. There is nothing to keep.
EMPTY_BLOCKS = (None, "", "[]")
MAX_DESCRIPTION = 2000
MAX_SECTIONS = 12
MAX_TEXT = 2000
# A gateway answer without JSON text in "text".
UNREADABLE_ANSWER = (KeyError, TypeError, ValueError)
PROBE_MESSAGE = "Reply with the word ok."
# Bob runs through these Builder method modules. Manual editing uses other modules.
BOB_METHOD_PREFIXES = ("builder.ai.", "builder.plugins.bob.")
METHOD_PATH_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
DRAFT_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["title", "sections"],
	"properties": {
		"title": {"type": "string", "maxLength": 200},
		"sections": {
			"type": "array",
			"maxItems": MAX_SECTIONS,
			"items": {
				"type": "object",
				"additionalProperties": False,
				"required": ["heading", "text"],
				"properties": {
					"heading": {"type": "string", "maxLength": 200},
					"text": {"type": "string", "maxLength": MAX_TEXT},
				},
			},
		},
	},
}
INSTRUCTION = (
	"You draft a public web page. Write in the language with BCP 47 tag {language}. "
	"Answer only with JSON that matches the given schema: a page title and short sections, "
	"each with a heading and plain text. Do not write HTML, scripts or links."
)


def slug_of(route):
	"""Return the slug of a "<language>/<slug>" route, or None for another route."""
	language, _sep, slug = (route or "").partition("/")
	return slug if LANGUAGE.fullmatch(language) and SLUG.fullmatch(slug) else None


def language_of(route):
	"""Return the language of a "<language>/<slug>" route, or None for another route.

	The `language` field of a page is free text. It may be empty or hold template code.
	"""
	return route.partition("/")[0] if slug_of(route) else None


def with_language_links(head_html, links, base_url):
	"""Put one `hreflang` link per published version into the page head, in place of older links."""
	kept = HREFLANG_BLOCK.sub("", head_html or "")
	tags = "".join(
		f'<link rel="alternate" hreflang="{html.escape(language)}" href="{html.escape(f"{base_url}/{route}")}">'
		for language, route in links
	)
	return f"{kept}{HREFLANG_START}{tags}{HREFLANG_END}" if tags else kept


class AssistantDisabledError(Exception):
	"""Bob is closed on this site. Only the AI step waits; manual editing goes on."""


class InvalidDraftError(ValueError):
	"""The request or the model answer does not fit the draft schema. No page is written."""


class PublishDeniedError(PermissionError):
	"""Only a human with publish rights may publish a page."""


def walk_blocks(blocks):
	"""Yield every block of a Builder block tree."""
	pending = list(blocks)
	while pending:
		block = pending.pop()
		yield block
		pending.extend(block.get("children") or [])


def _block(element, text=None, children=None):
	block = {"blockId": uuid4().hex[:10], "element": element, "baseStyles": {}, "children": children or []}
	if text is not None:
		block["innerHTML"] = html.escape(text, quote=True)
	return block


def _text(candidate, limit):
	if not isinstance(candidate, str) or not candidate.strip() or len(candidate) > limit:
		raise InvalidDraftError("text")
	return candidate.strip()


def _page_text(candidate, limit):
	"""Text of the model answer for the page. Template code is refused, because HTML escaping keeps it."""
	text = _text(candidate, limit)
	if TEMPLATE_MARKER.search(text):
		raise InvalidDraftError("template code")
	return text


def draft_blocks(answer):
	"""Turn a model answer into Builder blocks. Raise InvalidDraftError if it is outside the schema."""
	if not isinstance(answer, dict) or set(answer) != {"title", "sections"}:
		raise InvalidDraftError("answer")
	sections = answer["sections"]
	if not isinstance(sections, list) or not 0 < len(sections) <= MAX_SECTIONS:
		raise InvalidDraftError("sections")
	title = _page_text(answer["title"], 200)
	children = [_block("h1", title)]
	for section in sections:
		if not isinstance(section, dict) or set(section) != {"heading", "text"}:
			raise InvalidDraftError("section")
		children.append(
			_block(
				"section",
				children=[
					_block("h2", _page_text(section["heading"], 200)),
					_block("p", _page_text(section["text"], MAX_TEXT)),
				],
			)
		)
	root = _block("div", children=children)
	root["blockId"] = "root"
	root["originalElement"] = "body"
	return title, [root]


def is_bob_request(path, form):
	"""Return True if the request runs a Bob method of Builder."""
	methods = [form.get("cmd")] if isinstance(form, dict) else []
	for prefix in METHOD_PATH_PREFIXES:
		if (path or "").startswith(prefix):
			methods.append(path.removeprefix(prefix))
	return any(isinstance(method, str) and method.startswith(BOB_METHOD_PREFIXES) for method in methods)


class BuilderAssistant:
	"""Drafts pages through the gateway, keeps Bob closed without it and publishes after approval.

	pages: Builder Page store (create_draft, get, publish, versions, live_blocks, set_live_blocks,
		set_language_links).
	model: callable(messages, schema) -> gateway answer with "text".
	ledger: gateway usage ledger (count).
	switch: Bob switch of the site (is_enabled, set_enabled).
	history: publish log (append -> id, entries), optional. With it, every release is recorded.
	clock: callable() -> time of a release.
	"""

	def __init__(self, *, pages, model, ledger, switch, history=None, clock=None):
		self.pages = pages
		self.model = model
		self.ledger = ledger
		self.switch = switch
		self.history = history
		self.clock = clock

	def draft_page(self, description, *, language, slug):
		if not isinstance(language, str) or not LANGUAGE.match(language):
			raise InvalidDraftError("language")
		if not isinstance(slug, str) or not SLUG.match(slug):
			raise InvalidDraftError("slug")
		description = _text(description, MAX_DESCRIPTION)
		if not self.switch.is_enabled():
			raise AssistantDisabledError()
		answer = self.model(
			[
				{"role": "system", "content": INSTRUCTION.format(language=language)},
				{"role": "user", "content": description},
			],
			DRAFT_SCHEMA,
		)
		try:
			parsed = json.loads(answer["text"])
		except UNREADABLE_ANSWER:
			raise InvalidDraftError("answer") from None
		title, blocks = draft_blocks(parsed)
		route = f"{language}/{slug}"
		name = self.pages.create_draft(route, title, language, json.dumps(blocks, ensure_ascii=False))
		return {"page": name, "route": route, "language": language, "status": DRAFT}

	def probe_bob(self, bob_call):
		"""Let Bob make one small call. Bob stays on only if the gateway ledger got a new row."""
		before = self.ledger.count()
		try:
			bob_call([{"role": "user", "content": PROBE_MESSAGE}])
		except Exception:
			self.switch.set_enabled(False)
			return {"enabled": False, "ledger_rows": 0, "reason": "call_failed"}
		rows = self.ledger.count() - before
		enabled = rows > 0
		self.switch.set_enabled(enabled)
		reason = "gateway_recorded" if enabled else "not_in_gateway_ledger"
		return {"enabled": enabled, "ledger_rows": rows, "reason": reason}

	def publish(self, page, *, approved_by_human, can_publish, actor=None):
		"""Publish one language page. Works while Bob is closed.

		The answer has the route, the id of this release and the id of the release it replaced.
		"""
		self._require_publisher(page, approved_by_human, can_publish)
		previous = self._keep_live_blocks(page, actor)
		route = self.pages.publish(page)
		version = self._record_release(page, "publish", actor)
		return {"route": route, "version": version, "previous_version": previous}

	def restore(self, page, version, *, approved_by_human, can_publish, actor=None):
		"""Bring the live blocks of an earlier release back. The answer is like the one of `publish`."""
		self._require_publisher(page, approved_by_human, can_publish)
		entries = self.history.entries(page) if self.history is not None else []
		entry = next((row for row in entries if row["id"] == version), None)
		if entry is None:
			raise InvalidDraftError("version")
		previous = self._keep_live_blocks(page, actor)
		route = self.pages.set_live_blocks(page, entry["blocks"])
		restored = self._record_release(page, "restore", actor, restored_from=version)
		return {"route": route, "version": restored, "previous_version": previous}

	def language_links(self, page):
		"""(language, route) of every published version of the page. Drafts stay out."""
		rows = [row for row in self.pages.versions(page) if row["published"]]
		return [(language_of(row["route"]), row["route"]) for row in rows if language_of(row["route"])]

	def _require_publisher(self, page, approved_by_human, can_publish):
		if not approved_by_human or not can_publish or self.pages.get(page) is None:
			raise PublishDeniedError()

	def _keep_live_blocks(self, page, actor):
		"""Return the release id of the blocks that are about to be replaced, or None for an empty page.

		Blocks that differ from the latest release went live outside this service. They get their own
		row, where `actor` is the person whose publish or restore replaces them.
		"""
		if self.history is None:
			return None
		blocks = self.pages.live_blocks(page)
		latest = next(iter(self.history.entries(page)), None)
		if latest is not None and latest["blocks"] == blocks:
			return latest["id"]
		if blocks in EMPTY_BLOCKS:
			return None
		return self._append(page, "snapshot", actor, blocks)

	def _append(self, page, action, actor, blocks, **details):
		entry = {"action": action, "actor": actor, "at": self.clock(), "blocks": blocks}
		return self.history.append(page, {**entry, **details})

	def _record_release(self, page, action, actor, **details):
		if self.history is None:
			return None
		version = self._append(page, action, actor, self.pages.live_blocks(page), **details)
		links = self.language_links(page)
		for language_page in self.pages.versions(page):
			if language_page["published"]:
				self.pages.set_language_links(language_page["name"], links)
		return version
