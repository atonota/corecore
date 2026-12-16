# SPDX-License-Identifier: MIT
"""Pure-stdlib code format checker aligned with the template's `[tool.ruff]` settings."""

from __future__ import annotations

import argparse
import ast
import io
import json
import sys
import tokenize
import tomllib
from pathlib import Path

SKIP_FOLDERS = frozenset(
    {
        ".git",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "venv",
    }
)
ASSIGNMENT_OPS = frozenset(
    {
        "=",
        "+=",
        "-=",
        "*=",
        "/=",
        "//=",
        "%=",
        "**=",
        "&=",
        "|=",
        "^=",
        ">>=",
        "<<=",
    }
)
SKIP_TOKEN_TYPES = frozenset(
    {
        tokenize.ENCODING,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENDMARKER,
    }
)
FSTRING_START = getattr(tokenize, "FSTRING_START", -1)
FSTRING_MIDDLE = getattr(tokenize, "FSTRING_MIDDLE", -2)
FSTRING_END = getattr(tokenize, "FSTRING_END", -3)


def load_format_rules(app_root: Path) -> tuple[int, str, str]:
    """Read line-length, indent-style and quote-style from pyproject.toml when present."""
    manifest_path = app_root / "pyproject.toml"
    if not manifest_path.is_file():
        return 110, "space", "double"
    try:
        manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return 110, "space", "double"
    ruff_section = manifest.get("tool", {}).get("ruff", {})
    format_section = ruff_section.get("format", {})
    line_length = int(ruff_section.get("line-length", 110))
    indent_style = str(format_section.get("indent-style", "space"))
    quote_style = str(format_section.get("quote-style", "double"))
    return line_length, indent_style, quote_style


def iter_checked_files(app_root: Path):
    """Yield every Python, JSON and TOML file under `app_root` outside cache directories."""
    for candidate in sorted(app_root.rglob("*")):
        rel_parts = candidate.relative_to(app_root).parts
        if SKIP_FOLDERS.intersection(rel_parts):
            continue
        if candidate.is_file() and candidate.suffix in {".py", ".json", ".toml"}:
            yield candidate


def check_text_hygiene(rel_path: str, raw_bytes: bytes) -> tuple[str | None, list[str]]:
    """Validate UTF-8 encoding, absence of BOM/CRLF, EOF newline and trailing spaces."""
    problems: list[str] = []
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        problems.append(f"{rel_path}:1: UTF-8 BOM is not allowed")
    try:
        source = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        problems.append(f"{rel_path}:1: invalid UTF-8 ({exc})")
        return None, problems
    if "\r" in source:
        line_no = source[: source.index("\r")].count("\n") + 1
        problems.append(f"{rel_path}:{line_no}: CRLF line endings are not allowed")
        source = source.replace("\r\n", "\n").replace("\r", "\n")
    if source:
        if not source.endswith("\n"):
            line_no = source.count("\n") + 1
            problems.append(f"{rel_path}:{line_no}: file must end with a single newline")
        elif source.endswith("\n\n"):
            line_no = source.count("\n")
            problems.append(f"{rel_path}:{line_no}: trailing blank line at end of file")
    for line_no, line in enumerate(source.splitlines(), 1):
        if line.endswith((" ", "\t")):
            problems.append(f"{rel_path}:{line_no}: trailing whitespace")
    return source, problems


def check_json_source(rel_path: str, source: str) -> list[str]:
    """Validate JSON syntax, duplicate keys and non-finite constants."""

    def reject_constant(constant_name: str):
        raise ValueError(f"non-finite JSON constant {constant_name}")

    def check_unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        seen: set[str] = set()
        mapping: dict[str, object] = {}
        for key, entry in pairs:
            if key in seen:
                raise ValueError(f"duplicate JSON key {key!r}")
            seen.add(key)
            mapping[key] = entry
        return mapping

    try:
        json.loads(source, parse_constant=reject_constant, object_pairs_hook=check_unique_pairs)
    except ValueError as exc:
        return [f"{rel_path}:1: invalid JSON ({exc})"]
    return []


def check_toml_source(rel_path: str, source: str) -> list[str]:
    """Validate TOML syntax."""
    try:
        tomllib.loads(source)
    except tomllib.TOMLDecodeError as exc:
        return [f"{rel_path}:1: invalid TOML ({exc})"]
    return []


def _strip_string_prefix(token_text: str) -> str:
    index = 0
    while index < len(token_text) and token_text[index] in "rRbBuUfF":
        index += 1
    return token_text[index:]


