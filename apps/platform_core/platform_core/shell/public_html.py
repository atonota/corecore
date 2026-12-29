# SPDX-License-Identifier: MIT
"""One allowlist sanitizer for page HTML that leaves the shell (public pages and signed previews).

`nh3` parses the markup like a browser does and writes only allowed tags and attributes. Frappe 16
ships it and uses it in `frappe.utils.html_utils.sanitize_html`. That function is not used here,
because its list keeps forms, inline SVG and any address scheme that a rich text field may need.

Every address attribute goes through `safe_link`. It keeps `https:`, `mailto:`, `tel:` and relative
addresses, and drops addresses that point to a private file.
"""

from __future__ import annotations

import html
import posixpath
import re
from collections.abc import Callable
from urllib.parse import unquote, urlsplit

import nh3

ALLOWED_TAGS = frozenset(
	{
		"a", "abbr", "address", "article", "aside", "audio", "b", "blockquote", "br", "caption", "cite", "code",
		"col", "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt", "em", "figcaption", "figure", "footer",
		"h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "i", "img", "ins", "kbd", "li", "main", "mark", "nav",
		"ol", "p", "pre", "q", "s", "samp", "section", "small", "source", "span", "strong", "sub", "summary", "sup",
		"table", "tbody", "td", "tfoot", "th", "thead", "time", "tr", "u", "ul", "var", "video",
	}
)
# The text inside these elements is not page content, so it goes away together with the element.
DROPPED_WITH_CONTENT = frozenset(
	{
		"embed", "iframe", "math", "noembed", "noframes", "noscript", "object", "plaintext", "script", "select",
		"style", "svg", "template", "textarea", "title", "xmp",
	}
)
MEDIA_ATTRIBUTES = frozenset({"controls", "loop", "muted", "preload", "src"})
CELL_ATTRIBUTES = frozenset({"colspan", "headers", "rowspan", "scope"})
ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
	"*": {"class", "dir", "id", "lang", "role", "style", "title"},
	"a": {"href", "hreflang", "target"},
	"audio": set(MEDIA_ATTRIBUTES),
	"blockquote": {"cite"},
	"col": {"span"},
	"colgroup": {"span"},
	"del": {"cite", "datetime"},
	"details": {"open"},
	"img": {"alt", "height", "loading", "src", "width"},
	"ins": {"cite", "datetime"},
	"li": {"value"},
	"ol": {"reversed", "start", "type"},
	"q": {"cite"},
	"source": {"src", "type"},
	"td": set(CELL_ATTRIBUTES),
	"th": set(CELL_ATTRIBUTES),
	"time": {"datetime"},
	"video": {*MEDIA_ATTRIBUTES, "height", "poster", "width"},
}
ADDRESS_ATTRIBUTES = frozenset({"cite", "href", "poster", "src"})
# None of these properties loads an address, so an inline style cannot start a request.
ALLOWED_STYLE_PROPERTIES = frozenset(
	{
		"background-color", "color", "font-size", "font-style", "font-weight", "height", "line-height", "margin",
		"margin-bottom", "margin-left", "margin-right", "margin-top", "max-width", "padding", "padding-bottom",
		"padding-left", "padding-right", "padding-top", "text-align", "text-decoration", "vertical-align", "width",
	}
)
UNSAFE_STYLE_TEXT = re.compile(r"\\|/\*|url|image|expression|javascript|data:", re.IGNORECASE)

LINK_SCHEMES = frozenset({"https", "mailto", "tel"})
SCHEME_PREFIX = re.compile(r"[^/?#]*:")
MARKUP_START = re.compile(r"<[a-zA-Z/!?]")
CONTROL_OR_SPACE = re.compile(r"[\x00-\x20\x7f]")
SCRIPT_SCHEMES = ("javascript:", "vbscript:", "data:")
TEXT_TOKEN = re.compile(r"[^\s\"'<>()]+")
PRIVATE_OR_ENCODED = re.compile(r"private|[%&\\]", re.IGNORECASE)
MAX_DECODE_ROUNDS = 5

