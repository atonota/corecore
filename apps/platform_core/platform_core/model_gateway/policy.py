"""Validate model input and apply the tenant's outbound data policy."""

import binascii
import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import frappe

from platform_core.privacy.masking import mask_text

MAX_BYTES = 256 * 1024
MAX_OUTPUT = 16_384
MANAGERS = {"PLT AI Manager", "System Manager"}
ROLES = {"user", "assistant", "system"}
# Tools per request. The Responses endpoint raises it for Flow's assistant (CC-P372).
MAX_TOOLS = 12
TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}\Z")
# Message content is text, or a list of text and image parts (CC-145).
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
# A user may send recorded speech as inline audio (CC-P321).
AUDIO_TYPES = frozenset({"audio/wav", "audio/mpeg", "audio/ogg", "audio/webm", "audio/flac", "audio/mp4"})
# A speech locale is a language and a region, such as de-CH or ar-SA (BCP 47).
SPEECH_LOCALE = re.compile(r"([A-Za-z]{2,3})-([A-Za-z]{2}|[0-9]{3})\Z")
MAX_PARTS = 16
BASE64 = re.compile(r"[A-Za-z0-9+/]+={0,2}\Z")
TASKS = frozenset({"completion", "translation"})
# Set by the Responses key hook after Frappe checked a bearer key pair (CC-P372).
BEARER_KEY_FLAG = "model_responses_bearer"


def _mask_metadata(value):
	if isinstance(value, dict):
		if any(not isinstance(key, str) or mask_text(key) != key for key in value):
			raise Denied(403, "data_policy_denied")
		return {key: _mask_metadata(entry) for key, entry in value.items()}
	if isinstance(value, list):
		return [_mask_metadata(entry) for entry in value]
	if isinstance(value, str):
		return mask_text(value)
	if type(value) in (int, float):
		text = format(value, "f") if type(value) is float else str(value)
		if mask_text(text) != text:
			raise Denied(403, "data_policy_denied")
	return value


def _base64(encoded):
	if not (isinstance(encoded, str) and encoded and len(encoded) % 4 == 0 and BASE64.fullmatch(encoded)):
		return False
	try:
		binascii.a2b_base64(encoded, strict_mode=True)
	except binascii.Error:
		return False
	return True


def _valid_part(part, role):
	if not isinstance(part, dict):
		return False
	if part.get("type") == "text":
		return set(part) == {"type", "text"} and isinstance(part["text"], str)
	if part.get("type") == "image":
		# Only the user sends an image. An image is inline data, never a URL to fetch.
		return (
			role == "user"
			and set(part) == {"type", "media_type", "data"}
			and part["media_type"] in IMAGE_TYPES
			and _base64(part["data"])
		)
	if part.get("type") == "audio":
		# Only the user sends audio. Audio is inline data, never a URL to fetch.
		return (
			role == "user"
			and set(part) == {"type", "media_type", "data"}
			and part["media_type"] in AUDIO_TYPES
			and _base64(part["data"])
		)
	return False


def _valid_content(content, role):
	if isinstance(content, str):
		return True
	return (
		role != "system"
		and isinstance(content, list)
		and 1 <= len(content) <= MAX_PARTS
		and all(_valid_part(part, role) for part in content)
	)


def _has_part(messages, kind):
	if not isinstance(messages, list):
		return False
	return any(
		isinstance(message, dict)
		and isinstance(message.get("content"), list)
		and any(isinstance(part, dict) and part.get("type") == kind for part in message["content"])
		for message in messages
	)


def has_image(messages):
	"""Return True when a message carries an image part."""
	return _has_part(messages, "image")


def has_audio(messages):
	"""Return True when a message carries an audio part (CC-P321)."""
	return _has_part(messages, "audio")


def canonical_locale(locale_text):
	"""Return the canonical spelling of a speech locale, such as de-CH, or None if it is wrong."""
	if not isinstance(locale_text, str):
		return None
	match = SPEECH_LOCALE.fullmatch(locale_text)
	if not match:
		return None
	return match.group(1).lower() + "-" + match.group(2).upper()


def _masked_content(content):
	if isinstance(content, str):
		return mask_text(content)
	return [{**part, "text": mask_text(part["text"])} for part in content]


class Denied(Exception):
	def __init__(self, status, code, *, retry_after=None):
		super().__init__(code)
		self.status = status
		self.code = code
		# Seconds until a provider may answer again. None when no wait is known (CC-147).
		self.retry_after = retry_after


@dataclass(frozen=True)
class Request:
	messages: list
	tools: list
	schema: dict | None
	limit: int
	task: str = "completion"
	# The language and region of the speech, such as de-CH (CC-P321).
	speech_locale: str | None = None
	# True when the caller wants the answer as speech too.
	audio_output: bool = False

	def masked(self):
		# Masking works on text only. An image or a sound cannot be masked, so it never leaves masked.
		if has_image(self.messages) or has_audio(self.messages):
			raise Denied(403, "data_policy_denied")
		return Request(
			[{**message, "content": _masked_content(message["content"])} for message in self.messages],
			_mask_metadata(self.tools),
			_mask_metadata(self.schema),
			self.limit,
			task=self.task,
			speech_locale=self.speech_locale,
			audio_output=self.audio_output,
		)