def check_python_source(
    rel_path: str,
    source: str,
    line_length: int,
    indent_style: str,
    quote_style: str,
) -> list[str]:
    """Validate Python syntax, indentation, line length, quotes and operator spacing."""
    problems: list[str] = []
    try:
        ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        return [f"{rel_path}:{exc.lineno or 1}: syntax error ({exc.msg})"]

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except tokenize.TokenError as exc:
        return [f"{rel_path}:1: tokenize error ({exc})"]

    multiline_interior: set[int] = set()
    for tok in tokens:
        if tok.type in {tokenize.STRING, FSTRING_MIDDLE} and tok.end[0] > tok.start[0]:
            for line_no in range(tok.start[0] + 1, tok.end[0] + 1):
                multiline_interior.add(line_no)
        if tok.type == tokenize.INDENT:
            if indent_style == "space" and ("\t" in tok.string or len(tok.string) % 4 != 0):
                problems.append(
                    f"{rel_path}:{tok.start[0]}: indentation must use multiples of 4 spaces"
                )
            elif indent_style == "tab" and " " in tok.string:
                problems.append(f"{rel_path}:{tok.start[0]}: indentation must use tabs")

    blank_run = 0
    for line_no, line in enumerate(source.splitlines(), 1):
        if line_no in multiline_interior:
            blank_run = 0
            continue
        if not line:
            blank_run += 1
            if blank_run > 2:
                problems.append(f"{rel_path}:{line_no}: more than two consecutive blank lines")
            continue
        blank_run = 0
        leading = line[: len(line) - len(line.lstrip(" \t"))]
        if indent_style == "space" and "\t" in leading:
            problems.append(f"{rel_path}:{line_no}: tab character in leading indentation")
        elif indent_style == "tab" and " " in leading:
            problems.append(f"{rel_path}:{line_no}: space character in leading indentation")
        if len(line) > line_length and "# noqa" not in line:
            problems.append(
                f"{rel_path}:{line_no}: line length {len(line)} exceeds {line_length} characters"
            )

    significant = [tok for tok in tokens if tok.type not in SKIP_TOKEN_TYPES]
    paren_depth = 0
    bracket_depth = 0
    fstring_depth = 0
    for index, tok in enumerate(significant):
        prev_tok = significant[index - 1] if index > 0 else None
        next_tok = significant[index + 1] if index + 1 < len(significant) else None

        if tok.type == FSTRING_START:
            fstring_depth += 1
            continue
        if tok.type == FSTRING_END:
            fstring_depth = max(0, fstring_depth - 1)
            continue

        if tok.type == tokenize.STRING and quote_style == "double" and fstring_depth == 0:
            literal = _strip_string_prefix(tok.string)
            if literal.startswith("'''") or (
                literal.startswith("'") and '"' not in literal[1:-1]
            ):
                problems.append(f"{rel_path}:{tok.start[0]}: use double quotes for strings")

        if tok.type != tokenize.OP:
            continue

        op_text = tok.string
        if op_text in {"(", "{"}:
            paren_depth += 1
            continue
        if op_text in {")", "}"}:
            paren_depth = max(0, paren_depth - 1)
            continue
        if op_text == "[":
            bracket_depth += 1
            continue
        if op_text == "]":
            bracket_depth = max(0, bracket_depth - 1)
            continue

        if op_text == ";":
            problems.append(
                f"{rel_path}:{tok.start[0]}: multiple statements on one line are not allowed"
            )
        elif op_text == ",":
            if prev_tok is not None and prev_tok.end[0] == tok.start[0]:
                if tok.start[1] != prev_tok.end[1]:
                    problems.append(f"{rel_path}:{tok.start[0]}: unexpected space before ','")
            if (
                next_tok is not None
                and next_tok.start[0] == tok.end[0]
                and next_tok.type != tokenize.COMMENT
                and next_tok.string not in {")", "]", "}"}
                and next_tok.start[1] - tok.end[1] != 1
            ):
                problems.append(f"{rel_path}:{tok.start[0]}: expected single space after ','")
        elif op_text == ":" and bracket_depth == 0 and fstring_depth == 0:
            if prev_tok is not None and prev_tok.end[0] == tok.start[0]:
                if tok.start[1] != prev_tok.end[1]:
                    problems.append(f"{rel_path}:{tok.start[0]}: unexpected space before ':'")
            if (
                next_tok is not None
                and next_tok.start[0] == tok.end[0]
                and next_tok.type != tokenize.COMMENT
                and next_tok.start[1] - tok.end[1] != 1
            ):
                problems.append(f"{rel_path}:{tok.start[0]}: expected single space after ':'")
        elif (
            op_text in ASSIGNMENT_OPS
            and paren_depth == 0
            and bracket_depth == 0
            and fstring_depth == 0
        ):
            if prev_tok is not None and prev_tok.end[0] == tok.start[0]:
                if tok.start[1] - prev_tok.end[1] != 1:
                    problems.append(
                        f"{rel_path}:{tok.start[0]}: expected single space before '{op_text}'"
                    )
            if next_tok is not None and next_tok.start[0] == tok.end[0]:
                if next_tok.start[1] - tok.end[1] != 1:
                    problems.append(
                        f"{rel_path}:{tok.start[0]}: expected single space after '{op_text}'"
                    )

    return problems


def check_app_format(app_root: Path) -> list[str]:
    """Check all tracked source files under `app_root` and return diagnostic messages."""
    resolved_root = Path(app_root).resolve()
    line_length, indent_style, quote_style = load_format_rules(resolved_root)
    diagnostics: list[str] = []
    for file_path in iter_checked_files(resolved_root):
        rel_path = file_path.relative_to(resolved_root).as_posix()
        source, hygiene_errors = check_text_hygiene(rel_path, file_path.read_bytes())
        diagnostics.extend(hygiene_errors)
        if source is None:
            continue
        if file_path.suffix == ".py":
            diagnostics.extend(
                check_python_source(rel_path, source, line_length, indent_style, quote_style)
            )
        elif file_path.suffix == ".json":
            diagnostics.extend(check_json_source(rel_path, source))
        elif file_path.suffix == ".toml":
            diagnostics.extend(check_toml_source(rel_path, source))
    return diagnostics


def main(argv: list[str] | None = None) -> int:
    """CLI entry point returning 0 when clean and 1 when formatting problems exist."""
    default_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "target",
        nargs="?",
        type=Path,
        default=default_root,
        help="Application root directory to check.",
    )
    args = parser.parse_args(argv)
    target = args.target.resolve()
    if not target.is_dir():
        print(f"{target}: directory not found", file=sys.stderr)
        return 2
    diagnostics = check_app_format(target)
    for line in diagnostics:
        print(line, file=sys.stderr)
    return 1 if diagnostics else 0


if __name__ == "__main__":
    raise SystemExit(main())
