# SPDX-License-Identifier: MIT
"""Check the stable API contract against the code (G-173).

Each record in `contracts/api-ownership.json` may carry `stability`. The value is `stable` or
`experimental`. A record without the field is experimental. Experimental endpoints may change at
any time.

A stable endpoint keeps a signature history in `contracts/api-stability.json`. The signature is
the parameter list, extra keyword arguments, the HTTP methods and the access level. The check
compares the code with the last history entry and each entry with the one before it. A breaking
change inside one major version fails. So a breaking change cannot merge without a new major
version.

A stable endpoint is removed in two steps. First it gets a `deprecated` notice. The notice must
appear in `docs/api-changelog.md` and in the runtime file that the response header reads. Then
a `removed` entry with a higher major version closes the history.

Run: python3 -I dev/api_ownership/stability_check.py .
"""

import argparse
import ast
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from registry_check import REGISTRY, read_tree, scan, scoped_definitions  # noqa: E402

CONTRACT = "contracts/api-stability.json"
CHANGELOG = "docs/api-changelog.md"
RUNTIME_FILE = "apps/platform_core/platform_core/api_stability/deprecations.json"
STABILITIES = ("stable", "experimental")
VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NO_NAMES = (set(), set())


def version_key(text):
    match = VERSION.match(text) if isinstance(text, str) else None
    return tuple(int(part) for part in match.groups()) if match else None


def function_signature(function: ast.FunctionDef, in_class: bool) -> dict:
    """Return the parameters a caller can send. `self` or `cls` of a class method is left out."""
    arguments = function.args
    positional = [*arguments.posonlyargs, *arguments.args]
    if in_class and positional and positional[0].arg in ("self", "cls"):
        positional = positional[1:]
    first_default = len(positional) - len(arguments.defaults)
    params = [
        {"name": argument.arg, "required": index < first_default}
        for index, argument in enumerate(positional)
    ]
    params += [
        {"name": argument.arg, "required": default is None}
        for argument, default in zip(arguments.kwonlyargs, arguments.kw_defaults)
    ]
    return {"params": params, "var_keyword": arguments.kwarg is not None}


def current_signatures(backend: Path) -> dict:
    """Return the signature of every whitelisted method in the apps."""
    found, _, _ = scan(backend / "apps")
    trees = {}
    signatures = {}
    for name, details in found.items():
        path = backend / details["file"]
        if path not in trees:
            trees[path] = read_tree(path)
        imports = Path(details["file"]).with_suffix("").parts[2:]
        module = ".".join(imports[:-1] if path.name == "__init__.py" else imports)
        qualname = name[len(module) + 1 :]
        for definition_name, function, _ in scoped_definitions(trees[path], NO_NAMES, NO_NAMES):
            if definition_name == qualname:
                signatures[name] = {
                    **function_signature(function, "." in qualname),
                    "methods": details["methods"],
                    "access": details["access"],
                }
                break
    return signatures


def incompatibilities(older: dict, newer: dict) -> list[str]:
    """Return the reasons a caller of the older signature breaks on the newer one."""
    reasons = []
    old_params = {param["name"]: param["required"] for param in older.get("params", [])}
    new_params = {param["name"]: param["required"] for param in newer.get("params", [])}
    for name in old_params:
        if name not in new_params:
            reasons.append(f"parameter {name} was removed")
        elif new_params[name] and not old_params[name]:
            reasons.append(f"parameter {name} became required")
    for name, required in new_params.items():
        if name not in old_params and required:
            reasons.append(f"parameter {name} is new and required")
    if older.get("var_keyword") and not newer.get("var_keyword"):
        reasons.append("extra keyword arguments are no longer accepted")
    for method in older.get("methods", []):
        if method not in newer.get("methods", []):
            reasons.append(f"method {method} was removed")
    if older.get("access") == "guest" and newer.get("access") != "guest":
        reasons.append(f"access changed from guest to {newer.get('access')}")
    return reasons


def is_removed(entry: dict) -> bool:
    return isinstance(entry, dict) and entry.get("removed") is True


def runtime_deprecations(contract_endpoints: dict) -> dict:
    """Return the deprecations of endpoints that still exist, as the runtime file lists them."""
    active = {}
    for name, contract in sorted(contract_endpoints.items()):
        history = contract.get("history") or []
        deprecated = contract.get("deprecated")
        if deprecated and history and not is_removed(history[-1]):
            active[name] = {
                key: deprecated.get(key, "") for key in ("since", "date", "removal", "replacement")
            }
    return active


def check_history(name: str, history: list, errors: list[str]) -> None:
    for previous, entry in zip(history, history[1:]):
        older_key, newer_key = version_key(previous.get("version")), version_key(entry.get("version"))
        if older_key is None or newer_key is None:
            continue
        if newer_key <= older_key:
            errors.append(f"{name}: contract version {entry['version']} must be higher than {previous['version']}.")
            continue
        if newer_key[0] > older_key[0] or is_removed(previous):
            continue
        reasons = (
            ["the endpoint was removed"]
            if is_removed(entry)
            else incompatibilities(previous.get("signature", {}), entry.get("signature", {}))
        )
        if reasons:
            errors.append(
                f"{name} {entry['version']} breaks {previous['version']} without a major version: "
                + "; ".join(reasons)
                + "."
            )


