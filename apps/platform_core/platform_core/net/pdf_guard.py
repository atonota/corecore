# SPDX-License-Identifier: MIT
"""G-51 and G-146: the PDF renderer loads no outside address and no local file.

install() runs before every request and every background job. It changes three Frappe 16
entry points:

- frappe.utils.pdf.get_chrome_pdf checks the document first (Chrome engine).
- frappe.utils.pdf.get_pdf checks the document first (wkhtmltopdf, kept by some Print Formats).
- frappe.utils.pdf_generator.page.read_external_resource reads nothing. Frappe's Chrome page
  hands every outside request to it. On versions using the local reader only, Page.send
  blocks Chrome's network fallback instead.

check_html() refuses a document when an element would load anything other than a site file,
an inline data: source or about:blank. Plain hyperlinks stay allowed: the renderer does not
load them. Site files go through Frappe's own local reader, which checks the file permission.
"""

import functools
import importlib
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

import frappe
from frappe import _

from platform_core.text_direction import with_joined_letters, with_root_direction

MESSAGE = "This document loads a file from an address that is not allowed, so the PDF was not created."
_INLINE_SCHEMES = frozenset({"data", "about"})
_DEFAULT_PORTS = {"http": 80, "https": 443}
# Attributes that make the browser load a resource. srcset and srcdoc are handled on their own.
_SOURCE_ATTRIBUTES = frozenset({"src", "poster", "data", "background", "xlink:href", "lowsrc", "dynsrc"})
# href loads a resource on these elements only. On <a> and <area> it is a plain link.
_LINK_ELEMENTS = frozenset({"a", "area"})
_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_CSS_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})[ \t\r\n\f]?|(.))", re.S)
_CSS_URL = re.compile(r"url\(\s*(?:\"([^\"]*)\"|'([^']*)'|([^)]*))\s*\)", re.I)
_CSS_IMPORT = re.compile(r"@import\s+(?:\"([^\"]*)\"|'([^']*)')", re.I)
_REFRESH_URL = re.compile(r"url\s*=\s*['\"]?([^'\"]*)", re.I)


class PdfSourceError(ValueError):
	"""The document asks the renderer for an address that is not allowed."""

	def __init__(self):
		super().__init__(MESSAGE)


def _origin(url: str) -> tuple[str, str, int]:
	parts = urlsplit(url)
	scheme = parts.scheme.lower()
	return scheme, (parts.hostname or "").lower(), parts.port or _DEFAULT_PORTS.get(scheme, 0)


def _check_address(raw_address: str, origin: tuple[str, str, int]) -> None:
	# Browsers drop tabs and line breaks anywhere, trim spaces and read "\" as "/".
	address = re.sub(r"[\t\n\r]", "", raw_address).strip("\x00 \x0c").replace("\\", "/")
	if not address or address.startswith("#"):
		return
	if address.startswith("//"):
		address = f"{origin[0]}:{address}"
	scheme = _SCHEME.match(address)
	if not scheme:
		return  # A path on the site. A <base> element is checked like any other address.
	name = scheme.group(1).lower()
	if name in _INLINE_SCHEMES:
		return
	if name not in _DEFAULT_PORTS:
		raise PdfSourceError  # file:, ftp:, gopher:, javascript: and the rest
	try:
		parts = urlsplit(address)
		same_site = parts.username is None and parts.password is None and _origin(address) == origin
	except ValueError:  # a broken port or host
		same_site = False
	if not same_site:
		raise PdfSourceError


def _css_unescape(text: str) -> str:
	def replace(match):
		if match.group(1):
			code = int(match.group(1), 16)
			return chr(code) if 0 < code <= 0x10FFFF else "�"
		return match.group(2)

	return _CSS_ESCAPE.sub(replace, text)


def _check_css(text: str, origin: tuple[str, str, int]) -> None:
	text = _css_unescape(text)
	for pattern in (_CSS_URL, _CSS_IMPORT):
		for match in pattern.finditer(text):
			_check_address(next(group for group in match.groups() if group is not None), origin)


class _SourceCheck(HTMLParser):
	def __init__(self, origin: tuple[str, str, int]):
		super().__init__(convert_charrefs=True)
		self.origin = origin
		self.in_style = False

	def handle_starttag(self, tag, attrs):
		self._element(tag, attrs)
		self.in_style = tag == "style"

	def handle_startendtag(self, tag, attrs):
		self._element(tag, attrs)

	def handle_endtag(self, tag):
		if tag == "style":
			self.in_style = False

	def handle_data(self, text):
		if self.in_style:
			_check_css(text, self.origin)

	def _element(self, tag, attrs):
		values = dict(attrs)
		for name, attribute in attrs:
			if attribute is None:
				continue
			if name in _SOURCE_ATTRIBUTES or (name == "href" and tag not in _LINK_ELEMENTS):
				_check_address(attribute, self.origin)
			elif name in ("srcset", "imagesrcset"):
				for candidate in attribute.split(","):
					_check_address((candidate.split() or [""])[0], self.origin)
			elif name == "style":
				_check_css(attribute, self.origin)
			elif name == "srcdoc":
				_check_document(attribute, self.origin)
		if tag == "meta" and (values.get("http-equiv") or "").lower() == "refresh":
			found = _REFRESH_URL.search(values.get("content") or "")
			if found:
				_check_address(found.group(1), self.origin)


