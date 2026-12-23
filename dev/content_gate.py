# SPDX-License-Identifier: MIT
"""G-141: release gate for the help, tour and discovery content of an application.

Every sold application brings its own help and its own start tour. The gate reads one
application folder without a site and without running its code:

- document types: `<app>/<app>/**/doctype/<name>/<name>.json`, child tables left out,
- help topics: "PLT Help Topic" records in `<app>/<app>/fixtures/*.json`,
- start tours: the `start_tours` list in `hooks.py`, tour ids such as `<app>.getting-started`,
- discovery rules: the G-140 `discovery_rules` list in `hooks.py`.

A document type is covered when a published topic of the application layer and of this
application describes one of its fields. A missing topic, a missing start tour or a broken
discovery rule blocks the release. A missing discovery rule is only a warning.

    python3 -I dev/content_gate.py apps/hrms_tr
    python3 -I dev/content_gate.py --json apps/hrms_tr apps/press_tr
    python3 -I dev/content_gate.py          # the apps of dev/content_gate.json

Exit codes: 0 every application passes, 1 content is missing, 2 the input is not valid.
"""

import argparse
import ast
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE_LIST = ROOT / "dev" / "content_gate.json"
DISCOVERY_RULES = ROOT / "apps" / "platform_core" / "platform_core" / "shell" / "discovery_rules.py"
TOPIC_DOCTYPE = "PLT Help Topic"
TOUR_HOOK = "start_tours"
DISCOVERY_HOOK = "discovery_rules"
# The tour id rule of G-139 (`tour_rules.IDENTIFIER`). The id starts with the application name.
TOUR_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")


class GateInputError(Exception):
    """The folder is not an application or a file of it cannot be read."""


def _discovery_rules():
    spec = importlib.util.spec_from_file_location("g140_discovery_rules", DISCOVERY_RULES)
    module = importlib.util.module_from_spec(spec)
    # The gate leaves no bytecode in the application folder. The AI readiness gate forbids it.
    before, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
    return module


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise GateInputError(f"{path}: {error}") from None


def _hooks(package: Path) -> tuple[dict, list[str]]:
    """Read the literal hook values. The file is parsed, never run."""
    path = package / "hooks.py"
    if not path.is_file():
        return {}, []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError) as error:
        raise GateInputError(f"{path}: {error}") from None
    values, problems = {}, []
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in (TOUR_HOOK, DISCOVERY_HOOK):
                try:
                    values[target.id] = ast.literal_eval(node.value)
                except ValueError:
                    values.pop(target.id, None)
                    problems.append(f"{target.id}_not_literal")
    return values, problems


def _doctypes(package: Path) -> dict[str, set[str]]:
    """Map each own document type that is not a child table to its field names."""
    found = {}
    for path in sorted(package.glob("**/doctype/*/*.json")):
        if path.stem != path.parent.name:
            continue
        definition = _read_json(path)
        if not isinstance(definition, dict) or definition.get("doctype") != "DocType":
            continue
        if definition.get("istable"):
            continue
        found[definition["name"]] = {field.get("fieldname") for field in definition.get("fields", [])}
    return found


def _topics(package: Path) -> list[dict]:
    topics = []
    for path in sorted((package / "fixtures").glob("*.json")):
        records = _read_json(path)
        if isinstance(records, list):
            topics += [r for r in records if isinstance(r, dict) and r.get("doctype") == TOPIC_DOCTYPE]
    return topics


def _covered(app: str, doctypes: dict[str, set[str]], topics: list[dict]) -> set[str]:
    covered = set()
    for topic in topics:
        doctype = topic.get("document_type")
        if (
            topic.get("status") == "Published"
            and topic.get("layer") == "App"
            and topic.get("app") == app
            and topic.get("target_type") == "Field"
            and isinstance(topic.get("content"), str)
            and topic["content"].strip()
            and doctype in doctypes
            and topic.get("fieldname") in doctypes[doctype]
        ):
            covered.add(doctype)
    return covered


