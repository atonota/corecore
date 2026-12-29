# SPDX-License-Identifier: MIT
"""Check the structure of every translation catalog in the repository (CC-P310).

The check reads every ``translations/*.csv`` and ``locale/*.po`` file.
Each translated row must keep the source's placeholders and HTML tags.
A number of the source must stay in the translation. An added number only warns,
because a number word such as "five" may become "5".
A translation must not carry a script tag, a ``javascript:`` link or template code.
A long row whose translation equals its source gets a warning, but it does not fail.
Each finding names the file and the line of the row. Errors exit with code 1.
The `dev-tests` CI job runs this check through dev/tests/test_cc_p310.py.
"""

import csv
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIPPED_PARTS = {".git", "node_modules", "__pycache__", ".venv", "env"}
# Positional `{0}` and named `{name}` placeholders, with an optional format spec.
# A doubled brace is an escaped brace or template code, so it is no placeholder.
PLACEHOLDER = re.compile(r"(?<!\{)\{(\d+|[A-Za-z_][A-Za-z0-9_]*)(?:![rsa])?(?::[^{}]*)?\}(?!\})")
# HTML elements that user messages use. `<user>` in a path example is no tag.
HTML_ELEMENTS = frozenset(
    "a abbr b blockquote br code del div em h1 h2 h3 h4 h5 h6 hr i img ins kbd li ol p pre "
    "s small span strong sub sup table tbody td th thead tr u ul".split()
)
HTML_TAG = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9]*)(?:\s[^<>]*)?/?>")
NUMBER = re.compile(r"\d+")
# Template code and script content that a translation must never bring in.
INJECTIONS = (
    ("script tag", re.compile(r"<\s*script\b", re.IGNORECASE)),
    ("javascript: link", re.compile(r"javascript\s*:", re.IGNORECASE)),
    ("template expression {{", re.compile(r"\{\{")),
    ("template statement {%", re.compile(r"\{%")),
)
# A source of this many characters or more is long enough to need its own translation.
LONG_SOURCE = 30


@dataclass(frozen=True)
class Entry:
    path: Path
    line: int
    source: str
    translation: str


@dataclass(frozen=True)
class Finding:
    path: Path
    line: int
    message: str
    error: bool

    def render(self, root: Path = ROOT) -> str:
        level = "error" if self.error else "warning"
        return f"{relative_name(self.path, root)}:{self.line}: {level}: {self.message}"


def relative_name(path: Path, root: Path = ROOT) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def csv_entries(path: Path) -> list[Entry]:
    """Frappe CSV rows: source, translation and an optional context."""
    entries = []
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        start = 1
        for row in reader:
            if len(row) >= 2 and row[0] and row[1]:
                entries.append(Entry(path, start, row[0], row[1]))
            start = reader.line_num + 1
    return entries


def po_string(text: str, path: Path, line: int) -> str:
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        raise ValueError(f"{path}:{line}: expected a quoted string")
    escapes = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "r": "\r"}
    return re.sub(r"\\(.)", lambda match: escapes.get(match.group(1), match.group(0)), text[1:-1])


def po_entries(path: Path) -> list[Entry]:
    """Gettext entries. A plural form is checked against the plural source."""
    entries: list[Entry] = []
    fields: dict[str, str] = {}
    start = 0
    key = None

    def flush() -> None:
        source = fields.get("msgid", "")
        plural = fields.get("msgid_plural")
        for name, text in fields.items():
            if source and name.startswith("msgstr") and text:
                original = plural if plural is not None and name not in {"msgstr", "msgstr[0]"} else source
                entries.append(Entry(path, start, original, text))
        fields.clear()

    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith('"'):
            if key is None:
                raise ValueError(f"{path}:{number}: string without a keyword")
            fields[key] += po_string(line, path, number)
            continue
        name, _, quoted = line.partition(" ")
        if name not in {"msgctxt", "msgid", "msgid_plural"} and not name.startswith("msgstr"):
            raise ValueError(f"{path}:{number}: unknown keyword {name}")
        opens_entry = name == "msgctxt" or (name == "msgid" and key != "msgctxt")
        if opens_entry:
            flush()
            start = number
        fields[name] = po_string(quoted.strip(), path, number)
        key = name
    flush()
    return entries


def catalog_files(root: Path = ROOT) -> list[Path]:
    found = [*root.rglob("translations/*.csv"), *root.rglob("locale/*.po")]
    return sorted(path for path in found if not SKIPPED_PARTS.intersection(path.relative_to(root).parts))


def entries_of(path: Path) -> list[Entry]:
    return po_entries(path) if path.suffix == ".po" else csv_entries(path)


def describe(counter: Counter) -> str:
    return ", ".join(sorted(counter.elements())) or "none"


def placeholders(text: str) -> Counter:
    return Counter(match.group(0) for match in PLACEHOLDER.finditer(text))


def html_tags(text: str) -> Counter:
    return Counter(
        match.group(1) + match.group(2).lower()
        for match in HTML_TAG.finditer(text)
        if match.group(2).lower() in HTML_ELEMENTS
    )


def numbers(text: str) -> Counter:
    """Digit runs outside placeholders, so `{0}` adds no number."""
    return Counter(str(int(match.group(0))) for match in NUMBER.finditer(PLACEHOLDER.sub(" ", text)))


def check_entry(entry: Entry) -> list[Finding]:
    findings = []

    def report(message: str, error: bool = True) -> None:
        findings.append(Finding(entry.path, entry.line, message, error))

    for name, pattern in INJECTIONS:
        if pattern.search(entry.translation):
            report(f"template injection: translation carries a {name}")
    for kind, extract in (("placeholders", placeholders), ("HTML tags", html_tags)):
        source, translation = extract(entry.source), extract(entry.translation)
        if source != translation:
            report(f"{kind} differ: source has {describe(source)}, translation has {describe(translation)}")
    # A number word such as "five" may become "5", so only a lost number is an error.
    source, translation = numbers(entry.source), numbers(entry.translation)
    if missing := source - translation:
        report(f"numbers differ: translation lacks {describe(missing)}")
    if added := translation - source:
        report(f"numbers differ: translation adds {describe(added)}", error=False)
    if len(entry.source) >= LONG_SOURCE and entry.translation.strip() == entry.source.strip():
        report("translation is the same as the long source", error=False)
    return findings


def check_files(paths: list[Path]) -> list[Finding]:
    findings = []
    for path in paths:
        try:
            entries = entries_of(path)
        except (ValueError, csv.Error, UnicodeDecodeError) as error:
            findings.append(Finding(path, 0, f"catalog cannot be read: {error}", True))
            continue
        for entry in entries:
            findings.extend(check_entry(entry))
    return findings


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    paths = [Path(argument) for argument in arguments] if arguments else catalog_files()
    findings = check_files(paths)
    for finding in findings:
        print(finding.render(), file=sys.stderr if finding.error else sys.stdout)
    errors = sum(finding.error for finding in findings)
    print(f"{len(paths)} catalogs checked, {errors} errors, {len(findings) - errors} warnings")
    return int(errors > 0)


if __name__ == "__main__":
    sys.exit(main())