def _check_document(html: str, origin: tuple[str, str, int]) -> None:
	parser = _SourceCheck(origin)
	parser.feed(html)
	parser.close()


def check_html(html: str, host_url: str) -> None:
	"""Raise PdfSourceError when the document would load an address outside host_url."""
	_check_document(html or "", _origin(host_url))


def refuse_external_resource(*_args, **_kwargs):
	"""Stands in for page.read_external_resource. None makes Frappe fail the request."""
	return None


def _check_or_throw(html) -> None:
	from frappe.utils.pdf import get_host_url

	try:
		check_html(html if isinstance(html, str) else str(html or ""), get_host_url())
	except PdfSourceError:
		frappe.throw(_(MESSAGE), title=_("PDF not created"))


def _with_print_direction(args: tuple, kwargs: dict, position: int) -> tuple[tuple, dict]:
	"""Write the direction of the print language to the root of the document (CC-P275).

	Frappe sets frappe.local.lang to the print language before it renders the document.
	Arabic letters stay joined, whatever letter spacing the print style sets (CC-P427).
	"""
	in_args = len(args) > position
	html = args[position] if in_args else kwargs.get("html")
	if not isinstance(html, str):
		return args, kwargs
	language = getattr(getattr(frappe, "local", None), "lang", None)
	html = with_joined_letters(with_root_direction(html, language), language)
	if in_args:
		return (*args[:position], html, *args[position + 1 :]), kwargs
	return args, {**kwargs, "html": html}


def _guard_chrome(original):
	@functools.wraps(original)
	def get_chrome_pdf(*args, **kwargs):
		generator = args[4] if len(args) > 4 else kwargs.get("pdf_generator")
		if generator == "chrome":
			_check_or_throw(args[1] if len(args) > 1 else kwargs.get("html"))
		args, kwargs = _with_print_direction(args, kwargs, 1)
		return original(*args, **kwargs)

	get_chrome_pdf.__pdf_guard__ = True
	return get_chrome_pdf


def _guard_wkhtmltopdf(original):
	@functools.wraps(original)
	def get_pdf(*args, **kwargs):
		_check_or_throw(args[0] if args else kwargs.get("html"))
		args, kwargs = _with_print_direction(args, kwargs, 0)
		return original(*args, **kwargs)

	get_pdf.__pdf_guard__ = True
	return get_pdf


def _guard_page_send(original):
	@functools.wraps(original)
	def send(self, method, params=None, return_future=False):
		# In Frappe 16.56 local resources use fulfillRequest. Only the fallback
		# asks Chrome to continue on the network, including redirects and scripts.
		if method == "Fetch.continueRequest":
			method = "Fetch.failRequest"
			params = {"requestId": params["requestId"], "errorReason": "AccessDenied"}
		return original(self, method, params, return_future)

	send.__pdf_guard__ = True
	return send


def install(*_args, **_kwargs):
	"""Replace the Frappe entry points. Safe to call many times (before_request, before_job)."""
	pdf = importlib.import_module("frappe.utils.pdf")
	page = importlib.import_module("frappe.utils.pdf_generator.page")
	entry_points = ((pdf, "get_chrome_pdf"), (pdf, "get_pdf"))
	external = callable(getattr(page, "read_external_resource", None))
	if not external:
		page_class = getattr(page, "Page", None)
		if not (
			callable(getattr(page_class, "intercept_request_for_local_resources", None))
			and callable(getattr(page_class, "send", None))
			and callable(getattr(page, "read_local_resource", None))
		):
			raise RuntimeError("G-51 PDF guard cannot intercept renderer requests")
		if not getattr(page_class.send, "__pdf_guard__", False):
			page_class.send = _guard_page_send(page_class.send)
	# A Frappe upgrade may rename an entry point. Then the path would stay open, so stop here.
	for module, name in entry_points:
		if not callable(getattr(module, name, None)):
			raise RuntimeError(f"G-51 PDF guard cannot find {module.__name__}.{name}")
	if not getattr(pdf.get_chrome_pdf, "__pdf_guard__", False):
		pdf.get_chrome_pdf = _guard_chrome(pdf.get_chrome_pdf)
	if not getattr(pdf.get_pdf, "__pdf_guard__", False):
		pdf.get_pdf = _guard_wkhtmltopdf(pdf.get_pdf)
	if external:
		page.read_external_resource = refuse_external_resource
