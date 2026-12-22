"""One masking dictionary for every path that sends tenant data to a model (G-90, SA-36).

The model gateway masks free text with the value patterns. The AI tools mask record
fields by their field class. Support screens (Rail 6) use the same dictionary.
The module reads no site state, so every caller gets the same deterministic result.
"""

import re
from bisect import bisect_right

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