def check_deprecation(name: str, contract: dict, changelog: str, errors: list[str]) -> None:
    deprecated = contract.get("deprecated")
    history = contract["history"]
    if deprecated is None:
        if is_removed(history[-1]):
            errors.append(f"{name} was removed without a deprecation notice.")
        return
    if not isinstance(deprecated, dict):
        errors.append(f"{name}: deprecated must be an object.")
        return
    since, removal = version_key(deprecated.get("since")), version_key(deprecated.get("removal"))
    if since is None or removal is None:
        errors.append(f"{name}: deprecation since and removal must look like 1.2.3.")
    elif removal[0] <= since[0]:
        errors.append(
            f"{name}: removal version {deprecated['removal']} must be a higher major version "
            f"than {deprecated['since']}."
        )
    if not isinstance(deprecated.get("date"), str) or not DATE.match(deprecated["date"]):
        errors.append(f"{name}: deprecation date must look like 2026-12-22.")
    replacement = deprecated.get("replacement", "")
    if not isinstance(replacement, str):
        errors.append(f"{name}: replacement must be text.")
    if is_removed(history[-1]):
        removed_key = version_key(history[-1].get("version"))
        if removal is not None and removed_key is not None and removed_key < removal:
            errors.append(f"{name} was removed in {history[-1]['version']}, before {deprecated['removal']}.")
    elif f"`{name}`" not in changelog:
        errors.append(f"{name} is deprecated but {CHANGELOG} does not name it.")


def check_contract(name: str, contract, record, signature, changelog: str, errors: list[str]) -> None:
    history = contract.get("history") if isinstance(contract, dict) else None
    if not isinstance(history, list) or not history or not all(isinstance(entry, dict) for entry in history):
        errors.append(f"{name}: history in {CONTRACT} must be a list of entries.")
        return
    for entry in history:
        if version_key(entry.get("version")) is None:
            errors.append(f"{name}: contract version {entry.get('version')!r} must look like 1.2.3.")
        if not is_removed(entry) and not isinstance(entry.get("signature"), dict):
            errors.append(f"{name}: contract entry {entry.get('version')} has no signature.")
    check_history(name, history, errors)
    check_deprecation(name, contract, changelog, errors)
    last = history[-1]
    stable = isinstance(record, dict) and record.get("stability") == "stable"
    if is_removed(last):
        if stable:
            errors.append(f"{name} is stable in the registry but its contract says removed.")
        return
    if not stable:
        errors.append(f"{name} has a stable contract but is not stable in the registry.")
        return
    if record.get("version") != last.get("version"):
        errors.append(
            f"{name}: version is {record.get('version')} in the registry "
            f"but {last.get('version')} in the last contract entry."
        )
    if signature is not None and signature != last.get("signature"):
        errors.append(
            f"{name}: the code signature differs from the last contract entry. "
            f"Code: {json.dumps(signature, sort_keys=True)}. Add a contract entry with a new version."
        )


def load_json(path: Path, label: str, errors: list[str]):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        errors.append(f"{label} is missing.")
    except (OSError, ValueError) as error:
        errors.append(f"Could not read {label}: {error}")
    return None


def check(backend: Path) -> list[str]:
    errors = []
    registry = load_json(backend / REGISTRY, REGISTRY, errors)
    contract_file = load_json(backend / CONTRACT, CONTRACT, errors)
    if errors:
        return errors
    if not isinstance(contract_file, dict) or not isinstance(contract_file.get("endpoints"), dict):
        return [f"{CONTRACT}: 'endpoints' must be an object."]
    contracts = contract_file["endpoints"]
    records = {
        entry["endpoint"]: entry
        for entry in registry.get("endpoints", [])
        if isinstance(entry, dict) and isinstance(entry.get("endpoint"), str)
    }
    changelog_path = backend / CHANGELOG
    changelog = changelog_path.read_text(encoding="utf-8") if changelog_path.is_file() else ""
    signatures = current_signatures(backend)

    for name, entry in sorted(records.items()):
        stability = entry.get("stability", "experimental")
        if stability not in STABILITIES:
            errors.append(f"{name}: stability must be one of {', '.join(STABILITIES)}.")
            continue
        if stability != "stable":
            continue
        major = version_key(entry.get("version"))
        if major is not None and major[0] < 1:
            errors.append(f"{name}: a stable endpoint needs version 1.0.0 or higher.")
        if name not in contracts:
            errors.append(f"{name} is stable but has no signature in {CONTRACT}.")
    for name, contract in sorted(contracts.items()):
        check_contract(name, contract, records.get(name), signatures.get(name), changelog, errors)

    runtime = load_json(backend / RUNTIME_FILE, RUNTIME_FILE, errors)
    if runtime is not None and runtime != runtime_deprecations(contracts):
        errors.append(f"{RUNTIME_FILE} must equal the deprecations in {CONTRACT}.")
    return errors


def stable_endpoints(backend: Path) -> list[str]:
    """Return the names of the endpoints the registry marks stable, in name order."""
    try:
        registry = json.loads((backend / REGISTRY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = registry.get("endpoints", []) if isinstance(registry, dict) else []
    return sorted(
        entry["endpoint"]
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("endpoint"), str)
        and entry.get("stability") == "stable"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("backend", type=Path, help="Backend directory")
    args = parser.parse_args()
    errors = check(args.backend)
    for error in errors:
        print(error, file=sys.stderr)
    if not errors:
        stable = stable_endpoints(args.backend)
        print(f"{CONTRACT} matches every stable endpoint. Stable endpoints: {len(stable)}.")
        for name in stable:
            print(f"- {name}")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