def _tours(app: str, declared) -> tuple[list[str], list[str]]:
    if declared is None or declared == []:
        return [], ["start_tour_missing"]
    if not isinstance(declared, list) or not all(
        isinstance(tour, str) and TOUR_ID.fullmatch(tour) and tour.startswith(f"{app}.") for tour in declared
    ):
        return [], ["start_tour_invalid"]
    return list(declared), []


def _discovery(app: str, declared) -> dict:
    rules = _discovery_rules()
    if declared is None:
        declared = []
    if not isinstance(declared, list):
        return {"rules": 0, "invalid": [{"index": None, "code": "fields"}]}
    invalid = []
    for index, raw in enumerate(declared):
        try:
            rule = rules.normalize_rule(raw)
        except rules.DiscoveryRuleError as error:
            invalid.append({"index": index, "code": error.code})
            continue
        # G-140: a rule speaks only for its own application.
        if rule["app"] != app:
            invalid.append({"index": index, "code": "app"})
    return {"rules": len(declared) - len(invalid), "invalid": invalid}


def check_app(app_dir: Path) -> dict:
    """Return the content report of one application folder such as `apps/hrms_tr`."""
    app_dir = Path(app_dir)
    app = app_dir.name
    package = app_dir / app
    if not package.is_dir():
        raise GateInputError(f"{app_dir}: not an application folder")
    hooks, problems = _hooks(package)
    doctypes = _doctypes(package)
    covered = _covered(app, doctypes, _topics(package))
    missing = sorted(set(doctypes) - covered)
    if missing:
        problems.insert(0, "help_missing")
    tours, tour_problems = _tours(app, hooks.get(TOUR_HOOK))
    if f"{TOUR_HOOK}_not_literal" not in problems:
        problems += tour_problems
    discovery = _discovery(app, hooks.get(DISCOVERY_HOOK))
    if discovery["invalid"]:
        problems.append("discovery_rule_invalid")
    warnings = []
    unreadable = f"{DISCOVERY_HOOK}_not_literal" in problems
    if discovery["rules"] == 0 and not discovery["invalid"] and not unreadable:
        warnings.append("discovery_rules_missing")
    return {
        "app": app,
        "ok": not problems,
        "problems": problems,
        "warnings": warnings,
        "help": {
            "doctypes": len(doctypes),
            "with_topic": len(covered),
            "ratio": round(len(covered) / len(doctypes), 4) if doctypes else None,
            "missing": missing,
        },
        "start_tours": tours,
        "discovery": discovery,
    }


def _text(report: dict) -> str:
    help_part = report["help"]
    ratio = "n/a" if help_part["ratio"] is None else f"{help_part['ratio'] * 100:.1f}%"
    lines = [
        f"{report['app']}: {'pass' if report['ok'] else 'fail'}",
        f"  help: {help_part['with_topic']}/{help_part['doctypes']} document types ({ratio})",
        f"  start tours: {', '.join(report['start_tours']) or 'none'}",
        f"  discovery rules: {report['discovery']['rules']}",
    ]
    lines += [f"  missing help: {doctype}" for doctype in help_part["missing"]]
    lines += [f"  problem: {problem}" for problem in report["problems"]]
    lines += [f"  warning: {warning}" for warning in report["warnings"]]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="G-141 help and tour release gate.")
    parser.add_argument("apps", nargs="*", help="application folders, for example apps/hrms_tr")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    try:
        folders = [Path(path) for path in args.apps]
        if not folders:
            release = _read_json(RELEASE_LIST)
            folders = [ROOT / "apps" / name for name in release["release_apps"]]
        reports = [check_app(folder) for folder in folders]
    except (GateInputError, KeyError, TypeError) as error:
        print(f"content gate: {error}", file=sys.stderr)
        return 2
    ok = all(report["ok"] for report in reports)
    if args.json:
        print(json.dumps({"ok": ok, "apps": reports}, indent=2, sort_keys=True))
    else:
        print("\n".join(_text(report) for report in reports) or "content gate: no application listed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
