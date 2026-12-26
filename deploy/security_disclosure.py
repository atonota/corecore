#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Responsible disclosure (security.txt) and Dependabot configuration checks (CC-P236, G-115).

Standard library only, so `deploy/tests` runs without third-party packages.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
import re
import sys

DEPLOY_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEPLOY_DIR.parent

CONTACT_PLACEHOLDER = "__SECURITY_CONTACT__"
ALLOWED_SECURITY_TXT_FIELDS = frozenset(
    {
        "Acknowledgments",
        "Canonical",
        "Contact",
        "Encryption",
        "Expires",
        "Hiring",
        "Policy",
        "Preferred-Languages",
    }
)
ALLOWED_INTERVALS = frozenset({"daily", "weekly", "monthly"})
DEFAULT_ECOSYSTEMS = ("pip", "npm", "github-actions")

MAILTO_CONTACT = re.compile(
    r"^mailto:[A-Za-z0-9._%+-]{1,64}@(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
HTTPS_CONTACT = re.compile(
    r"^https://(?=.{1,253}(?:/|$))[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.[a-z]{2,63}"
    r"(?:/[A-Za-z0-9._~:/?\[\]@!$&'()*+,;=%-]*)?$"
)
RFC3339_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$"
)


class DisclosureConfigError(ValueError):
    """Raised when security.txt or dependabot.yml breaks a format or coverage rule."""


def validate_contact_uri(contact: str) -> str:
    """Validate an RFC 9116 Contact URI (`mailto:` or `https://`) without a person's name."""
    if not isinstance(contact, str) or not contact:
        raise DisclosureConfigError("security.txt contact setting is empty")
    if any(ch.isspace() for ch in contact) or "<" in contact or ">" in contact:
        raise DisclosureConfigError(
            "security.txt contact must be a single URI without spaces, placeholders or person names"
        )
    if "#" in contact and contact.startswith("https://"):
        raise DisclosureConfigError("security.txt https contact URI must not carry a fragment")
    if MAILTO_CONTACT.fullmatch(contact) or HTTPS_CONTACT.fullmatch(contact):
        return contact
    raise DisclosureConfigError(
        "security.txt contact must start with mailto: or https:// and hold a valid team address"
    )


