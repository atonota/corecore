# SPDX-License-Identifier: MIT
"""CC-P278: international domain names and e-mail addresses with IDNA2008.

Python's built-in "idna" codec follows the old IDNA2003 rule. For example it turns "faß.de" into
"fass.de". This module uses the `idna` package instead (BSD-3-Clause). The package follows
IDNA2008 (RFC 5891) with the UTS #46 mapping in non-transitional mode. It comes with `requests`,
which Frappe 16 installs.

- `to_ascii_domain` gives the Punycode form. Store this form.
- `to_unicode_domain` gives the Unicode form. Show this form.
- `parse_email` checks the domain of an address with IDNA. A local part with a letter outside
  ASCII marks the address as needing SMTPUTF8 (RFC 6531).
- `smtp_mail_options` stops a send when the mail server does not offer SMTPUTF8.

This module imports no framework code, so every caller and test can load it.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

import idna

MAX_DOMAIN = 253
MAX_LOCAL_OCTETS = 64
MAX_ADDRESS_OCTETS = 254
SMTPUTF8 = "SMTPUTF8"
# The characters of an RFC 5322 dot-atom. RFC 6531 adds every character outside ASCII.
_ASCII_ATEXT = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+")
_ASCII_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class InvalidDomainError(ValueError):
	"""The text is not a domain name that IDNA2008 accepts."""


class InvalidEmailError(ValueError):
	"""The text is not an e-mail address with a valid local part and domain."""


class SmtpUtf8NotSupportedError(Exception):
	"""The address needs SMTPUTF8 and the mail server does not offer it."""


def to_ascii_domain(text: object) -> str:
	"""The Punycode form in lower case. One trailing dot is dropped. Each label is checked."""
	name = _plain_domain(text)
	try:
		ascii_name = idna.encode(name, uts46=True, transitional=False).decode("ascii")
	except (idna.IDNAError, UnicodeError) as error:
		raise InvalidDomainError(name) from error
	if len(ascii_name) > MAX_DOMAIN or not all(
		_ASCII_LABEL.fullmatch(label) for label in ascii_name.split(".")
	):
		raise InvalidDomainError(name)
	return ascii_name


def to_unicode_domain(text: object) -> str:
	"""The Unicode form for display. The name is checked with the same rule as `to_ascii_domain`."""
	ascii_name = to_ascii_domain(text)
	try:
		return idna.decode(ascii_name, uts46=True)
	except (idna.IDNAError, UnicodeError) as error:
		raise InvalidDomainError(ascii_name) from error


def _plain_domain(text: object) -> str:
	if not isinstance(text, str):
		raise InvalidDomainError(repr(text))
	name = text.strip()
	if name.endswith("."):
		name = name[:-1]
	if not name or any(character.isspace() for character in name):
		raise InvalidDomainError(name)
	return name


@dataclass(frozen=True, slots=True)
class EmailAddress:
	"""An address split into its local part and its Punycode domain."""

	local: str
	domain: str

	@property
	def address(self) -> str:
		"""The form to store and to give to the mail server."""
		return f"{self.local}@{self.domain}"

	@property
	def display(self) -> str:
		"""The form to show to people: the domain in Unicode."""
		return f"{self.local}@{to_unicode_domain(self.domain)}"

	@property
	def smtputf8(self) -> bool:
		"""A local part with a letter outside ASCII can only travel over SMTPUTF8."""
		return not self.local.isascii()


def parse_email(text: object) -> EmailAddress:
	"""Checks an address. The domain needs two labels. Quoted local parts are refused."""
	if not isinstance(text, str):
		raise InvalidEmailError(repr(text))
	address_text = text.strip()
	local, separator, domain = address_text.rpartition("@")
	if not separator or not _valid_local(local):
		raise InvalidEmailError(address_text)
	try:
		ascii_domain = to_ascii_domain(domain)
	except InvalidDomainError as error:
		raise InvalidEmailError(address_text) from error
	if ascii_domain.count(".") < 1:
		raise InvalidEmailError(address_text)
	address = EmailAddress(local, ascii_domain)
	if len(address.address.encode("utf-8")) > MAX_ADDRESS_OCTETS:
		raise InvalidEmailError(address_text)
	return address


def _valid_local(local: str) -> bool:
	if not local or len(local.encode("utf-8")) > MAX_LOCAL_OCTETS:
		return False
	return all(atom and all(_atext(character) for character in atom) for atom in local.split("."))


def _atext(character: str) -> bool:
	if character.isascii():
		return _ASCII_ATEXT.fullmatch(character) is not None
	# Outside ASCII: letters, marks and digits. Spaces, controls and symbols are refused.
	return character.isalnum() or unicodedata.category(character).startswith("M")


def smtp_mail_options(addresses: Iterable[EmailAddress], session) -> list[str]:
	"""The MAIL FROM options for a send. `session` is an smtplib session after EHLO.

	Raises SmtpUtf8NotSupportedError when an address needs SMTPUTF8 and the server does not offer it.
	"""
	if not any(address.smtputf8 for address in addresses):
		return []
	if not session.has_extn(SMTPUTF8.lower()):
		raise SmtpUtf8NotSupportedError(SMTPUTF8)
	return [SMTPUTF8]
