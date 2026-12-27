#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Contract status versus deployment check (CC-P200).

`docs/contracts.md` lists every contract with a status. `STATUS_ACTIVE` means the contract's
routes run in code and reach users. Some contracts are served by their own process instead of a
Frappe app. Such a contract may only carry `STATUS_ACTIVE` while a compose file starts its service.
Otherwise its status must be `STATUS_NOT_DEPLOYED`.

Standard library only, so `deploy/tests` runs without third-party packages.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
import re
import sys

DEPLOY_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEPLOY_DIR.parent
CONTRACTS_DOC = REPO_ROOT / "docs" / "contracts.md"
COMPOSE_DIR = DEPLOY_DIR / "compose"

STATUS_ACTIVE = "Etkin"
STATUS_NOT_DEPLOYED = "Dağıtımda yok"
KNOWN_STATUSES = frozenset({STATUS_ACTIVE, STATUS_NOT_DEPLOYED})

# Contracts whose routes are served by a separate process, mapped to the compose service that
# must run it. A Frappe app contract runs inside the tenant or Press services and is not listed.
SERVICE_CONTRACTS: Mapping[str, str] = {
    "identity_sync.openapi.yaml": "identity-sync",
    "account_api.openapi.json": "account-api",
}

CONTRACT_ROW = re.compile(r"^\| `contracts/([^`]+)` \| ([^|]+) \| ([^|]+) \|$", re.MULTILINE)
TOP_LEVEL_KEY = re.compile(r"^([A-Za-z0-9_.-]+):")
SERVICE_KEY = re.compile(r"^  ([A-Za-z0-9_.-]+):")


class ContractDeploymentError(ValueError):
    """Raised when a contract status does not match the deployment."""


@dataclass(frozen=True)
class ContractRow:
    path: str
    owner: str
    status: str


def parse_contract_table(source: str) -> dict[str, ContractRow]:
    """Return the owner table of `docs/contracts.md`, keyed by contract file name."""
    rows: dict[str, ContractRow] = {}
    for path, owner, status in CONTRACT_ROW.findall(source):
        rows[path] = ContractRow(path=path, owner=owner.strip(), status=status.strip())
    return rows


def compose_service_names(source: str) -> set[str]:
    """Return the service names declared under the top-level `services:` key of a compose file."""
    names: set[str] = set()
    in_services = False
    for line in source.splitlines():
        top = TOP_LEVEL_KEY.match(line)
        if top:
            in_services = top.group(1) == "services"
            continue
        if in_services:
            service = SERVICE_KEY.match(line)
            if service:
                names.add(service.group(1))
    return names


class ContractDeploymentCheck:
    """Compare contract statuses with the services the compose files start."""

    def __init__(
        self,
        read_contracts_doc: Callable[[], str],
        read_compose_files: Callable[[], Iterable[str]],
        service_contracts: Mapping[str, str] = SERVICE_CONTRACTS,
    ) -> None:
        self._read_contracts_doc = read_contracts_doc
        self._read_compose_files = read_compose_files
        self._service_contracts = dict(service_contracts)

    def deployed_services(self) -> set[str]:
        services: set[str] = set()
        for source in self._read_compose_files():
            services |= compose_service_names(source)
        return services

    def problems(self) -> list[str]:
        rows = parse_contract_table(self._read_contracts_doc())
        services = self.deployed_services()
        problems: list[str] = []
        for path, row in sorted(rows.items()):
            if row.status not in KNOWN_STATUSES:
                problems.append(f"{path}: unknown status {row.status!r}")
        for path, service in sorted(self._service_contracts.items()):
            row = rows.get(path)
            if row is None:
                problems.append(f"{path}: missing from the contract table")
                continue
            deployed = service in services
            if row.status == STATUS_ACTIVE and not deployed:
                problems.append(
                    f"{path}: status is {STATUS_ACTIVE!r} but no compose file starts service {service!r}"
                )
            elif row.status == STATUS_NOT_DEPLOYED and deployed:
                problems.append(
                    f"{path}: status is {STATUS_NOT_DEPLOYED!r} but compose starts service {service!r}"
                )
        return problems

    def validate(self) -> None:
        problems = self.problems()
        if problems:
            raise ContractDeploymentError("; ".join(problems))


def file_reader(path: Path) -> Callable[[], str]:
    return lambda: path.read_text(encoding="utf-8")


def compose_reader(directory: Path) -> Callable[[], list[str]]:
    return lambda: [path.read_text(encoding="utf-8") for path in sorted(directory.glob("*.yaml"))]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--contracts-doc", type=Path, default=CONTRACTS_DOC)
    parser.add_argument("--compose-dir", type=Path, default=COMPOSE_DIR)
    args = parser.parse_args(argv)
    check = ContractDeploymentCheck(file_reader(args.contracts_doc), compose_reader(args.compose_dir))
    problems = check.problems()
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
