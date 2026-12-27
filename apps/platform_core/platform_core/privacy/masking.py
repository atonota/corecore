"""One masking dictionary for every path that sends tenant data to a model (G-90, SA-36).

The model gateway masks free text with the value patterns. The AI tools mask record
fields by their field class. Support screens (Rail 6) use the same dictionary.
The module reads no site state, so every caller gets the same deterministic result.
"""

import re
from dataclasses import dataclass

REDACTED = "[REDACTED]"
TURKISH_I_CHARS = frozenset("iI\u0131\u0130")
MAX_CODE_NAMES = 500
MAX_CODE_NAME_LENGTH = 200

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


def normalize_code_names(entries) -> tuple[str, ...]:
	"""Validate and deduplicate a list or tuple of secret code names, longest first."""
	if entries in (None, ()):
		return ()
	if not isinstance(entries, (list, tuple)) or len(entries) > MAX_CODE_NAMES:
		raise ValueError("Secret code names must be a list of strings within bounds.")
	cleaned_names = []
	seen_keys = set()
	for raw_entry in entries:
		if not isinstance(raw_entry, str):
			raise ValueError("Each secret code name must be text.")
		collapsed = " ".join(raw_entry.split())
		if not collapsed or len(collapsed) > MAX_CODE_NAME_LENGTH:
			raise ValueError("Each secret code name must be non-empty text within bounds.")
		fold_key = collapsed.replace("\u0130", "i").replace("I", "i").replace("\u0131", "i").casefold()
		if fold_key not in seen_keys:
			seen_keys.add(fold_key)
			cleaned_names.append(collapsed)
	cleaned_names.sort(key=len, reverse=True)
	return tuple(cleaned_names)


def _code_name_regex(code_name: str) -> re.Pattern[str]:
	word_patterns = []
	for word in code_name.split(" "):
		character_parts = [
			"[iI\u0131\u0130]" if character in TURKISH_I_CHARS else re.escape(character)
			for character in word
		]
		word_patterns.append("".join(character_parts))
	joined_pattern = r"\s+".join(word_patterns)
	leading = r"(?<!\w)" if (code_name[0].isalnum() or code_name[0] == "_") else ""
	trailing = r"(?!\w)" if (code_name[-1].isalnum() or code_name[-1] == "_") else ""
	return re.compile(f"{leading}{joined_pattern}{trailing}", re.IGNORECASE)


def _claim_spans(working: list[str], spans: list[tuple[int, int]], candidate_spans) -> None:
	for span_start, span_end in candidate_spans:
		if span_start >= span_end:
			continue
		if any(char == "#" for char in working[span_start:span_end]):
			continue
		spans.append((span_start, span_end))
		for position in range(span_start, span_end):
			working[position] = "#"


def _sensitive_and_code_name_spans(
	text: str, code_name_patterns: tuple[re.Pattern[str], ...]
) -> list[tuple[int, int]]:
	working = list(text)
	claimed_spans: list[tuple[int, int]] = []
	for pattern in code_name_patterns:
		snapshot = "".join(working)
		_claim_spans(
			working,
			claimed_spans,
			((found.start(), found.end()) for found in pattern.finditer(snapshot)),
		)
	snapshot = "".join(working)
	_claim_spans(
		working,
		claimed_spans,
		((found.start(), found.end()) for found in IBAN.finditer(snapshot)),
	)
	snapshot = "".join(working)
	card_matches = []
	for number_match in NUMBER_RUN.finditer(snapshot):
		offset = number_match.start()
		for rel_start, rel_end in _card_spans(number_match.group()):
			card_matches.append((offset + rel_start, offset + rel_end))
	_claim_spans(working, claimed_spans, card_matches)
	snapshot = "".join(working)
	_claim_spans(
		working,
		claimed_spans,
		((found.start(), found.end()) for found in SENSITIVE.finditer(snapshot)),
	)
	claimed_spans.sort(key=lambda pair: pair[0])
	return claimed_spans


@dataclass(frozen=True, slots=True)
class MaskedPayload:
	"""Reversibly masked text and its ordered placeholder restoration table."""

	masked_text: str
	replacements: tuple[tuple[str, str], ...] = ()

	def unmask(self, translated_text: str) -> str:
		"""Restore every generated mask placeholder in translated_text in one pass."""
		if not isinstance(translated_text, str):
			raise TypeError("translated_text must be a string.")
		if not self.replacements:
			return translated_text
		lookup = dict(self.replacements)
		alternation = re.compile("|".join(re.escape(marker) for marker, _original in self.replacements))
		return alternation.sub(lambda found: lookup[found.group(0)], translated_text)


class ReversibleTextMasker:
	"""Mask personal values and configured secret code names with reversible placeholders."""

	def __init__(self, code_names: tuple[str, ...] | list[str] = ()) -> None:
		self._code_names = normalize_code_names(code_names)
		self._patterns = tuple(_code_name_regex(code_name) for code_name in self._code_names)

	@property
	def code_names(self) -> tuple[str, ...]:
		return self._code_names

	def mask(self, text: str) -> MaskedPayload:
		if not isinstance(text, str):
			raise TypeError("text must be a string.")
		spans = _sensitive_and_code_name_spans(text, self._patterns)
		if not spans:
			return MaskedPayload(masked_text=text, replacements=())
		prefix = "MASK"
		while f"[{prefix}_" in text:
			prefix += "X"
		placeholder_by_raw: dict[str, str] = {}
		ordered_replacements: list[tuple[str, str]] = []
		output_parts: list[str] = []
		cursor = 0
		for span_start, span_end in spans:
			if span_start > cursor:
				output_parts.append(text[cursor:span_start])
			raw_piece = text[span_start:span_end]
			marker = placeholder_by_raw.get(raw_piece)
			if marker is None:
				marker = f"[{prefix}_{len(ordered_replacements) + 1}]"
				placeholder_by_raw[raw_piece] = marker
				ordered_replacements.append((marker, raw_piece))
			output_parts.append(marker)
			cursor = span_end
		if cursor < len(text):
			output_parts.append(text[cursor:])
		return MaskedPayload(
			masked_text="".join(output_parts),
			replacements=tuple(ordered_replacements),
		)


def mask_for_translation(text: str, code_names: tuple[str, ...] | list[str] = ()) -> MaskedPayload:
	"""Mask personal data and secret code names reversibly for a translation request."""
	return ReversibleTextMasker(code_names).mask(text)


def mask_code_names(text: str, code_names: tuple[str, ...] | list[str] = ()) -> str:
	"""Redact personal data and secret code names irreversibly with REDACTED."""
	masker = ReversibleTextMasker(code_names)
	payload = masker.mask(text)
	if not payload.replacements:
		return text
	redaction_table = tuple((marker, REDACTED) for marker, _original in payload.replacements)
	return MaskedPayload(payload.masked_text, redaction_table).unmask(payload.masked_text)
