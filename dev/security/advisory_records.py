#!/usr/bin/env python3
"""Check security advisory decision records (G-142).

Usage: python3 -I advisory_records.py [records-folder]

Each record is one JSON file in advisories/records/. The command prints every problem
and exits with 1 when a record is incomplete. Python standard library only (3.11+ for tomllib).

Every [[IgnoredVulns]] id in the OSV exception files needs a record (AJA-6891). An exception hides
a vulnerability from the scan, so it may not exist without a decision, and that decision may not be
apply_now: an advisory that must be patched now cannot be hidden.
"""

import datetime
import json
import sys
from pathlib import Path

import tomllib

HERE = Path(__file__).resolve().parent
FOLDER = HERE / "advisories"
EXCEPTION_FILES = (HERE / "osv-exceptions.toml", HERE / "osv-exceptions-press.toml")

FIELDS = (
    "advisory_id",
    "component",
    "severity",
    "known_exploited",
    "deployed_version",
    "affected_range",
    "feature_enabled",
    "attack_precondition",
    "fixed_version",
    "decision",
    "rationale",
    "evidence",
    "decided_by",
    "decided_on",
)
TEXT_FIELDS = (
    "advisory_id",
    "deployed_version",
    "affected_range",
    "attack_precondition",
    "fixed_version",
    "rationale",
    "decided_by",
)
CHOICES = {
    "severity": ("low", "medium", "high", "critical"),
    "feature_enabled": ("yes", "no", "not_installed", "unknown"),
    "decision": ("apply_now", "schedule", "not_applicable"),
}
EVIDENCE_FIELDS = ("version", "configuration")


def load_sources(path=FOLDER / "sources.json"):
    """Return the watched sources keyed by component id."""
    return {source["component"]: source for source in json.loads(path.read_text())["sources"]}


def filled(field_text):
    return isinstance(field_text, str) and field_text.strip() != ""


def validate(record, sources=None):
    """Return a list of problems; an empty list means the record is complete."""
    if not isinstance(record, dict):
        return ["record must be a JSON object"]
    sources = load_sources() if sources is None else sources
    errors = [f"missing field: {name}" for name in FIELDS if name not in record]
    errors += [f"unknown field: {name}" for name in record if name not in FIELDS]
    errors += [f"empty field: {name}" for name in TEXT_FIELDS if name in record and not filled(record[name])]
    for name, choices in CHOICES.items():
        if name in record and record[name] not in choices:
            errors.append(f"{name} must be one of {', '.join(choices)}")
    if "component" in record and record["component"] not in sources:
        errors.append("component is not on the watched source list")
    if "known_exploited" in record and not isinstance(record["known_exploited"], bool):
        errors.append("known_exploited must be true or false")
    if "decided_on" in record:
        try:
            datetime.date.fromisoformat(str(record["decided_on"]))
        except ValueError:
            errors.append("decided_on must be a YYYY-MM-DD date")
    evidence = record.get("evidence")
    if "evidence" in record and not (isinstance(evidence, dict) and set(evidence) == set(EVIDENCE_FIELDS)):
        errors.append("evidence must hold exactly: " + ", ".join(EVIDENCE_FIELDS))
    elif isinstance(evidence, dict) and record.get("decision") == "not_applicable":
        errors += [
            f"not_applicable needs evidence.{name}"
            for name in EVIDENCE_FIELDS
            if not filled(evidence.get(name))
        ]
    return errors


def check_folder(folder):
    """Validate every *.json record in a folder; return 'file: problem' lines."""
    sources = load_sources()
    problems, seen = [], {}
    for path in sorted(Path(folder).glob("*.json")):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError) as error:
            problems.append(f"{path.name}: cannot read JSON: {error}")
            continue
        problems += [f"{path.name}: {error}" for error in validate(record, sources)]
        if isinstance(record, dict):
            key = (record.get("component"), record.get("advisory_id"))
            if key in seen:
                problems.append(f"{path.name}: same advisory as {seen[key]}")
            seen.setdefault(key, path.name)
    return problems


def read_records(folder):
    """Return the readable records of a folder keyed by advisory_id."""
    records = {}
    for path in sorted(Path(folder).glob("*.json")):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue  # check_folder reports the broken file
        if isinstance(record, dict) and isinstance(record.get("advisory_id"), str):
            records.setdefault(record["advisory_id"], []).append(record)
    return records


def check_findings(folder, review=FOLDER / "findings.json"):
    """Match the manual review inventory against decisions, including non-OSV findings."""
    try:
        findings = json.loads(review.read_text())
    except (OSError, ValueError) as error:
        return [f"{review.name}: cannot read JSON: {error}"]
    if not isinstance(findings, list):
        return [f"{review.name}: expected a list of findings"]
    records = read_records(folder)
    problems = []
    for index, finding in enumerate(findings, start=1):
        if not isinstance(finding, dict) or not all(
            filled(finding.get(key)) for key in ("component", "advisory_id", "severity")
        ) or finding["severity"] not in ("high", "critical"):
            problems.append(f"{review.name}: invalid finding at entry {index}")
            continue
        advisory = finding["advisory_id"]
        if not any(
            record.get("component") == finding["component"] and record.get("severity") == finding["severity"]
            for record in records.get(advisory, [])
        ):
            problems.append(f"{review.name}: {finding['component']} {advisory} has no matching decision record")
    return problems


def check_exceptions(folder, exception_files=EXCEPTION_FILES):
    """Return a problem for every OSV exception without a usable decision record."""
    records = read_records(folder)
    problems = []
    for path in exception_files:
        try:
            entries = tomllib.loads(Path(path).read_text()).get("IgnoredVulns", [])
        except (OSError, ValueError) as error:
            problems.append(f"{Path(path).name}: cannot read TOML: {error}")
            continue
        for entry in entries:
            advisory = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(advisory, str) or not advisory.strip():
                problems.append(f"{Path(path).name}: exception without an id")
            elif advisory not in records:
                problems.append(f"{Path(path).name}: exception {advisory} has no decision record")
            elif any(record.get("decision") == "apply_now" for record in records[advisory]):
                problems.append(
                    f"{Path(path).name}: exception {advisory} is apply_now; patch it, never hide it"
                )
    return problems


def main(argv):
    folder = Path(argv[1]) if len(argv) > 1 else FOLDER / "records"
    problems = check_folder(folder) + check_findings(folder) + check_exceptions(folder)
    for line in problems:
        print(line)
    print(f"advisory records: {'fail' if problems else 'pass'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