def parse_security_txt_fields(content: str) -> dict[str, list[str]]:
    """Parse RFC 9116 field lines (`Field: value`) into an ordered mapping of value lists."""
    parsed_fields: dict[str, list[str]] = {}
    for line_number, raw_line in enumerate(content.splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        field_name, separator, field_body = raw_line.partition(":")
        if not separator or not field_name or any(ch.isspace() for ch in field_name):
            raise DisclosureConfigError(f"security.txt:{line_number}: malformed field line")
        cleaned_body = field_body.strip()
        if not cleaned_body:
            raise DisclosureConfigError(f"security.txt:{line_number}: empty value for {field_name}")
        parsed_fields.setdefault(field_name, []).append(cleaned_body)
    return parsed_fields


def _unquote_yaml_scalar(raw_text: str, line_number: int) -> str | int:
    text = raw_text.strip()
    if not text:
        return ""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    if " #" in text:
        text = text.split(" #", 1)[0].strip()
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if text.startswith(("[", "{")):
        raise DisclosureConfigError(f"dependabot.yml:{line_number}: unsupported inline collection")
    return text


def parse_dependabot_yaml(content: str) -> dict[str, object]:
    """Parse the Dependabot v2 YAML configuration using the Python standard library."""
    lines: list[tuple[int, int, str]] = []
    for line_number, raw_line in enumerate(content.splitlines(), 1):
        if "\t" in raw_line:
            raise DisclosureConfigError(f"dependabot.yml:{line_number}: tabs are not valid in YAML")
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        lines.append((line_number, indent, stripped))

    if not lines:
        raise DisclosureConfigError("dependabot.yml is empty")

    top_level: dict[str, object] = {}
    updates_list: list[dict[str, object]] | None = None
    index = 0
    while index < len(lines):
        line_number, indent, stripped = lines[index]
        if indent != 0:
            raise DisclosureConfigError(f"dependabot.yml:{line_number}: unexpected top-level indent")
        key, separator, remainder = stripped.partition(":")
        if not separator:
            raise DisclosureConfigError(f"dependabot.yml:{line_number}: expected key: value")
        key = key.strip()
        if key in top_level:
            raise DisclosureConfigError(f"dependabot.yml:{line_number}: duplicate key {key!r}")
        remainder = remainder.strip()
        if remainder:
            top_level[key] = _unquote_yaml_scalar(remainder, line_number)
            index += 1
            continue
        if key != "updates":
            raise DisclosureConfigError(f"dependabot.yml:{line_number}: unexpected block key {key!r}")
        updates_list = []
        top_level["updates"] = updates_list
        index += 1
        while index < len(lines) and lines[index][1] > 0:
            entry_line, entry_indent, entry_text = lines[index]
            if not entry_text.startswith("- "):
                raise DisclosureConfigError(
                    f"dependabot.yml:{entry_line}: expected list entry under updates"
                )
            entry_map: dict[str, object] = {}
            first_pair = entry_text[2:].strip()
            first_key, first_sep, first_rest = first_pair.partition(":")
            if not first_sep:
                raise DisclosureConfigError(
                    f"dependabot.yml:{entry_line}: expected mapping inside updates entry"
                )
            entry_map[first_key.strip()] = _unquote_yaml_scalar(first_rest, entry_line)
            index += 1
            field_indent = entry_indent + 2
            while index < len(lines) and lines[index][1] >= field_indent:
                sub_line, sub_indent, sub_text = lines[index]
                if sub_indent != field_indent or sub_text.startswith("- "):
                    raise DisclosureConfigError(
                        f"dependabot.yml:{sub_line}: unexpected indentation inside update rule"
                    )
                sub_key, sub_sep, sub_rest = sub_text.partition(":")
                if not sub_sep:
                    raise DisclosureConfigError(f"dependabot.yml:{sub_line}: expected key: value")
                sub_key = sub_key.strip()
                if sub_key in entry_map:
                    raise DisclosureConfigError(
                        f"dependabot.yml:{sub_line}: duplicate key {sub_key!r} in update rule"
                    )
                sub_rest = sub_rest.strip()
                if sub_rest:
                    entry_map[sub_key] = _unquote_yaml_scalar(sub_rest, sub_line)
                    index += 1
                    continue
                index += 1
                nested_items: list[object] = []
                nested_map: dict[str, object] = {}
                child_indent = field_indent + 2
                while index < len(lines) and lines[index][1] >= child_indent:
                    child_line, actual_indent, child_text = lines[index]
                    if actual_indent < child_indent:
                        break
                    if child_text.startswith("- "):
                        if nested_map:
                            raise DisclosureConfigError(
                                f"dependabot.yml:{child_line}: mixed list and mapping under {sub_key!r}"
                            )
                        nested_items.append(_unquote_yaml_scalar(child_text[2:], child_line))
                    else:
                        if nested_items:
                            raise DisclosureConfigError(
                                f"dependabot.yml:{child_line}: mixed list and mapping under {sub_key!r}"
                            )
                        child_key, child_sep, child_rest = child_text.partition(":")
                        if not child_sep or not child_rest.strip():
                            raise DisclosureConfigError(
                                f"dependabot.yml:{child_line}: expected scalar mapping under {sub_key!r}"
                            )
                        nested_map[child_key.strip()] = _unquote_yaml_scalar(child_rest, child_line)
                    index += 1
                if nested_items:
                    entry_map[sub_key] = nested_items
                elif nested_map:
                    entry_map[sub_key] = nested_map
                else:
                    raise DisclosureConfigError(
                        f"dependabot.yml:{sub_line}: empty block under {sub_key!r}"
                    )
            updates_list.append(entry_map)
    return top_level


def render_dependabot_yaml(*, version: int, updates: list[dict[str, object]]) -> str:
    """Serialize a Dependabot v2 configuration dictionary to clean block YAML."""
    out_lines = [f"version: {version}", "updates:"]
    for entry in updates:
        ecosystem = entry["package-ecosystem"]
        out_lines.append(f'  - package-ecosystem: "{ecosystem}"')
        if "directory" in entry:
            out_lines.append(f'    directory: "{entry["directory"]}"')
        if "directories" in entry:
            directories = entry["directories"]
            if isinstance(directories, list):
                out_lines.append("    directories:")
                for folder in directories:
                    out_lines.append(f'      - "{folder}"')
        schedule = entry.get("schedule")
        if isinstance(schedule, dict):
            out_lines.append("    schedule:")
            for sched_key, sched_val in schedule.items():
                out_lines.append(f'      {sched_key}: "{sched_val}"')
    return "\n".join(out_lines) + "\n"


def _directory_has_ecosystem_manifests(folder: Path, ecosystem: str) -> bool:
    if ecosystem == "github-actions":
        workflows_dir = folder / ".github" / "workflows"
        return workflows_dir.is_dir() and any(workflows_dir.glob("*.yml"))
    if ecosystem == "npm":
        return (folder / "package.json").is_file()
    if ecosystem == "pip":
        if (folder / "pyproject.toml").is_file():
            return True
        return any(
            candidate.is_file()
            for pattern in ("*requirements*.txt", "*requirements*.in")
            for candidate in folder.glob(pattern)
        )
    return False


def _discover_repo_manifest_directories(repo_root: Path, ecosystem: str) -> set[str]:
    skip_parts = {".git", "node_modules", "__pycache__", "fixtures"}
    if ecosystem == "github-actions":
        return {"/"} if _directory_has_ecosystem_manifests(repo_root, "github-actions") else set()
    patterns = ("package.json",) if ecosystem == "npm" else (
        "pyproject.toml",
        "*requirements*.txt",
        "*requirements*.in",
    )
    found: set[str] = set()
    for pattern in patterns:
        for manifest_path in repo_root.rglob(pattern):
            rel_parts = manifest_path.relative_to(repo_root).parts
            if any(part in skip_parts for part in rel_parts):
                continue
            parent_rel = manifest_path.parent.relative_to(repo_root).as_posix()
            found.add("/" if parent_rel == "." else f"/{parent_rel}")
    return found


class SecurityTxtPolicy:
    """Renders and audits `security.txt` using constructor-injected contact settings and clock."""

    def __init__(
        self,
        *,
        template_path: Path,
        contact_reader: Callable[[], str],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._template_path = Path(template_path)
        self._contact_reader = contact_reader
        self._clock = clock

    def render(self) -> str:
        if not self._template_path.is_file():
            raise DisclosureConfigError(f"missing security.txt template: {self._template_path}")
        template_text = self._template_path.read_text(encoding="utf-8")
        if f"Contact: {CONTACT_PLACEHOLDER}" not in template_text.splitlines():
            raise DisclosureConfigError(
                f"{self._template_path}: template must declare 'Contact: {CONTACT_PLACEHOLDER}'"
            )
        if "@" in template_text:
            raise DisclosureConfigError(
                f"{self._template_path}: contact address must come from settings, not template text"
            )
        validated_contact = validate_contact_uri(self._contact_reader())
        rendered = template_text.replace(CONTACT_PLACEHOLDER, validated_contact)
        if not rendered.endswith("\n"):
            rendered += "\n"
        return rendered

    def problems(self) -> list[str]:
        issues: list[str] = []
        try:
            rendered = self.render()
        except (DisclosureConfigError, OSError, UnicodeDecodeError) as exc:
            return [str(exc)]

        try:
            fields = parse_security_txt_fields(rendered)
        except DisclosureConfigError as exc:
            return [str(exc)]

        unknown_fields = sorted(set(fields) - ALLOWED_SECURITY_TXT_FIELDS)
        if unknown_fields:
            issues.append(f"security.txt has unknown fields: {', '.join(unknown_fields)}")

        contacts = fields.get("Contact", [])
        if not contacts:
            issues.append("security.txt is missing required Contact field")
        for contact_entry in contacts:
            try:
                validate_contact_uri(contact_entry)
            except DisclosureConfigError as exc:
                issues.append(str(exc))

        expires_entries = fields.get("Expires", [])
        if len(expires_entries) != 1:
            issues.append("security.txt must carry exactly one Expires field")
        else:
            expires_raw = expires_entries[0]
            if not RFC3339_TIMESTAMP.fullmatch(expires_raw):
                issues.append(f"security.txt Expires must use RFC 3339 format, got {expires_raw!r}")
            else:
                expires_dt = datetime.fromisoformat(expires_raw)
                current_dt = self._clock().astimezone(UTC)
                if expires_dt.astimezone(UTC) <= current_dt:
                    issues.append("security.txt Expires timestamp is expired; must be in the future")

        return issues

    def validate(self) -> str:
        issues = self.problems()
        if issues:
            raise DisclosureConfigError("; ".join(issues))
        return self.render()


class DependabotConfigAuditor:
    """Audits `.github/dependabot.yml` for required ecosystems and valid manifest directories."""

    def __init__(
        self,
        *,
        config_path: Path,
        repo_root: Path = REPO_ROOT,
        required_ecosystems: tuple[str, ...] = DEFAULT_ECOSYSTEMS,
    ) -> None:
        self._config_path = Path(config_path)
        self._repo_root = Path(repo_root)
        self._required_ecosystems = tuple(required_ecosystems)

    def problems(self) -> list[str]:
        if not self._config_path.is_file():
            return [f"missing Dependabot configuration: {self._config_path}"]
        try:
            parsed = parse_dependabot_yaml(self._config_path.read_text(encoding="utf-8"))
        except (DisclosureConfigError, OSError, UnicodeDecodeError) as exc:
            return [str(exc)]

        issues: list[str] = []
        if parsed.get("version") != 2:
            issues.append(f"dependabot.yml version must be 2, got {parsed.get('version')!r}")

        updates = parsed.get("updates")
        if not isinstance(updates, list) or not updates:
            issues.append("dependabot.yml must define a non-empty updates list")
            return issues

        configured_dirs_by_ecosystem: dict[str, set[str]] = {}
        for rule_index, rule in enumerate(updates, 1):
            if not isinstance(rule, dict):
                issues.append(f"updates[{rule_index}] must be a mapping")
                continue
            ecosystem = rule.get("package-ecosystem")
            if not isinstance(ecosystem, str) or not ecosystem.strip():
                issues.append(f"updates[{rule_index}] is missing package-ecosystem")
                continue

            has_single = "directory" in rule
            has_multi = "directories" in rule
            if has_single == has_multi:
                issues.append(
                    f"updates[{rule_index}] ({ecosystem}) must set either directory or directories"
                )
                rule_dirs: list[object] = []
            elif has_single:
                rule_dirs = [rule["directory"]]
            else:
                raw_dirs = rule["directories"]
                if not isinstance(raw_dirs, list) or not raw_dirs:
                    issues.append(
                        f"updates[{rule_index}] ({ecosystem}) directories must be a non-empty list"
                    )
                    rule_dirs = []
                else:
                    rule_dirs = raw_dirs

            for folder_entry in rule_dirs:
                if not isinstance(folder_entry, str) or not folder_entry.startswith("/"):
                    issues.append(
                        f"updates[{rule_index}] ({ecosystem}) directory must start with '/': {folder_entry!r}"
                    )
                    continue
                rel_folder = folder_entry.lstrip("/")
                if "fixtures" in Path(rel_folder).parts:
                    issues.append(
                        f"updates[{rule_index}] ({ecosystem}) must not target test fixtures: {folder_entry}"
                    )
                    continue
                resolved = (self._repo_root / rel_folder).resolve()
                if not resolved.is_relative_to(self._repo_root.resolve()) or not resolved.is_dir():
                    issues.append(
                        f"updates[{rule_index}] ({ecosystem}) directory does not exist: {folder_entry}"
                    )
                    continue
                if not _directory_has_ecosystem_manifests(resolved, ecosystem):
                    issues.append(
                        f"updates[{rule_index}] ({ecosystem}) directory has no {ecosystem} manifest: {folder_entry}"
                    )
                    continue
                configured_dirs_by_ecosystem.setdefault(ecosystem, set()).add(
                    "/" if not rel_folder else f"/{rel_folder.rstrip('/')}"
                )

            schedule = rule.get("schedule")
            interval = schedule.get("interval") if isinstance(schedule, dict) else None
            if interval not in ALLOWED_INTERVALS:
                issues.append(
                    f"updates[{rule_index}] ({ecosystem}) schedule.interval must be one of "
                    f"{sorted(ALLOWED_INTERVALS)}, got {interval!r}"
                )

        present_ecosystems = {
            str(rule.get("package-ecosystem"))
            for rule in updates
            if isinstance(rule, dict) and isinstance(rule.get("package-ecosystem"), str)
        }
        missing_ecosystems = [
            eco for eco in self._required_ecosystems if eco not in present_ecosystems
        ]
        if missing_ecosystems:
            issues.append(
                f"dependabot.yml is missing required ecosystems: {', '.join(missing_ecosystems)}"
            )

        for ecosystem in self._required_ecosystems:
            if ecosystem not in configured_dirs_by_ecosystem:
                continue
            expected_dirs = _discover_repo_manifest_directories(self._repo_root, ecosystem)
            uncovered = sorted(expected_dirs - configured_dirs_by_ecosystem[ecosystem])
            if uncovered:
                issues.append(
                    f"dependabot.yml ({ecosystem}) misses manifest directories: {', '.join(uncovered)}"
                )

        return issues

    def validate(self) -> dict[str, object]:
        issues = self.problems()
        if issues:
            raise DisclosureConfigError("; ".join(issues))
        return parse_dependabot_yaml(self._config_path.read_text(encoding="utf-8"))


class SecurityDisclosureService:
    """Facade composing `SecurityTxtPolicy` and `DependabotConfigAuditor` via constructor injection."""

    def __init__(
        self,
        *,
        security_txt_policy: SecurityTxtPolicy,
        dependabot_auditor: DependabotConfigAuditor,
    ) -> None:
        self.security_txt_policy = security_txt_policy
        self.dependabot_auditor = dependabot_auditor

    def audit_all(self) -> list[str]:
        return [*self.security_txt_policy.problems(), *self.dependabot_auditor.problems()]

    def validate_all(self) -> None:
        issues = self.audit_all()
        if issues:
            raise DisclosureConfigError("; ".join(issues))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    audit_cmd = commands.add_parser("audit", help="validate dependabot.yml and security.txt")
    audit_cmd.add_argument("--dependabot", type=Path, default=REPO_ROOT / ".github" / "dependabot.yml")
    audit_cmd.add_argument("--security-txt", type=Path, default=DEPLOY_DIR / "compose" / "security.txt")
    audit_cmd.add_argument("--contact", required=True, help="Contact URI from deployment settings")

    render_cmd = commands.add_parser("render-security-txt", help="render security.txt from settings")
    render_cmd.add_argument("template", type=Path)
    render_cmd.add_argument("contact")

    parsed_args = parser.parse_args(argv)
    try:
        if parsed_args.command == "render-security-txt":
            policy = SecurityTxtPolicy(
                template_path=parsed_args.template,
                contact_reader=lambda: parsed_args.contact,
            )
            sys.stdout.write(policy.validate())
            return 0

        service = SecurityDisclosureService(
            security_txt_policy=SecurityTxtPolicy(
                template_path=parsed_args.security_txt,
                contact_reader=lambda: parsed_args.contact,
            ),
            dependabot_auditor=DependabotConfigAuditor(
                config_path=parsed_args.dependabot,
                repo_root=REPO_ROOT,
            ),
        )
        service.validate_all()
    except DisclosureConfigError as exc:
        print(f"security_disclosure: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
