# SPDX-License-Identifier: MIT
"""CC-P394-A: a described screen becomes a Frappe Studio draft, and a human publishes it.

Studio ships inside Frappe. `draft_screen` sends the description to the model gateway. The model
answers with a title and a list of components. The server keeps only registered components and
props, refuses template code and builds Studio blocks from them. The blocks go to `draft_blocks` of an
unpublished Studio Page in the Corecore Studio App. Nothing is published here.

`can_see_page` and `list_condition` keep such a draft to its owner and to users who may publish.
Without a model only the AI step waits.

CC-P394-B: `StudioPublishService` publishes a draft only on a publisher's explicit request. It saves
the roles for the revision produced by Studio `Page.publish`. `can_view_screen` opens the
published screen only to those roles. A page that Studio publishes without this request stays closed.

The module has no Frappe import. The site adapters are in `platform_core.ai.studio_drafts_api`.
"""

import json
import re

STUDIO_APP = "corecore"
PAGE_TABLE = "`tabStudio Page`"
PUBLISH_ROLES = frozenset({"System Manager"})
# Registered Studio components and the only props the model may fill. All props are plain text.
COMPONENTS = {
	"TextBlock": ("text",),
	"Button": ("label",),
	"TextInput": ("label", "placeholder"),
	"Badge": ("label",),
}
MAX_DESCRIPTION = 2000
MAX_COMPONENTS = 30
MAX_TEXT = 500
MAX_ROLES = 20
# Every user, or every visitor, holds these roles. A screen for them is not limited to a role.
OPEN_ROLES = frozenset({"All", "Guest"})
# Studio evaluates {{ ... }} in props, so a model answer must not carry template code.
TEMPLATE_MARKER = re.compile(r"\{[{%#]")


def _runs_as_code(text):
	"""Studio also runs a text that parses as a function (`isFunctionExpression`, then `new Function`).

	An arrow function needs `=>`. Any other function needs the word, a parenthesis and a brace.
	"""
	if TEMPLATE_MARKER.search(text) or "=>" in text:
		return True
	return all(part in text for part in ("function", "(", "{"))


DRAFT_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["title", "components"],
	"properties": {
		"title": {"type": "string", "maxLength": 140},
		"components": {
			"type": "array",
			"maxItems": MAX_COMPONENTS,
			"items": {
				"type": "object",
				"additionalProperties": False,
				"required": ["type", "props"],
				"properties": {
					"type": {"enum": sorted(COMPONENTS)},
					"props": {
						"type": "object",
						"additionalProperties": {"type": "string", "maxLength": MAX_TEXT},
					},
				},
			},
		},
	},
}
INSTRUCTION = (
	"You draft an application screen. Answer only with JSON that matches the given schema: "
	"a screen title and a list of components with plain text props. Do not write code or HTML."
)


class ModelUnavailableError(Exception):
	"""No model is set up. Only the AI step waits; manual work in Studio goes on."""


class ModelRefusedError(Exception):
	"""The model gateway refused or failed the call. No page is written."""


class InvalidDraftError(ValueError):
	"""The request or the model answer does not fit the draft schema. No page is written."""


class PublishRefusedError(Exception):
	"""The caller may not publish, or did not ask for it explicitly. Nothing is saved or published."""


def _text(candidate, limit):
	if not isinstance(candidate, str) or not candidate.strip() or len(candidate) > limit:
		raise InvalidDraftError("text")
	if _runs_as_code(candidate):
		raise InvalidDraftError("template code")
	# Plain text, not HTML: the Studio components print a prop with Vue `{{ }}`, which escapes it.
	return candidate.strip()


def draft_blocks(answer):
	"""Turn a model answer into Studio blocks. Raise InvalidDraftError outside the schema."""
	if not isinstance(answer, dict) or set(answer) != {"title", "components"}:
		raise InvalidDraftError("answer")
	components = answer["components"]
	if not isinstance(components, list) or not 0 < len(components) <= MAX_COMPONENTS:
		raise InvalidDraftError("components")
	children = []
	for index, entry in enumerate(components, start=1):
		if not isinstance(entry, dict) or set(entry) != {"type", "props"}:
			raise InvalidDraftError("component")
		allowed = COMPONENTS.get(entry["type"]) if isinstance(entry["type"], str) else None
		props = entry["props"]
		if allowed is None or not isinstance(props, dict) or not set(props) <= set(allowed):
			raise InvalidDraftError("unregistered component")
		children.append(
			{
				"componentId": f"{entry['type']}-{index}",
				"componentName": entry["type"],
				"componentProps": {key: _text(prop_text, MAX_TEXT) for key, prop_text in props.items()},
				"children": [],
			}
		)
	root = {"componentId": "root", "componentName": "container", "componentProps": {}, "children": children}
	return _text(answer["title"], 140), [root]


