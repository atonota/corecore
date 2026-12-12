"""One masking dictionary for every path that sends tenant data to a model (G-90, SA-36).

The model gateway masks free text with the value patterns. The AI tools mask record
fields by their field class. Support screens (Rail 6) use the same dictionary.
The module reads no site state, so every caller gets the same deterministic result.
"""

import json
import re
from bisect import bisect_right
from decimal import Decimal, InvalidOperation

REDACTED = "[REDACTED]"

# Turkish IBAN, Turkish phone numbers, ten and eleven digit numbers (VKN, TCKN) and e-mail
# addresses. Card numbers are found separately with the Luhn check.
SENSITIVE = re.compile(
	r"(?i)(?<![\w])(?:TR(?:[ -]?[0-9]){24}|"
	r"(?:\+90[ .-]?|0[ .-]?)?\(?[2-5][0-9]{2}\)?(?:[ .-]?[0-9]){7}|"
	r"[0-9](?:[ -]?[0-9]){9,10})(?![\w])"
	r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}"
)
NUMBER_RUN = re.compile(r"(?<![\w])[0-9](?:[ -]?[0-9])*(?![\w])")

# Field classes. A field holds personal data when its name is in this list, when it is a Phone
# field, or when it is a Data field whose options say it holds an e-mail address or a phone number.
PERSONAL_FIELDNAMES = frozenset(
	{
		# National identity and tax numbers.
		"tckn",
		"tc_kimlik_no",
		"identity_number",
		"national_id",
		"tax_id",
		"vkn",
		"passport_number",
		# Bank accounts and cards.
		"iban",
		"bank_account_no",
		"card_number",
		# Pay.
		"salary",
		"gross_pay",
		"net_pay",
	}
)
PERSONAL_DATA_OPTIONS = frozenset({"Email", "Phone"})


def _is_card_number(text):
	digits = [int(char) for char in text if char.isdigit()]
	checksum = sum(
		(digit * 2 - 9 if digit > 4 else digit * 2) if index % 2 else digit
		for index, digit in enumerate(reversed(digits))
	)
	return 13 <= len(digits) <= 19 and checksum % 10 == 0


def _mask_cards(text):
	# Numbers next to a card can join one run of digit groups. Test every
	# group-aligned span, so a card is found after or before another number.
	spans = []
	for run in NUMBER_RUN.finditer(text):
		group = run.group()
		separators = [separator.start() for separator in re.finditer(r"[ -]", group)]
		starts = [0, *(index + 1 for index in separators)]
		ends = [*separators, len(group)]
		for start in starts:
			# A card has at most 19 digits and 18 separators. Bound the work per start.
			nearby = ends[bisect_right(ends, start) : bisect_right(ends, start + 37)]
			valid = [end for end in nearby if _is_card_number(group[start:end])]
			if valid:
				spans.append((run.start() + start, run.start() + max(valid)))
	parts = []
	cursor = 0
	for start, end in spans:
		if start > cursor:
			parts.extend((text[cursor:start], REDACTED))
		elif not parts or parts[-1] != REDACTED:
			parts.append(REDACTED)
		cursor = max(cursor, end)
	parts.append(text[cursor:])
	return "".join(parts)


def mask_text(text):
	"""Replace every personal value that the patterns find in free text."""
	return SENSITIVE.sub(REDACTED, _mask_cards(text))


def is_personal_field(fieldname, fieldtype=None, options=None):
	"""Whether a field holds personal data by its class, whatever its value looks like."""
	if fieldname in PERSONAL_FIELDNAMES:
		return True
	return fieldtype == "Phone" or (fieldtype == "Data" and options in PERSONAL_DATA_OPTIONS)


def mask_value(raw):
	"""The value of a personal field as a model may see it. An empty value carries no data."""
	if raw is None or raw == "":
		return raw
	return REDACTED


SECRET_NAME = re.compile(
	r"(^|_)(password|passwd|pwd|passphrase|secret|secrets|secretkey|clientsecret|token|accesstoken|key|keys"
	r"|apikey|credential|credentials|authorization|otp|signature|salt|cookie|sid|pem)(_|$)"
)


def is_secret_fieldname(fieldname: str) -> bool:
	return bool(SECRET_NAME.search(fieldname or ""))


def safe_structural_text(text):
	# Identifiers and schema patterns cannot be rewritten. Withhold record-like
	# literals while preserving normal pattern syntax such as [A-Z]{2,4}.
	return mask_text(text) == text and not re.search(r'[\[{]\s*"', text)


def visible_key(fieldname):
	return (
		isinstance(fieldname, str)
		and not fieldname.startswith("_")
		and not is_secret_fieldname(fieldname)
		and safe_structural_text(fieldname)
	)


def _mask_number(number: int | float | Decimal):
	text = str(number)
	if "e" in text.lower():
		decimal_number = Decimal(text)
		if 9 <= decimal_number.adjusted() <= 18:
			text = format(decimal_number, "f")
	return REDACTED if mask_text(text) != text else number


def dump_json(value):
	# The standard encoder only accepts binary floats. Emit decoded decimal
	# numbers directly and let json.dumps handle escaping and other scalars.
	if isinstance(value, Decimal):
		return str(value)
	if isinstance(value, list):
		return "[" + ", ".join(dump_json(member) for member in value) + "]"
	if isinstance(value, dict):
		members = (f"{dump_json(key)}: {dump_json(member)}" for key, member in value.items())
		return "{" + ", ".join(members) + "}"
	return json.dumps(value, ensure_ascii=False, allow_nan=False)


_DECODER = json.JSONDecoder(parse_float=Decimal)
_RECORD_START = re.compile(r"[\[{]")
_BRACKETED_TEXT = re.compile(
	r"\[ *(?:[A-Za-z_]\w*(?: +\w+)*|\w+(?: *[+*/%-] *\w+)+) *\]"
)


def _mask_embedded_records(text):
	parts = []
	cursor = 0
	while match := _RECORD_START.search(text, cursor):
		start = match.start()
		parts.append(mask_text(text[cursor:start]))
		try:
			record, cursor = _DECODER.raw_decode(text, start)
		except json.JSONDecodeError:
			# A closed label or arithmetic expression can be ordinary prompt text.
			# Quotes, delimiters and nested records still fail closed.
			label = _BRACKETED_TEXT.match(text, start)
			if label is None:
				return REDACTED
			parts.append(mask_text(label.group()))
			cursor = label.end()
		else:
			parts.append(dump_json(mask_content(record)))
	parts.append(mask_text(text[cursor:]))
	return "".join(parts)


def mask_content(content, *, personal=False, typed_json=False):
	"""Mask a model-bound literal, including records encoded inside text fields."""
	if personal:
		return mask_value(content)
	if isinstance(content, dict):
		return {
			fieldname: mask_content(member, personal=is_personal_field(fieldname))
			for fieldname, member in content.items()
			if visible_key(fieldname)
		}
	if isinstance(content, (list, tuple)):
		return [mask_content(member) for member in content]
	if isinstance(content, str):
		try:
			if typed_json:
				decoded = _DECODER.decode(content)
				return dump_json(mask_content(decoded))
			return _mask_embedded_records(content)
		except (InvalidOperation, ValueError, RecursionError):
			return REDACTED
	if isinstance(content, (int, float, Decimal)) and not isinstance(content, bool):
		return _mask_number(content)
	return content
