"""One masking dictionary for every path that sends tenant data to a model (G-90, SA-36).

The model gateway masks free text with the value patterns. The AI tools mask record
fields by their field class. Support screens (Rail 6) use the same dictionary.
The module reads no site state, so every caller gets the same deterministic result.
"""

import re

REDACTED = "[REDACTED]"

# Turkish IBAN, Turkish phone numbers, ten and eleven digit numbers (VKN, TCKN) and e-mail
# addresses. Card numbers are found separately with the Luhn check.
IBAN = re.compile(r"(?i)(?<![\w])TR(?:[ -]?[0-9]){24}(?![\w])")
SENSITIVE = re.compile(
	r"(?i)(?<![\w])(?:TR(?:[ -]?[0-9]){24}|"
	r"(?:\+90[ .-]?|0[ .-]?)?\(?[2-5][0-9]{2}\)?(?:[ .-]?[0-9]){7}|"
	r"[0-9](?:[ -]?[0-9]){9,10})(?![\w])"
	r"|(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.+[\w-]+)*\.[a-z]{2,}"
)
NUMBER_RUN = re.compile(r"(?<![\w])[0-9]+(?:[ -][0-9]+)*(?![\w])")
LUHN_DOUBLE = (0, 2, 4, 6, 8, 1, 3, 5, 7, 9)
MAESTRO_PREFIXES = frozenset({5018, 5020, 5038, 5893, 6304, 6333, 6759, 6761, 6762, 6763})
CARD_LENGTHS_ALL = (13, 14, 15, 16, 17, 18, 19)
CARD_LENGTHS_16_TO_19 = (16, 17, 18, 19)
DINERS_LENGTHS = (14, 16, 17, 18, 19)
VISA_LENGTHS = (13, 16, 19)
CARD_LENGTH_16 = (16,)
CARD_LENGTH_15 = (15,)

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
	checksum = sum(LUHN_DOUBLE[digit] if index % 2 else digit for index, digit in enumerate(reversed(digits)))
	return 13 <= len(digits) <= 19 and checksum > 0 and checksum % 10 == 0


def _embedded_card_lengths(digits, start):
	first = digits[start]
	two = first * 10 + digits[start + 1]
	three = two * 10 + digits[start + 2]
	four = three * 10 + digits[start + 3]
	if first == 4:
		return VISA_LENGTHS
	if 51 <= two <= 55 or 2221 <= four <= 2720 or four == 9792:
		return CARD_LENGTH_16
	if two in (34, 37):
		return CARD_LENGTH_15
	if 300 <= three <= 305 or four == 3095 or two in (36, 38, 39):
		return DINERS_LENGTHS
	if 3528 <= four <= 3589 or four == 6011 or two in (62, 65) or 644 <= three <= 649:
		return CARD_LENGTHS_16_TO_19
	if four in MAESTRO_PREFIXES:
		return CARD_LENGTHS_ALL
	return ()


def _has_card_grouping(span):
	has_space = " " in span
	has_dash = "-" in span
	if not has_space and not has_dash:
		return True
	if has_space and has_dash:
		return False
	groups = span.split(" " if has_space else "-")
	return (
		len(groups[0]) == 4
		and all(len(part) in (4, 6) for part in groups[1:-1])
		and 3 <= len(groups[-1]) <= 5
	)


def _card_spans(group):
	positions = [index for index, char in enumerate(group) if char.isdigit()]
	count = len(positions)
	if count < 13:
		return []
	digits = [ord(group[index]) - 48 for index in positions]
	even_prefix = [0] * (count + 1)
	odd_prefix = [0] * (count + 1)
	for index, digit in enumerate(digits):
		doubled = LUHN_DOUBLE[digit]
		if index & 1:
			even_prefix[index + 1] = even_prefix[index] + doubled
			odd_prefix[index + 1] = odd_prefix[index] + digit
		else:
			even_prefix[index + 1] = even_prefix[index] + digit
			odd_prefix[index + 1] = odd_prefix[index] + doubled

	spans = []
	group_len = len(group)
	for start_digit in range(count - 12):
		char_start = positions[start_digit]
		left_aligned = char_start == 0 or group[char_start - 1] in " -"
		max_length = min(19, count - start_digit)
		candidates = CARD_LENGTHS_ALL if left_aligned else _embedded_card_lengths(digits, start_digit)
		if not candidates:
			continue
		embedded_candidates = None
		best_end = None
		for length in candidates:
			if length > max_length:
				break
			end_digit = start_digit + length
			checksum = (
				(even_prefix[end_digit] - even_prefix[start_digit])
				if (end_digit & 1)
				else (odd_prefix[end_digit] - odd_prefix[start_digit])
			)
			if checksum <= 0 or checksum % 10 != 0:
				continue
			char_end = positions[end_digit - 1] + 1
			right_aligned = char_end == group_len or group[char_end] in " -"
			if left_aligned and right_aligned:
				best_end = char_end
				continue
			if embedded_candidates is None:
				embedded_candidates = (
					candidates if not left_aligned else _embedded_card_lengths(digits, start_digit)
				)
			if length in embedded_candidates and _has_card_grouping(group[char_start:char_end]):
				best_end = char_end
		if best_end is not None:
			spans.append((char_start, best_end))
	return spans


def _mask_cards(text):
	# Find valid cards both on separator boundaries and inside adjacent digit runs
	# using O(1) parity prefix sums per candidate length.
	spans = []
	for run in NUMBER_RUN.finditer(text):
		offset = run.start()
		for start, end in _card_spans(run.group()):
			spans.append((offset + start, offset + end))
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
	return SENSITIVE.sub(REDACTED, _mask_cards(IBAN.sub(REDACTED, text)))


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