WORD_BREAK = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
LINK_NAMES = frozenset({"href", "link", "src", "uri", "url"})
STYLE_NAMES = frozenset({"background", "css", "style", "styles"})
# A whole value that starts like an absolute address is one, whatever its name is.
ABSOLUTE_ADDRESS = re.compile(r"[a-z][a-z0-9+.-]*:[/\\]{2}\S*|[/\\]{2}\S.*", re.IGNORECASE | re.DOTALL)
SITE_FILE = re.compile(r"/[^\s\"'()<>;\\/][^\s\"'()<>;\\]*")
# CSS allows no space before the bracket, so "site URL (example)" and "URL(s)" are ordinary text.
STYLE_REQUEST = re.compile(r"\burl\((?!s\))|\b(?:image-set|expression)\(|@import", re.IGNORECASE)
# A Jinja comment needs its end: minified CSS such as `print{#nav{...}}` also has `{#`.
TEMPLATE_CODE = re.compile(r"\{\{|\{%|\{#.*?#\}|<!-- jinja -->", re.DOTALL)
ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z][a-z0-9]*);", re.IGNORECASE)


def _decode(text: str, step: Callable[[str], str]) -> str | None:
	"""Repeat `step` until the text stays the same. Return None when it never settles."""
	for _attempt in range(MAX_DECODE_ROUNDS):
		previous, text = text, step(text)
		if text == previous:
			return text
	return None


def _decode_address(address: str) -> str | None:
	decoded = _decode(address, lambda text: unquote(html.unescape(text)))
	return None if decoded is None else decoded.replace("\\", "/").lower()


def _names_private_file(decoded: str) -> bool:
	path = posixpath.normpath(re.split(r"[?#]", decoded, maxsplit=1)[0])
	return "private/files" in path or "private/files" in re.sub(r"/(?:\.?/)+", "/", decoded)


def points_to_private_file(address: str) -> bool:
	"""Return True when `address` reaches `/private/`, also through encoding, `..` or a query."""
	decoded = _decode_address(address)
	if decoded is None:
		return True
	path = posixpath.normpath(re.split(r"[?#]", decoded, maxsplit=1)[0])
	return path.lstrip("/").startswith("private/") or _names_private_file(decoded)


def _drop_private_files(text: str) -> str:
	"""Remove every word of `text` that names a private file, also an encoded one."""

	def keep(token: re.Match[str]) -> str:
		if not PRIVATE_OR_ENCODED.search(token[0]):
			return token[0]
		decoded = _decode_address(token[0])
		return "" if decoded is None or _names_private_file(decoded) else token[0]

	return TEXT_TOKEN.sub(keep, text)


def has_script_scheme(text: str) -> bool:
	"""Return True for `javascript:`, `vbscript:` and `data:`, also encoded or with ignored spaces."""
	decoded = _decode(text, html.unescape)
	return decoded is None or CONTROL_OR_SPACE.sub("", decoded).lower().startswith(SCRIPT_SCHEMES)


def snake_name(name: str) -> str:
	"""Return a camelCase or kebab-case property name as snake_case."""
	return WORD_BREAK.sub("_", name).replace("-", "_").lower().replace("src_set", "srcset")


def is_safe_named_value(name: str, text: str) -> bool:
	"""Check a block property or `data-*` value that a client may use as an address or a style."""
	decoded = _decode(text, html.unescape)
	address = _decode_address(text)
	if decoded is None or address is None or has_script_scheme(decoded) or _names_private_file(address):
		return False
	# "Private/public cloud" is a title. A value that starts like a path is an address.
	if address.lstrip().startswith(("/", ".")) and points_to_private_file(decoded):
		return False
	last_word = snake_name(name).rsplit("_", 1)[-1]
	if STYLE_REQUEST.search(decoded):
		return False
	if last_word in STYLE_NAMES and UNSAFE_STYLE_TEXT.search(decoded) and not SITE_FILE.fullmatch(decoded):
		return False
	if last_word == "srcset":
		return all(safe_link(candidate.split()[0]) is not None for candidate in decoded.split(",") if candidate.strip())
	if last_word in LINK_NAMES or ABSOLUTE_ADDRESS.fullmatch(decoded.strip()):
		return safe_link(decoded) is not None
	return True