def page_title(title, suffix):
	"""The record title of a draft. Studio makes one folder name from it, unique in the whole app.

	The suffix keeps two drafts with the same title apart. Without it Studio refuses the second one
	and names the hidden first one in its message.
	"""
	folder_safe = " ".join(re.sub(r"[/\\]", " ", title).split()) or "Screen"
	return f"{folder_safe[: 139 - len(suffix)].rstrip()} {suffix}"


def can_see_page(page, user, *, roles):
	"""Only publishers and the owner have access without a matching publication grant."""
	if page.get("studio_app") != STUDIO_APP:
		return True
	return user == page.get("owner") or bool(PUBLISH_ROLES & set(roles))


def list_condition(user, *, roles, quote, revisions=()):
	"""Only include explicitly approved revisions alongside the user's own pages."""
	if PUBLISH_ROLES & set(roles):
		return ""
	grants = [
		f"({PAGE_TABLE}.`name` = {quote(name)} and {PAGE_TABLE}.`modified` = {quote(stamp)})"
		for name, stamp in revisions
	]
	allowed = f" or ({PAGE_TABLE}.`published` = 1 and ({' or '.join(grants)}))" if grants else ""
	return (
		f"({PAGE_TABLE}.`studio_app` is null or {PAGE_TABLE}.`studio_app` != {quote(STUDIO_APP)}"
		f" or {PAGE_TABLE}.`owner` = {quote(user)}{allowed})"
	)


def can_view_screen(page, user, *, roles, audience):
	"""Studio view rule for a Corecore screen. `audience` is the saved role list of the page, or None.

	Publishers and the owner keep the preview. Anyone else needs a published page and a saved role.
	"""
	if can_see_page(page, user, roles=roles):
		return True
	return bool(page.get("published")) and bool(set(audience or ()) & set(roles))


class StudioPublishService:
	"""pages: get(name) -> saved fields or None, publish(name). audiences: save(name, roles)."""

	def __init__(self, *, pages, audiences, role_exists):
		self.pages = pages
		self.audiences = audiences
		self.role_exists = role_exists

	def publish_screen(self, name, roles, *, confirm, user_roles):
		if confirm is not True or not PUBLISH_ROLES & set(user_roles):
			raise PublishRefusedError()
		page = self.pages.get(name) if isinstance(name, str) and name else None
		if page is None or page.get("studio_app") != STUDIO_APP:
			raise PublishRefusedError()
		if not isinstance(roles, list) or not 0 < len(roles) <= MAX_ROLES:
			raise InvalidDraftError("roles")
		if not all(isinstance(role, str) and role not in OPEN_ROLES for role in roles):
			raise InvalidDraftError("role")
		audience = sorted(set(roles))
		if not all(self.role_exists(role) for role in audience):
			raise InvalidDraftError("role")
		self.pages.publish(name)
		# An unapproved revision is closed. Bind the grant in this same transaction.
		self.audiences.save(name, audience)
		return {"page": name, "status": "published", "published": 1, "roles": audience}


class StudioDraftService:
	"""pages: Studio Page store (create_draft). model: callable(messages, schema) or None."""

	def __init__(self, *, pages, model):
		self.pages = pages
		self.model = model

	def draft_screen(self, description):
		if not isinstance(description, str) or not description.strip() or len(description) > MAX_DESCRIPTION:
			raise InvalidDraftError("description")
		if self.model is None:
			raise ModelUnavailableError()
		answer = self.model(
			[{"role": "system", "content": INSTRUCTION}, {"role": "user", "content": description.strip()}],
			DRAFT_SCHEMA,
		)
		try:
			parsed = json.loads(answer["text"])
		except (KeyError, TypeError, ValueError):
			raise InvalidDraftError("answer") from None
		title, blocks = draft_blocks(parsed)
		name = self.pages.create_draft(title, json.dumps(blocks, ensure_ascii=False))
		return {"page": name, "status": "draft", "published": 0}
