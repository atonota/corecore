# SPDX-License-Identifier: MIT
"""Barcode and payment QR encoders and the label printer contract (CC-P285).

`CodeEncoders` is a registry of encoders. Each encoder turns a payload into the text of one code.
Three encoders are built in:

- `gs1`: adds the GS1 check digit to a GTIN-8, GTIN-12, GTIN-13, GTIN-14 or SSCC number.
- `epc_qr`: the European Payments Council SEPA credit transfer QR text (EPC069-12, version 002).
- `zatca_tlv`: the Saudi e-invoice QR data, tag-length-value fields in Base64 (ZATCA phase 1).

Later providers, for example the Turkish payment QR (TR Karekod) or the Swiss QR-bill, come from
installed and enabled apps. An app names its encoder classes in the `sdk_code_encoders` hook. A
provider cannot replace a kind that is already registered.

`ZplLabelPrinter` draws a label in ZPL. Every label starts with `^CI28`, so the printer reads the
text as UTF-8. Turkish letters such as `ş` and `İ` print correctly. Field text is written with `^FH`
hex escapes, so text can never add printer commands. The ZPL bytes go to a `LabelPrinter` device.
The installing app supplies the real device. This module opens no network connection.

The encoders only build text. They do not reach a bank, a tax office or a payment system.
"""

from __future__ import annotations

import base64
import datetime
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

