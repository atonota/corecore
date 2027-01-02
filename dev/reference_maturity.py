# SPDX-License-Identifier: MIT
"""CC-P754: check the medium threshold of each of the 17 reference rows on its own.

Every row needs a running test for each medium criterion. Its result comes only from a JUnit file
of a real trial run, so a row can never be marked as passed by hand. A missing, skipped or unrun
test leaves the row unverified. A failed test puts it below the threshold. The overall target is
met only when all 17 rows pass; rows are never averaged.

    python3 dev/reference_maturity.py --junit results.xml --tried-version "corecore 1.4.0"
"""

from __future__ import annotations

import argparse
import json
import sys
from xml.parsers import expat
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_boundaries import test_evidence  # noqa: E402

# The 17 reference rows of CC-P754 and the five medium criteria that each row must prove alone.
REFERENCES = tuple(
    "shopify drupal odoo magento espocrm salesforce sap_business_one shopware cs_cart wordpress"
    " jira bigcommerce joomla typo3 obsidian figma mattermost".split()
)
CRITERIA = tuple(
    "main_flow unauthorized_role_denied second_tenant_denied error_or_retry"
    " upgrade_or_module_toggle".split()
)
RESULTS = ("passed", "unverified", "below_threshold")
REAL_PROFILE = "real"
POLICY = Path(__file__).resolve().parent / "reference_maturity.json"


def _refuse(*_args: object) -> None:
    raise ValueError("a DOCTYPE or an entity is not allowed in a JUnit file")


def junit_outcomes(path: Path) -> tuple[dict[str, str], str | None]:
    """Outcome by `dotted.classname.test` and the run date. A missing or unsafe file means no run.

    Expat stops at a DOCTYPE or an entity, so no entity is ever expanded or fetched.
    """
    outcomes: dict[str, str] = {}
    run: dict[str, str | None] = {"date": None, "case": None, "state": None}

    def start(tag: str, attributes: dict[str, str]) -> None:
        if tag == "testsuite" and not run["date"]:
            run["date"] = attributes.get("timestamp")
        elif tag == "testcase":
            run["case"] = f"{attributes.get('classname', '')}.{attributes.get('name', '')}"
            run["state"] = "passed"
        elif run["case"] and tag in {"failure", "error"}:
            run["state"] = "failed"
        elif run["case"] and tag == "skipped" and run["state"] == "passed":
            run["state"] = "skipped"

    def end(tag: str) -> None:
        if tag == "testcase" and run["case"]:
            case, state = run["case"], run["state"]
            if state == "failed" or case not in outcomes:
                outcomes[case] = state
            run["case"] = None

    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _refuse
    parser.EntityDeclHandler = _refuse
    parser.UnparsedEntityDeclHandler = _refuse
    parser.ExternalEntityRefHandler = _refuse
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse(path.read_bytes(), True)
    except (OSError, ValueError, expat.ExpatError):
        return {}, None
    return outcomes, run["date"]


def outcome_of(reference: str, outcomes: dict[str, str]) -> str:
    """The JUnit outcome of `apps/x/test_a.py::Flow::test_b`, named `...test_a.Flow.test_b`."""
    path, *names = reference.split("::")
    key = ".".join([Path(path).stem, *names])
    found = [outcome for name, outcome in outcomes.items() if name == key or name.endswith("." + key)]
    return "failed" if "failed" in found else found[0] if found else "not_run"


def check_row(root: Path, row: object, outcomes: dict, profile: str, trees: dict) -> dict:
    """The result, the tests and the first failure scenario of one reference row."""
    unverified, below, tests = [], [], []
    if not isinstance(row, dict):
        row = {}
    if set(row) - {"evidence"}:
        unverified.append(f"hand-written fields {sorted(set(row) - {'evidence'})} are ignored")
    if profile != REAL_PROFILE:
        unverified.append(f"the run used the {profile!r} profile; fake-only tests are no evidence")
    evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    for criterion in CRITERIA:
        references = evidence.get(criterion)
        if not isinstance(references, list) or not references:
            unverified.append(f"{criterion} has no test")
            continue
        for reference in references:
            problem = test_evidence(root, reference, trees)
            outcome = "invalid" if problem else outcome_of(reference, outcomes)
            tests.append({"criterion": criterion, "test": reference, "outcome": outcome})
            if problem:
                unverified.append(f"{criterion}: {problem}")
            elif outcome == "failed":
                below.append(f"{criterion}: {reference} failed")
            elif outcome != "passed":
                unverified.append(f"{criterion}: {reference} did not run ({outcome})")
    verdict = "below_threshold" if below else "unverified" if unverified else "passed"
    scenarios = below + unverified
    return {"result": verdict, "tests": tests, "failure_scenario": scenarios[0] if scenarios else None}


def report(
    root: Path, policy: dict, junit: Path, tried_version: str, profile: str = REAL_PROFILE
) -> dict:
    """One separate row per reference, the counts and the overall medium decision."""
    outcomes, date = junit_outcomes(junit)
    rows_in = policy.get("rows", {}) if isinstance(policy, dict) else {}
    rows, trees = {}, {}
    for reference in REFERENCES:
        row = check_row(root, rows_in.get(reference), outcomes, profile, trees)
        if not outcomes and row["result"] == "passed":
            row |= {"result": "unverified", "failure_scenario": "no test run was found"}
        rows[reference] = {**row, "tried_version": tried_version, "date": date}
    counts = dict.fromkeys(RESULTS, 0)
    for row in rows.values():
        counts[row["result"]] += 1
    medium = "met" if counts["passed"] == len(REFERENCES) else "not_met"
    unknown = sorted(set(rows_in) - set(REFERENCES))
    return {"medium": medium, "counts": counts, "unknown_rows": unknown, "rows": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--junit", type=Path, required=True, help="JUnit XML of the trial run")
    parser.add_argument("--tried-version", required=True, help="Installed versions that ran")
    parser.add_argument("--profile", default=REAL_PROFILE, help="Trial profile of the run")
    parser.add_argument("--policy", type=Path, default=POLICY)
    args = parser.parse_args(argv)
    policy = json.loads(args.policy.read_text(encoding="utf-8"))
    decision = report(POLICY.parents[1], policy, args.junit, args.tried_version, args.profile)
    print(json.dumps(decision, ensure_ascii=False, indent=2))
    return 0 if decision["medium"] == "met" else 1


if __name__ == "__main__":
    sys.exit(main())
