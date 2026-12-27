"""One masking dictionary for every path that sends tenant data to a model (G-90, SA-36).

The model gateway masks free text with the value patterns. The AI tools mask record
fields by their field class. Support screens (Rail 6) use the same dictionary.

Value patterns are kept in one record per country (CC-P322). An installed app can add
records through the ``pii_country_patterns`` hook. The hook only adds patterns: the
built-in patterns always run first and a hook cannot replace or remove them. Records from
hooks run in a sorted order, so the same input always gives the same output.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

REDACTED = "[REDACTED]"
TURKISH_I_CHARS = frozenset("iI\u0131\u0130")
MAX_CODE_NAMES = 500
MAX_CODE_NAME_LENGTH = 200
HOOK = "pii_country_patterns"
ANY_COUNTRY = "*"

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


# The country patterns below run before the e-mail pattern. They never start inside an
# e-mail address, so the whole address is still masked as one value.
NOT_IN_EMAIL_BEFORE = r"(?<![\w.+-])"
NOT_IN_EMAIL_AFTER = r"(?![\w.+-]*@)"
# Generic IBAN: country code, two check digits and 11 to 30 letters or digits. The value
# counts only when its length fits the country and the ISO 13616 mod-97 check gives 1.
# Turkish IBANs are masked earlier.
ANY_IBAN = re.compile(
	rf"(?i){NOT_IN_EMAIL_BEFORE}[A-Z]{{2}}[0-9]{{2}}(?:[ -]?[A-Z0-9]){{11,30}}(?![\w]){NOT_IN_EMAIL_AFTER}"
)
IBAN_SEPARATORS = " -"
# IBAN length of each country in the SWIFT IBAN registry.
IBAN_LENGTHS = {
	**dict.fromkeys(("NO",), 15),
	**dict.fromkeys(("BE",), 16),
	**dict.fromkeys(("DK", "FI", "FK", "FO", "GL", "NL", "SD"), 18),
	**dict.fromkeys(("MK", "SI"), 19),
	**dict.fromkeys(("AT", "BA", "EE", "KZ", "LT", "LU", "MN", "XK"), 20),
	**dict.fromkeys(("CH", "HR", "LI", "LV"), 21),
	**dict.fromkeys(("BG", "BH", "CR", "DE", "GB", "GE", "IE", "ME", "RS", "VA"), 22),
	**dict.fromkeys(("AE", "GI", "IL", "IQ", "OM", "SO", "TL"), 23),
	**dict.fromkeys(("AD", "CZ", "ES", "MD", "PK", "RO", "SA", "SE", "SK", "TN", "VG"), 24),
	**dict.fromkeys(("LY", "PT", "ST"), 25),
	**dict.fromkeys(("IS", "TR"), 26),
	**dict.fromkeys(("BI", "DJ", "FR", "GR", "IT", "MC", "MR", "SM"), 27),
	**dict.fromkeys(("AL", "AZ", "BY", "CY", "DO", "GT", "HU", "LB", "NI", "PL", "SV"), 28),
	**dict.fromkeys(("BR", "EG", "PS", "QA", "UA"), 29),
	**dict.fromkeys(("JO", "KW", "MU", "YE"), 30),
	**dict.fromkeys(("MT", "SC"), 31),
	**dict.fromkeys(("LC",), 32),
	**dict.fromkeys(("RU",), 33),
}
# Brazil CPF: 000.000.000-00 or eleven digits, with two mod-11 check digits.
BRAZIL_CPF = re.compile(
	rf"{NOT_IN_EMAIL_BEFORE}(?<![0-9][.-])[0-9]{{3}}([.]?)[0-9]{{3}}\1[0-9]{{3}}-?[0-9]{{2}}"
	rf"(?![\w])(?![.-][0-9]){NOT_IN_EMAIL_AFTER}"
)
# India Aadhaar: twelve digits in three groups of four. The first digit is 2 to 9 and the
# last digit is a Verhoeff check digit.
INDIA_AADHAAR = re.compile(
	rf"{NOT_IN_EMAIL_BEFORE}(?<![0-9][ -])[2-9][0-9]{{3}}([ -]?)[0-9]{{4}}\1[0-9]{{4}}"
	rf"(?![\w])(?![ -][0-9]){NOT_IN_EMAIL_AFTER}"
)
VERHOEFF_MULTIPLY = (
	(0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
	(1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
	(2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
	(3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
	(4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
	(5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
	(6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
	(7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
	(8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
	(9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
VERHOEFF_PERMUTE = (
	(0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
	(1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
	(5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
	(8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
	(9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
	(4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
	(2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
	(7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def _digits(text):
	return [int(char) for char in text if char.isdigit()]


def _is_iban(text):
	compact = "".join(char for char in text if char not in IBAN_SEPARATORS).upper()
	if IBAN_LENGTHS.get(compact[:2]) != len(compact) or not 2 <= int(compact[2:4]) <= 98:
		return False
	rearranged = compact[4:] + compact[:4]
	return int("".join(str(int(char, 36)) for char in rearranged)) % 97 == 1


def _is_cpf(text):
	digits = _digits(text)
	if len(digits) != 11 or len(set(digits)) == 1:
		return False
	first = sum(digit * (10 - index) for index, digit in enumerate(digits[:9])) * 10 % 11 % 10
	second = sum(digit * (11 - index) for index, digit in enumerate(digits[:10])) * 10 % 11 % 10
	return digits[9:] == [first, second]


def _is_aadhaar(text):
	check = 0
	for index, digit in enumerate(reversed(_digits(text))):
		check = VERHOEFF_MULTIPLY[check][VERHOEFF_PERMUTE[index % 8][digit]]
	return check == 0


@dataclass(frozen=True)
class ValuePattern:
	"""One kind of personal value in free text, with an optional check rule.

	A match is masked only when ``check`` accepts it. When ``trim_groups`` is set, a match
	that fails the check is shortened by its last separated group and checked again. This
	keeps a following number out of a spaced IBAN.
	"""

	name: str
	regex: re.Pattern
	check: Callable[[str], bool] | None = None
	trim_groups: str = ""

	def __post_init__(self):
		if not isinstance(self.name, str) or not self.name:
			raise TypeError("A value pattern needs a name.")
		if not isinstance(self.regex, re.Pattern):
			raise TypeError("A value pattern needs a compiled regular expression.")
		if self.check is not None and not callable(self.check):
			raise TypeError("The check rule of a value pattern must be callable.")

	def _valid_length(self, candidate):
		while candidate:
			if self.check is None or self.check(candidate):
				return len(candidate)
			cut = max((candidate.rfind(separator) for separator in self.trim_groups), default=-1)
			if cut <= 0:
				return 0
			candidate = candidate[:cut]
		return 0

	def mask(self, text):
		# A failed or shortened match gives its other characters back to the search, so a
		# value right after it is still found.
		parts = []
		cursor = 0
		position = 0
		while (match := self.regex.search(text, position)) is not None:
			start = match.start()
			length = self._valid_length(match.group())
			if length:
				parts.extend((text[cursor:start], REDACTED))
				cursor = position = start + length
			else:
				position = start + 1
		parts.append(text[cursor:])
		return "".join(parts)


@dataclass(frozen=True)
class CountryPatterns:
	"""The value patterns of one country. ``country`` is an ISO 3166 alpha-2 code or ``*``."""

	country: str
	patterns: tuple[ValuePattern, ...] = ()

	def __post_init__(self):
		if not isinstance(self.country, str) or not self.country:
			raise TypeError("A country pattern record needs a country code.")
		patterns = tuple(self.patterns)
		if not all(isinstance(pattern, ValuePattern) for pattern in patterns):
			raise TypeError("A country pattern record holds only value patterns.")
		object.__setattr__(self, "patterns", patterns)


# Built-in records. Patterns in BEFORE_CARDS run before the card check, the Turkish phone,
# tax number and e-mail pattern runs after it. This keeps today's results unchanged.
TURKISH_IBAN = ValuePattern("iban", IBAN)
TURKISH_PHONE_TAX_EMAIL = ValuePattern("phone_tax_email", SENSITIVE)
BUILT_IN_COUNTRIES = (
	CountryPatterns("TR", (TURKISH_IBAN, TURKISH_PHONE_TAX_EMAIL)),
	CountryPatterns(ANY_COUNTRY, (ValuePattern("iban", ANY_IBAN, _is_iban, IBAN_SEPARATORS),)),
	CountryPatterns("BR", (ValuePattern("cpf", BRAZIL_CPF, _is_cpf),)),
	CountryPatterns("IN", (ValuePattern("aadhaar", INDIA_AADHAAR, _is_aadhaar),)),
)
AFTER_CARDS = frozenset({TURKISH_PHONE_TAX_EMAIL})


# Merged records by the tuple of hook paths. Each hook runs once per process and path list.
_MERGED_RECORDS = {}


def _hook_paths():
	try:
		import frappe
	except ImportError:
		return ()
	get_hooks = getattr(frappe, "get_hooks", None)
	if get_hooks is None or not getattr(getattr(frappe, "local", None), "site", None):
		return ()
	return tuple(get_hooks(HOOK) or ())


def _hook_records(paths):
	if not paths:
		return []
	import frappe

	records = []
	for path in paths:
		for record in frappe.get_attr(path)() or ():
			if not isinstance(record, CountryPatterns):
				raise TypeError(f"The {HOOK} hook {path} must return CountryPatterns records.")
			records.append(record)
	return records


def _check_name(pattern):
	check = pattern.check
	return "" if check is None else f"{getattr(check, '__module__', '')}.{getattr(check, '__qualname__', '')}"


def _sort_key(country, pattern):
	return (
		country,
		pattern.name,
		pattern.regex.pattern,
		pattern.regex.flags,
		_check_name(pattern),
		pattern.trim_groups,
	)


def _merge(records):
	built_in_names = {
		(record.country, pattern.name) for record in BUILT_IN_COUNTRIES for pattern in record.patterns
	}
	added = {}
	extra = sorted(
		(
			(record.country, pattern)
			for record in records
			for pattern in record.patterns
			if (record.country, pattern.name) not in built_in_names
		),
		key=lambda country_pattern: _sort_key(*country_pattern),
	)
	for country, pattern in extra:
		added.setdefault(country, []).append(pattern)
	merged = [
		CountryPatterns(record.country, record.patterns + tuple(added.pop(record.country, ())))
		for record in BUILT_IN_COUNTRIES
	]
	merged.extend(CountryPatterns(country, tuple(added[country])) for country in sorted(added))
	return tuple(merged)


def country_patterns():
	"""One record per country: the built-in patterns first, then the patterns from hooks.

	A hook pattern that uses the name of a built-in pattern of the same country is ignored,
	so a hook cannot replace or switch off a built-in pattern. Hook patterns are sorted by
	country, name, expression and check rule, so the hook order does not change the result.
	"""
	paths = _hook_paths()
	merged = _MERGED_RECORDS.get(paths)
	if merged is None:
		merged = _merge(_hook_records(paths))
		if len(_MERGED_RECORDS) >= 64:
			_MERGED_RECORDS.clear()
		_MERGED_RECORDS[paths] = merged
	return merged


def mask_text(text):
	"""Replace every personal value that the patterns find in free text.

	Built-in patterns run first, in their fixed order. Patterns from hooks run after them,
	so a hook can only mask more.
	"""
	records = country_patterns()
	built_in = [pattern for record in BUILT_IN_COUNTRIES for pattern in record.patterns]
	for pattern in built_in:
		if pattern not in AFTER_CARDS:
			text = pattern.mask(text)
	text = _mask_cards(text)
	for pattern in built_in:
		if pattern in AFTER_CARDS:
			text = pattern.mask(text)
	built_in_ids = {id(pattern) for pattern in built_in}
	for record in records:
		for pattern in record.patterns:
			if id(pattern) not in built_in_ids:
				text = pattern.mask(text)
	return text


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