def parse(
	messages,
	tools,
	schema,
	limit,
	*,
	task="completion",
	speech_locale=None,
	audio_output=False,
	max_tools=MAX_TOOLS,
):
	tools = [] if tools is None else tools
	locale = None if speech_locale is None else canonical_locale(speech_locale)
	if not (
		isinstance(task, str)
		and task in TASKS
		and type(audio_output) is bool
		and (speech_locale is None or locale is not None)
		and type(limit) is int
		and 1 <= limit <= MAX_OUTPUT
		and isinstance(messages, list)
		and 1 <= len(messages) <= 128
		and isinstance(tools, list)
		and len(tools) <= max_tools
		and (schema is None or isinstance(schema, dict))
	):
		raise Denied(400, "invalid_request")
	for message in messages:
		if (
			not isinstance(message, dict)
			or set(message) != {"role", "content"}
			or not isinstance(message["role"], str)
			or message["role"] not in ROLES
			or not _valid_content(message["content"], message["role"])
		):
			raise Denied(400, "invalid_request")
	for tool in tools:
		if (
			not isinstance(tool, dict)
			or set(tool) - {"name", "description", "parameters"}
			or not isinstance(tool.get("name"), str)
			or not TOOL_NAME.fullmatch(tool["name"])
			or not isinstance(tool.get("description", ""), str)
			or not isinstance(tool.get("parameters"), dict)
		):
			raise Denied(400, "invalid_request")
	try:
		body = json.dumps([messages, tools, schema], allow_nan=False, ensure_ascii=False).encode()
	except (TypeError, ValueError, RecursionError):
		raise Denied(400, "invalid_request") from None
	if len(body) > MAX_BYTES:
		raise Denied(400, "invalid_request")
	# A speech locale describes audio. Without any audio it has nothing to describe.
	if locale is not None and not (audio_output or has_audio(messages)):
		raise Denied(400, "invalid_request")
	return Request(messages, tools, schema, limit, task=task, speech_locale=locale, audio_output=audio_output)


def require_user(*, managers_only=False):
	user = frappe.session.user
	if user in (None, "", "Guest") or not frappe.db.get_value("User", user, "enabled"):
		raise Denied(401, "authentication_required")
	if managers_only and MANAGERS.isdisjoint(frappe.get_roles()):
		raise frappe.PermissionError


def require_session(*, allow_api_key=False, allow_bearer_key=False):
	"""Require a real cookie session at the HTTP boundary.

	allow_bearer_key also accepts a Frappe user key that the Responses hook checked (CC-P372).
	"""
	require_user()
	request = getattr(frappe.local, "request", None)
	sid = request.cookies.get("sid") if request is not None else None
	auth = frappe.get_request_header("Authorization") or ""
	if sid and sid != "Guest" and sid == frappe.session.sid and not auth:
		return
	schemes = {"token", "basic"}
	if allow_bearer_key and (getattr(frappe.local, "flags", None) or {}).get(BEARER_KEY_FLAG):
		schemes = schemes | {"bearer"}
	if (
		(allow_api_key or allow_bearer_key)
		and sid in (None, "", "Guest")
		and auth.partition(" ")[0].lower() in schemes
		and frappe.session.sid == frappe.session.user
		and not frappe.get_request_header("Frappe-Authorization-Source")
	):
		return
	raise Denied(401, "authentication_required")


def require_route(route):
	roles = set(frappe.get_roles())
	if not route.enabled or (MANAGERS.isdisjoint(roles) and route.required_role not in roles):
		raise frappe.PermissionError


def connection_policy(base, oauth_url):
	"""Return the connection kind and the separate model and OAuth IP pins."""
	endpoints = frappe.conf.get("model_gateway_endpoints") or {}
	if not isinstance(endpoints, dict):
		raise Denied(503, "endpoint_unavailable")

	def entry(url):
		if not isinstance(url, str):
			raise Denied(503, "endpoint_unavailable")
		try:
			scheme = urlsplit(url).scheme
		except ValueError:
			raise Denied(503, "endpoint_unavailable") from None
		setting = endpoints.get(url)
		if setting == "external" or (isinstance(setting, dict) and setting.get("kind") == "external"):
			if scheme == "https":
				return "external", ()
		elif isinstance(setting, dict) and setting.get("kind") == "local":
			addresses = setting.get("addresses")
			if (
				isinstance(addresses, list)
				and addresses
				and all(isinstance(address, str) for address in addresses)
				and scheme in {"http", "https"}
			):
				return "local", tuple(addresses)
		raise Denied(503, "endpoint_unavailable")

	kind, addresses = entry(base)
	if not oauth_url:
		return kind, addresses, ()
	oauth_kind, oauth_addresses = entry(oauth_url)
	if oauth_kind != kind:
		raise Denied(503, "endpoint_unavailable")
	return kind, addresses, oauth_addresses


def outbound(base, oauth_url, route, request):
	"""Use deployment-approved destinations and mask all external requests."""
	kind = connection_policy(base, oauth_url)[0]
	if kind == "local":
		return request
	if route is not None and route.data_policy != "masked":
		raise Denied(403, "data_policy_denied")
	return request.masked()