_KIND = re.compile("[a-z][a-z0-9_]*")
_CLASS_PATH = re.compile(r"[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*\.[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True, slots=True)
class EncodedCode:
	"""Text of one code and the symbol that draws it, for example `ean13` or `qr`."""

	kind: str
	symbology: str
	text: str


class CodeEncoder:
	"""Public interface of an encoder. Subclasses set `kind` and `symbology` and write `encode`."""

	kind: str = ""
	symbology: str = ""

	def encode(self, payload: Mapping) -> str:
		raise NotImplementedError

	def symbology_for(self, text: str) -> str:
		"""The symbol for this text. An encoder with more than one symbol overrides it."""
		return self.symbology


class CodeEncoders:
	"""Encoders by kind. One kind has exactly one encoder."""

	def __init__(self, encoders: Iterable[CodeEncoder] = ()):
		self._encoders: dict[str, CodeEncoder] = {}
		for encoder in encoders:
			self.register(encoder)

	def register(self, encoder: CodeEncoder) -> None:
		if not isinstance(encoder, CodeEncoder):
			raise TypeError(type(encoder).__name__)
		kind, symbology = encoder.kind, encoder.symbology
		if not isinstance(kind, str) or not _KIND.fullmatch(kind):
			raise ValueError("Invalid encoder kind")
		if not isinstance(symbology, str) or not _KIND.fullmatch(symbology):
			raise ValueError("Invalid encoder symbology")
		if kind in self._encoders:
			raise ValueError(f"Encoder already registered: {kind}")
		self._encoders[kind] = encoder

	def kinds(self) -> tuple[str, ...]:
		return tuple(sorted(self._encoders))

	def encode(self, kind: str, payload: Mapping) -> EncodedCode:
		encoder = self._encoders.get(kind) if isinstance(kind, str) else None
		if encoder is None:
			raise LookupError(kind)
		if not isinstance(payload, Mapping):
			raise ValueError("Payload must be a mapping")
		text = encoder.encode(payload)
		if not isinstance(text, str) or not text:
			raise ValueError(f"Encoder returned no text: {kind}")
		symbology = encoder.symbology_for(text)
		if not isinstance(symbology, str) or not _KIND.fullmatch(symbology):
			raise ValueError(f"Encoder returned no symbology: {kind}")
		return EncodedCode(kind, symbology, text)

	@classmethod
	def default(cls) -> CodeEncoders:
		return cls((Gs1Encoder(), EpcQrEncoder(), ZatcaTlvEncoder()))

	@classmethod
	def from_hooks(cls, app_paths: Mapping[str, Iterable[str]], loader: Callable[[str], object]) -> CodeEncoders:
		"""Built-in encoders and the provider classes the apps name. A path must start with its app."""
		encoders = cls.default()
		for app in sorted(app_paths):
			for path in app_paths[app] or ():
				if not isinstance(path, str) or not _CLASS_PATH.fullmatch(path) or not path.startswith(f"{app}."):
					raise PermissionError(path)
				encoder_class = loader(path)
				if not isinstance(encoder_class, type) or not issubclass(encoder_class, CodeEncoder):
					raise PermissionError(path)
				encoders.register(encoder_class())
		return encoders

	@classmethod
	def current(cls) -> CodeEncoders:
		"""Encoders of the current site: built-ins and providers of its installed and enabled apps."""
		import frappe

		from platform_core.sdk import Registry

		app_paths = {app: tuple(frappe.get_hooks("sdk_code_encoders", app_name=app) or ()) for app in Registry.current().apps()}
		return cls.from_hooks(app_paths, frappe.get_attr)


# GS1 ------------------------------------------------------------------------------------------

_GS1_SYMBOLOGY = {8: "ean8", 12: "upca", 13: "ean13", 14: "gtin14", 18: "sscc18"}


def gs1_check_digit(digits: str) -> int:
	"""GS1 modulo-10 check digit. Weights 3 and 1 alternate from the rightmost digit."""
	if not isinstance(digits, str) or not digits.isascii() or not digits.isdigit():
		raise ValueError("GS1 number must hold only digits 0-9")
	total = sum(int(digit) * (3 if position % 2 == 0 else 1) for position, digit in enumerate(reversed(digits)))
	return (10 - total % 10) % 10


class Gs1Encoder(CodeEncoder):
	"""Payload `{"digits": "629104150021"}`. The text is the number with its check digit."""

	kind = "gs1"
	symbology = "gtin"

	def encode(self, payload: Mapping) -> str:
		digits = payload.get("digits")
		check = gs1_check_digit(digits)
		if len(digits) + 1 not in _GS1_SYMBOLOGY:
			raise ValueError("GS1 number has a wrong length")
		return f"{digits}{check}"

	def symbology_for(self, text: str) -> str:
		return _GS1_SYMBOLOGY[len(text)]


# EPC QR -----------------------------------------------------------------------------------------

_BIC = re.compile(r"[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?")
_IBAN = re.compile(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}")
_PURPOSE = re.compile(r"[A-Z0-9]{4}")
_EPC_MAX_BYTES = 331
_EPC_MIN_AMOUNT = Decimal("0.01")
_EPC_MAX_AMOUNT = Decimal("999999999.99")


def _iban(raw: object) -> str:
	if not isinstance(raw, str):
		raise ValueError("IBAN is required")
	iban = raw.replace(" ", "").upper()
	if not iban.isascii() or not _IBAN.fullmatch(iban):
		raise ValueError("IBAN has a wrong form")
	rearranged = iban[4:] + iban[:4]
	if int("".join(str(int(char, 36)) for char in rearranged)) % 97 != 1:
		raise ValueError("IBAN check digits are wrong")
	return iban


def _decimal(raw: object, name: str) -> Decimal:
	if isinstance(raw, bool) or not isinstance(raw, (Decimal, int, str)):
		raise ValueError(f"{name} must be a Decimal, an integer or a text")
	try:
		amount = Decimal(raw)
	except InvalidOperation as error:
		raise ValueError(f"{name} is not a number") from error
	if not amount.is_finite() or amount < 0:
		raise ValueError(f"{name} must be a finite positive number")
	return amount


def _line(raw: object, name: str, limit: int, required: bool = False) -> str:
	if raw is None:
		raw = ""
	if not isinstance(raw, str):
		raise ValueError(f"{name} must be text")
	text = raw.strip()
	if required and not text:
		raise ValueError(f"{name} is required")
	if len(text) > limit or any(ord(char) < 32 or ord(char) == 127 for char in text):
		raise ValueError(f"{name} is too long or holds a control character")
	return text


class EpcQrEncoder(CodeEncoder):
	"""SEPA credit transfer QR text (EPC069-12, version 002, UTF-8).

	Payload keys: `name`, `iban`, `amount` (euro, Decimal) and the optional `bic`, `purpose`,
	`reference` (structured creditor reference), `remittance` (free text) and `information`.
	`reference` and `remittance` cannot be given together.
	"""

	kind = "epc_qr"
	symbology = "qr"

	def encode(self, payload: Mapping) -> str:
		name = _line(payload.get("name"), "Name", 70, required=True)
		iban = _iban(payload.get("iban"))
		bic = _line(payload.get("bic"), "BIC", 11).upper()
		if bic and not _BIC.fullmatch(bic):
			raise ValueError("BIC has a wrong form")
		amount = _decimal(payload.get("amount"), "Amount")
		if amount.as_tuple().exponent < -2 or not _EPC_MIN_AMOUNT <= amount <= _EPC_MAX_AMOUNT:
			raise ValueError("Amount must be between 0.01 and 999999999.99 euro with two decimals")
		purpose = _line(payload.get("purpose"), "Purpose", 4)
		if purpose and not _PURPOSE.fullmatch(purpose):
			raise ValueError("Purpose has a wrong form")
		reference = _line(payload.get("reference"), "Reference", 35)
		remittance = _line(payload.get("remittance"), "Remittance", 140)
		if reference and remittance:
			raise ValueError("Give either a reference or a remittance text")
		information = _line(payload.get("information"), "Information", 70)
		lines = [
			"BCD", "002", "1", "SCT", bic, name, iban, f"EUR{amount.quantize(Decimal('0.01'))}",
			purpose, reference, remittance, information,
		]
		while not lines[-1]:
			lines.pop()
		text = "\n".join(lines)
		if len(text.encode("utf-8")) > _EPC_MAX_BYTES:
			raise ValueError("EPC QR text is longer than 331 bytes")
		return text


# ZATCA TLV ------------------------------------------------------------------------------------

_VAT_NUMBER = re.compile(r"3[0-9]{13}3")


class ZatcaTlvEncoder(CodeEncoder):
	"""Saudi e-invoice QR data in Base64 (ZATCA phase 1, five tag-length-value fields).

	Payload keys: `seller_name`, `vat_number` (15 digits, starts and ends with 3), `timestamp`
	(ISO 8601), `total` (with VAT) and `vat_total`. The totals are Decimal values.
	"""

	kind = "zatca_tlv"
	symbology = "qr"

	def encode(self, payload: Mapping) -> str:
		seller = _line(payload.get("seller_name"), "Seller name", 255, required=True)
		vat_number = payload.get("vat_number")
		if not isinstance(vat_number, str) or not vat_number.isascii() or not _VAT_NUMBER.fullmatch(vat_number):
			raise ValueError("VAT number must have 15 digits and start and end with 3")
		timestamp = _line(payload.get("timestamp"), "Timestamp", 64, required=True)
		try:
			datetime.datetime.fromisoformat(timestamp)
		except ValueError as error:
			raise ValueError("Timestamp must be ISO 8601") from error
		values = (
			seller, vat_number, timestamp,
			format(_decimal(payload.get("total"), "Total"), "f"),
			format(_decimal(payload.get("vat_total"), "VAT total"), "f"),
		)
		raw = bytearray()
		for tag, field_text in enumerate(values, start=1):
			encoded = field_text.encode("utf-8")
			if len(encoded) > 255:
				raise ValueError(f"TLV field {tag} is longer than 255 bytes")
			raw += bytes((tag, len(encoded))) + encoded
		return base64.b64encode(bytes(raw)).decode("ascii")


# Label printer ----------------------------------------------------------------------------------

ZPL_CODE_PAGE = "UTF-8"
_MAX_LABEL_LINES = 20
_MAX_LINE_LENGTH = 200


@dataclass(frozen=True, slots=True)
class Label:
	"""Text lines and an optional code, drawn top to bottom."""

	lines: tuple[str, ...] = ()
	code: EncodedCode | None = None


@dataclass(frozen=True, slots=True)
class PrintJob:
	commands: bytes
	code_page: str


class LabelPrinter:
	"""A label printer device. The installing app supplies the real device and its connection."""

	def send(self, commands: bytes, code_page: str) -> None:
		raise NotImplementedError


@dataclass
class MemoryLabelPrinter(LabelPrinter):
	"""Test device. It keeps every job and never reaches a printer."""

	jobs: list[PrintJob] = field(default_factory=list)

	def send(self, commands: bytes, code_page: str) -> None:
		self.jobs.append(PrintJob(bytes(commands), code_page))


def _zpl_text(text: str) -> str:
	"""Field text for `^FH\\`. Command marks and control characters become hex bytes."""
	out = []
	for char in text:
		if char in "\\^~" or ord(char) < 32 or ord(char) == 127:
			out.append("".join(f"\\{byte:02X}" for byte in char.encode("utf-8")))
		else:
			out.append(char)
	return "".join(out)


class ZplLabelPrinter:
	"""Draws a label in ZPL with the UTF-8 code page (`^CI28`) and sends it to the device."""

	def __init__(self, device: LabelPrinter):
		if not isinstance(device, LabelPrinter):
			raise TypeError(type(device).__name__)
		self._device = device

	def render(self, label: Label) -> str:
		if not isinstance(label, Label) or not isinstance(label.lines, tuple) or len(label.lines) > _MAX_LABEL_LINES:
			raise ValueError("Label must hold at most 20 text lines")
		commands = ["^XA", "^CI28"]
		top = 30
		for line in label.lines:
			if not isinstance(line, str) or len(line) > _MAX_LINE_LENGTH:
				raise ValueError("Label line must be text of at most 200 characters")
			commands.append(f"^FO30,{top}^A0N,30,30^FH\\^FD{_zpl_text(line)}^FS")
			top += 40
		if label.code is not None:
			commands.append(f"^FO30,{top}{_zpl_code(label.code)}")
		commands.append("^XZ")
		return "\n".join(commands) + "\n"

	def print_label(self, label: Label) -> None:
		self._device.send(self.render(label).encode("utf-8"), ZPL_CODE_PAGE)


_ZPL_LINEAR = {"ean13": ("^BEN,100,Y,N", 13), "ean8": ("^B8N,100,Y,N", 8), "upca": ("^BUN,100,Y,N,Y", 12)}


def _zpl_code(code: EncodedCode) -> str:
	if not isinstance(code, EncodedCode):
		raise ValueError("Label code must be an EncodedCode")
	if code.symbology == "qr":
		return f"^BQN,2,5^FH\\^FDMA,{_zpl_text(code.text)}^FS"
	linear = _ZPL_LINEAR.get(code.symbology)
	if linear is None:
		raise ValueError(f"The label printer cannot draw {code.symbology}")
	command, length = linear
	if len(code.text) != length or not code.text.isascii() or not code.text.isdigit():
		raise ValueError(f"{code.symbology} needs {length} digits")
	# The printer adds the check digit itself, so the data leaves it out.
	return f"{command}^FD{code.text[:-1]}^FS"
