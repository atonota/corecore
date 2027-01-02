# SPDX-License-Identifier: MIT
"""CC-P416: compare the heading structure of an en-GB SDK document with its Turkish copy.

	python -m platform_core.sdk.doc_headings [folder]

English is the source. Every `X.md` file that has an `X.tr.md` copy is compared. Each heading
follows a `<!-- section: id -->` line, so the two languages match by id, not by heading text.
The command prints one line per problem and exits with 1 when it finds one.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_SECTION = re.compile(r"<!-- section: ([a-z0-9-]+) -->")
_HEADING = re.compile(r"(#{1,6}) +(.+?) *#*")


def outline(text: str) -> tuple[list[tuple[str, int, str]], list[str]]:
	"""Return (id, level, heading) for each heading outside code blocks, and the unmarked headings."""
	sections: list[tuple[str, int, str]] = []
	unmarked: list[str] = []
	pending = ""
	fenced = False
	for line in text.splitlines():
		if line.startswith("```"):
			fenced = not fenced
			continue
		if fenced:
			continue
		if marker := _SECTION.fullmatch(line.strip()):
			pending = marker.group(1)
		elif heading := _HEADING.fullmatch(line):
			level, title = len(heading.group(1)), heading.group(2)
			if level == 1 or pending:
				sections.append((pending or "title", level, title))
			else:
				unmarked.append(f"{heading.group(1)} {title}")
			pending = ""
	return sections, unmarked


def compare(english: str, turkish: str) -> list[str]:
	"""List every heading that is missing, extra, moved or at another level in the Turkish copy."""
	source, source_unmarked = outline(english)
	copy, copy_unmarked = outline(turkish)
	problems = [f"Add a section id above '{heading}' in English." for heading in source_unmarked]
	problems += [f"Add a section id above '{heading}' in Turkish." for heading in copy_unmarked]
	copy_by_id = {section_id: (level, title) for section_id, level, title in copy}
	source_ids = [section_id for section_id, _level, _title in source]
	for section_id, level, title in source:
		if section_id not in copy_by_id:
			problems.append(f"Missing in Turkish: '{'#' * level} {title}' (section {section_id}).")
		elif copy_by_id[section_id][0] != level:
			problems.append(f"Use level {level} for section {section_id} in Turkish.")
	for section_id, level, title in copy:
		if section_id not in source_ids:
			problems.append(f"Not in English: '{'#' * level} {title}' (section {section_id}).")
	shared = [section_id for section_id in source_ids if section_id in copy_by_id]
	if shared != [section_id for section_id, _level, _title in copy if section_id in source_ids]:
		problems.append("Put the Turkish sections in the English order.")
	return problems


def main(argv: list[str] | None = None) -> int:
	args = sys.argv[1:] if argv is None else argv
	folder = Path(args[0]) if args else Path(__file__).resolve().parent
	failed = False
	for turkish in sorted(folder.glob("*.tr.md")):
		english = turkish.with_name(turkish.name.removesuffix(".tr.md") + ".md")
		if not english.exists():
			print(f"{turkish.name}: Add the English source {english.name}.")
			failed = True
			continue
		for problem in compare(english.read_text(encoding="utf-8"), turkish.read_text(encoding="utf-8")):
			print(f"{english.name}: {problem}")
			failed = True
	return 1 if failed else 0


if __name__ == "__main__":
	sys.exit(main())
