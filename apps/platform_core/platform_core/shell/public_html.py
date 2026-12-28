# SPDX-License-Identifier: MIT
"""One allowlist sanitizer for page HTML that leaves the shell (public pages and signed previews).

`nh3` parses the markup like a browser does and writes only allowed tags and attributes. Frappe 16
ships it and uses it in `frappe.utils.html_utils.sanitize_html`. That function is not used here,
because its list keeps forms, inline SVG and any address scheme that a rich text field may need.

Every address attribute goes through `safe_link`. It keeps `https:`, `mailto:`, `tel:` and relative
addresses, and drops addresses that point to a private file.
"""

from __future__ import annotations

import posixpath
import re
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
PRIVATE_FILE_REFERENCE = re.compile(r"/?private/files/[^\s\"'<>)*]*", re.IGNORECASE)
MAX_DECODE_ROUNDS = 5


def points_to_private_file(address: str) -> bool:
	"""Return True when `address` reaches `/private/`, also through encoding, `..` or a query."""
	decoded = address
	for _round in range(MAX_DECODE_ROUNDS):
		previous, decoded = decoded, unquote(decoded)
		if decoded == previous:
			break
	else:
		return True
	path = posixpath.normpath(re.split(r"[?#]", decoded, maxsplit=1)[0]).lower()
	collapsed = re.sub(r"/(?:\.?/)+", "/", decoded.lower())
	return path.lstrip("/").startswith("private/") or "private/files" in path or "private/files" in collapsed


def has_script_scheme(text: str) -> bool:
	"""Return True for `javascript:`, `vbscript:` and `data:`, also with the spaces browsers ignore."""
	return CONTROL_OR_SPACE.sub("", text).lower().startswith(SCRIPT_SCHEMES)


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
	return PRIVATE_FILE_REFERENCE.sub("", cleaned).strip()


def sanitize_public_text(raw_text: str) -> str:
	"""Sanitize text that may carry markup. Text without a tag keeps characters such as `<` and `&`."""
	if MARKUP_START.search(raw_text):
		return sanitize_public_html(raw_text)
	return PRIVATE_FILE_REFERENCE.sub("", raw_text)