def holds_template_code(text: str) -> bool:
	"""Return True when `text` has a marker of Jinja source code."""
	return bool(TEMPLATE_CODE.search(text))


def safe_link(raw_address: str) -> str | None:
	"""Return an `https:`, `mailto:`, `tel:` or relative address, otherwise None."""
	address = raw_address.strip()
	if re.search(r"[\x00-\x1f\x7f\\]", address) or address.startswith("//") or points_to_private_file(address):
		return None
	if not SCHEME_PREFIX.match(address):
		return address
	try:
		parsed = urlsplit(address)
	except ValueError:
		return None
	if parsed.scheme not in LINK_SCHEMES:
		return None
	if parsed.scheme == "https" and (not parsed.netloc or "@" in parsed.netloc):
		return None
	return address


def sanitize_public_url(raw_address: object) -> str | None:
	"""Return `raw_address` only when it is a safe site-relative public path or `https://` URL."""
	if not isinstance(raw_address, str):
		return None
	candidate = raw_address.strip()
	lowered = candidate.lower()
	if not candidate or ".." in candidate or any(encoded in lowered for encoded in ("%2e", "%2f", "%5c")):
		return None
	link = safe_link(candidate)
	return link if link and lowered.startswith(("/", "https://")) else None


def _filter_attribute(_tag: str, attribute: str, content: str) -> str | None:
	if attribute in ADDRESS_ATTRIBUTES:
		return safe_link(content)
	if attribute == "style" and UNSAFE_STYLE_TEXT.search(content):
		return None
	if attribute.startswith("data-") and not is_safe_named_value(attribute.removeprefix("data-"), content):
		return None
	return content


def sanitize_public_html(raw_html: object) -> str:
	"""Return `raw_html` with only allowed tags, attributes and addresses, and no private file path."""
	if not isinstance(raw_html, str) or not raw_html.strip():
		return ""
	cleaned = nh3.clean(
		raw_html,
		tags=set(ALLOWED_TAGS),
		clean_content_tags=set(DROPPED_WITH_CONTENT),
		attributes=ALLOWED_ATTRIBUTES,
		generic_attribute_prefixes={"aria-", "data-"},
		attribute_filter=_filter_attribute,
		filter_style_properties=set(ALLOWED_STYLE_PROPERTIES),
		url_schemes=set(LINK_SCHEMES),
		strip_comments=True,
	)
	return _drop_private_files(cleaned).strip()


def sanitize_public_text(raw_text: str) -> str:
	"""Sanitize text that may carry markup. Text without a tag keeps characters such as `<` and `&`."""
	if MARKUP_START.search(raw_text):
		return sanitize_public_html(raw_text)
	return _drop_private_files(raw_text)


def _strip_markup(text: str) -> str:
	# Only entities that end with `;`: `Terms&notices` is a title and has no entity.
	decoded = ENTITY.sub(lambda entity: html.unescape(entity[0]), text)
	if not MARKUP_START.search(decoded):
		return decoded
	return html.unescape(nh3.clean(decoded, tags=set(), clean_content_tags={"script", "style"}))


def plain_public_text(raw_text: object) -> str:
	"""Return a title or a description as plain text: no tag, also no encoded one, and no private file."""
	if not isinstance(raw_text, str):
		return ""
	return _drop_private_files(_decode(raw_text, _strip_markup) or "").strip()
