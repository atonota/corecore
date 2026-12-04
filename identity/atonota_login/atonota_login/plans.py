# SPDX-License-Identifier: MIT
"""Paid plan check of the "open-paid-plan" action (G-166, AJA-18).

The plan decision (AJA-18) is kept in ``policy/plans.json``:

- Starter costs 49 US dollars a month. Growth costs 199 US dollars a month. These are the prices
  of the sign-in product, decided on 2 December 2026 (G-166, AJA-5993).
- Enterprise has no price. The screen text source is "Contact us for pricing."; the Turkish screen
  says "Fiyat için bize ulaşın" (translation file). A person opens an Enterprise tenant, so a
  customer cannot choose it here.
- Prices are kept in US dollars only. The lira amount belongs to the rate task (AJA-581).

``judge`` checks the plan first. Then it asks the action policy (``decision.py``), which needs
membership and a payment card proof. The server, not the caller, gives the "pricing-decision"
proof: it exists only for a known self-service plan with a price. A plan without a price gives
"configuration_required" and a task for the product owner (G-167).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Mapping, Optional

from atonota_login import decision

PLANS_FILE = Path(__file__).resolve().parent / "policy" / "plans.json"
ACTION = "open-paid-plan"
CURRENCY = "USD"
PRICE_OWNER = "product-owner"
PRICING_EVIDENCE = "pricing-decision"
# The pricing proof holds for the moment of one check only. The final step checks again.
SNAPSHOT = timedelta(microseconds=1)
FILE_KEYS = {"currency", "plans"}
PLAN_KEYS = {"id", "monthlyUsd", "selfService", "priceText"}
# A person opens these plans (AJA-18). The file cannot make them self-service.
PERSON_OPENED_PLANS = {"enterprise"}


class PlanError(ValueError):
    """The plan file breaks a rule."""


@dataclass(frozen=True)
class Plan:
    id: str
    monthly_usd: Optional[int]
    self_service: bool
    price_text: Optional[str]


def _plan(plan_entry: object) -> Plan:
    if not isinstance(plan_entry, dict) or set(plan_entry) != PLAN_KEYS:
        raise PlanError(f"A plan must have exactly these keys: {', '.join(sorted(PLAN_KEYS))}.")
    plan_id, price = plan_entry["id"], plan_entry["monthlyUsd"]
    self_service, text = plan_entry["selfService"], plan_entry["priceText"]
    if not isinstance(plan_id, str) or not plan_id:
        raise PlanError("A plan needs an id.")
    if not isinstance(self_service, bool):
        raise PlanError(f"Plan {plan_id}: selfService must be true or false.")
    if self_service and plan_id in PERSON_OPENED_PLANS:
        raise PlanError(f"Plan {plan_id}: a person opens this plan, so it cannot be self-service.")
    if self_service:
        # None means the price is not decided yet. That keeps the plan closed (G-167).
        if price is not None and (isinstance(price, bool) or not isinstance(price, int) or price <= 0):
            raise PlanError(f"Plan {plan_id}: the monthly price must be whole dollars above zero.")
        if text is not None:
            raise PlanError(f"Plan {plan_id}: a self-service plan shows its price, not a text.")
    else:
        if price is not None:
            raise PlanError(f"Plan {plan_id}: a plan a person opens has no price.")
        if not isinstance(text, str) or not text.strip():
            raise PlanError(f"Plan {plan_id}: a plan without a price needs its screen text.")
    return Plan(plan_id, price, self_service, text)


class Plans:
    def __init__(self, plan_file: dict):
        if not isinstance(plan_file, dict) or set(plan_file) != FILE_KEYS:
            raise PlanError("The plan file needs exactly 'currency' and 'plans'.")
        if plan_file["currency"] != CURRENCY:
            raise PlanError("Prices are kept in US dollars (USD).")
        if not isinstance(plan_file["plans"], list) or not plan_file["plans"]:
            raise PlanError("The plan file needs a list of plans.")
        self.plans = {}
        for plan_entry in plan_file["plans"]:
            plan = _plan(plan_entry)
            if plan.id in self.plans:
                raise PlanError(f"Plan {plan.id} is listed twice.")
            self.plans[plan.id] = plan
        canonical = json.dumps(plan_file, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.version = hashlib.sha256(canonical).hexdigest()


def load_plans(path: Path = PLANS_FILE) -> Plans:
    try:
        plan_file = json.loads(Path(path).read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as error:
        # A file nested too deep gives RecursionError. It is refused like any other bad file.
        raise PlanError(f"The plan file is not valid JSON ({error.__class__.__name__}).") from None
    except OSError as error:
        raise PlanError(f"The plan file cannot be read ({error.__class__.__name__}).") from None
    return Plans(plan_file)


def _version(policy: decision.Policy, plans: Plans) -> str:
    # One version for both files. A change in either one refuses the final step.
    return hashlib.sha256(f"{policy.version}:{plans.version}".encode("ascii")).hexdigest()


def judge(
    policy: decision.Policy, plans: Plans, plan_id: object, evidence: Mapping[str, object], now: datetime
) -> decision.Result:
    """Judge "open-paid-plan" for one plan. ``evidence`` is what the server holds now."""
    version = _version(policy, plans)
    plan = plans.plans.get(plan_id) if isinstance(plan_id, str) else None
    if plan is None:
        return decision.Result(decision.DENIED, ACTION, version, ("unknown-plan",))
    subject = plan.id
    if not plan.self_service:
        return decision.Result(decision.DENIED, ACTION, version, ("not-self-service",), subject=subject)
    if not isinstance(evidence, Mapping):
        return decision.Result(decision.DENIED, ACTION, version, ("bad-evidence",), subject=subject)
    # A caller's own pricing proof is dropped. The server gives it only for a plan with a price.
    server = {key: proof for key, proof in evidence.items() if key != PRICING_EVIDENCE}
    if plan.monthly_usd is not None:
        server[PRICING_EVIDENCE] = {"status": "valid", "expiresAt": (now + SNAPSHOT).isoformat()}
    policy_decision = policy.evaluate(ACTION, server, now)
    if plan.monthly_usd is None:
        # Every empty value gives its task in the same answer: the price first, then empty rules.
        task = {"rule": f"plan-price-{plan.id}", "owner": PRICE_OWNER, "action": ACTION}
        rule_tasks = (
            policy_decision.owner_tasks
            if policy_decision.status == decision.CONFIGURATION_REQUIRED
            else ()
        )
        return decision.Result(
            decision.CONFIGURATION_REQUIRED,
            ACTION,
            version,
            ("configuration-required",),
            (task, *rule_tasks),
            subject=subject,
        )
    return replace(policy_decision, policy_version=version, subject=subject)


def confirm(
    policy: decision.Policy,
    plans: Plans,
    earlier: decision.Result,
    plan_id: object,
    evidence: Mapping[str, object],
    now: datetime,
) -> decision.Result:
    """Final step: the earlier result must be for this plan and these files, and still hold."""
    version = _version(policy, plans)
    if earlier.status != decision.READY or earlier.action != ACTION or earlier.subject != plan_id:
        return decision.Result(decision.DENIED, ACTION, version, ("result-not-for-this-action",))
    if earlier.policy_version != version:
        return decision.Result(decision.DENIED, ACTION, version, ("policy-changed",))
    return judge(policy, plans, plan_id, evidence, now)
