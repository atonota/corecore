"""Press operations: read, proposal, approved execution and tracking.

`READS` and `MUTATIONS` exposed here are the code allow list: the model can only call the operation IDs there,
with the schema defined there and the requests built there. The contract (contracts/) documents and carries status;
the only thing that makes a new call executable is the code in `press_reads`, `press_preconditions`,
`press_mutations`, `press_tracking` and this facade.

Source: frappe/press @ebf3e2272dc386e9ceb5e064d6c911d7e2adb7c9 (paths/lines in the contract). The installed Press
version may differ; if an endpoint does not exist the error comes back as `press_not_found`, and no result is invented.
"""
from __future__ import annotations

from . import triage
from .errors import (
    ApprovalError,
    ConfigError,
    KitError,
    PreconditionError,
    PressError,
    PressTimeout,
)
from .press_mutations import MUTATIONS, Mutation
from .press_preconditions import (
    PRECONDITIONS,
    Checks,
    backup_age_verdict,
    verify_backup_recency,
)
from .press_reads import (
    APP,
    BOOL,
    BOTH,
    DOCNAME,
    LIMIT,
    OPERATOR,
    READS,
    SITE,
    TEAM,
    ReadOp,
    https_probe,
    object_schema,
    read,
)
from .press_reads import dict_rows as _dict_rows
from .press_reads import pick_fields as _pick_fields
from .press_reads import read_build as _read_build
from .press_reads import read_candidate_doc as _read_candidate_doc
from .press_tracking import TRACKERS
from .redaction import envelope
from .schema import validate
from .util import iso

__all__ = [
    "APP",
    "BOOL",
    "BOTH",
    "DOCNAME",
    "LIMIT",
    "MUTATIONS",
    "OPERATOR",
    "PRECONDITIONS",
    "READS",
    "SITE",
    "TEAM",
    "TRACKERS",
    "TRIAGE_SCHEMA",
    "Checks",
    "Mutation",
    "ReadOp",
    "backup_age_verdict",
    "https_probe",
    "implemented_schemas",
    "object_schema",
    "press_execute",
    "press_propose",
    "press_read",
    "press_track",
    "press_triage_build",
    "read",
    "verify_backup_recency",
]


def _contract_excerpt(ctx, op_id) -> dict:
    try:
        op = ctx.contract.operation(op_id)
    except KitError:
        return {"contract": "missing"}
    return {key: op.get(key) for key in ("title", "side_effects", "success", "failure", "status") if key in op}


def press_read(ctx, args):
    op_id = args["operation"]
    params = args.get("params") or {}
    if op_id == "build.triage":
        raise KitError("Use press_triage_build for build.triage", code="wrong_tool")
    op = READS.get(op_id)
    if op is None:
        kind = "mutation (use press_propose)" if op_id in MUTATIONS else "not executable by this server"
        raise KitError(f"Operation {op_id} is a {kind}", code="not_a_read",
                       details={"contract": _contract_excerpt(ctx, op_id)})
    validate(params, op.schema)
    client = ctx.press()
    if client.principal not in op.principals:
        raise ConfigError("{} needs the {} principal".format(op_id, "/".join(op.principals)), code="wrong_principal")
    operation_payload = op.fn(ctx, client, params)
    return {"operation": op_id, "principal": client.principal, "result": envelope(operation_payload, ctx.redactor)}


def press_triage_build(ctx, args):
    client = ctx.press()
    if bool(args.get("build")) == bool(args.get("candidate")):
        raise KitError("Give exactly one of build or candidate", code="invalid_params")
    if args.get("build"):
        build = _read_build(ctx, client, args["build"])
    elif client.principal == "operator":
        candidate = _read_candidate_doc(client, args["candidate"])
        builds = candidate["builds"]
        if not builds:
            return {"state": "not_started", "classification": "no_build",
                    "explanation": "The candidate has no build yet.", "candidate": candidate["name"]}
        build = _read_build(ctx, client, builds[0]["name"])
    else:
        candidate_record = client.call("press.api.bench.candidate", {"name": args["candidate"]}) or {}
        build = {"name": None, "status": candidate_record.get("status"),
                 "build_steps": _dict_rows(candidate_record.get("build_steps"))}
    build_classification = triage.classify(build, ctx.redactor)
    if client.principal == "operator" and build.get("name") and build_classification.get("state") == "failed":
        try:
            logs = client.get_list("Error Log", {"reference_name": build["name"]},
                                   ["name", "creation", "method"], 5)
            build_classification["error_logs"] = _dict_rows(logs)
            build_classification["error_logs_note"] = "Read the text with press_read error_log.list include_text=true."
        except (PressError, PressTimeout) as error:
            build_classification["error_logs"] = {"unavailable": error.code}
    return {"operation": "build.triage", "principal": client.principal,
            "result": envelope(build_classification, ctx.redactor)}


def _authority(ctx) -> dict:
    press = ctx.config.press
    authority = {"base_host": press.host, "principal": press.principal, "team": press.team}
    if press.identity != "own_user":
        # Older own_user proposals keep their authority. Other modes also bind the identity and, for a
        # delegated grant, the exact user.
        authority["identity"] = press.identity
    if press.identity == "delegated":
        authority["user"] = ctx.delegated_user()
    return authority


def _require_enabled(ctx, op_id):
    if op_id not in MUTATIONS:
        raise KitError(f"{op_id} is not executable by this server", code="not_executable",
                       details={"contract": _contract_excerpt(ctx, op_id)})
    if ctx.config.press is None:
        raise ConfigError("Press is not configured")
    if op_id not in ctx.config.press.enabled_mutations:
        raise ConfigError(f"{op_id} is not in press.enabled_mutations; a human must enable it in the config file", code="mutation_disabled")
    return MUTATIONS[op_id]


def _run_checks(ctx, client, mutation, params, proposal_id=None):
    checks = Checks(ctx, client, params)
    checks.cache.update(_target=mutation.target(params), _operation=mutation.id, _proposal_id=proposal_id)
    results = checks.run(mutation.preconditions)
    return checks, results


def press_propose(ctx, args):
    op_id = args["operation"]
    params = args.get("params") or {}
    mutation = _require_enabled(ctx, op_id)
    validate(params, mutation.schema)
    client = ctx.press()
    if client.principal not in mutation.principals:
        raise ConfigError("{} needs the {} principal".format(op_id, "/".join(mutation.principals)),
                          code="wrong_principal")
    checks, results = _run_checks(ctx, client, mutation, params)
    failed = [r for r in results if r["ok"] is not True]
    if failed:
        raise PreconditionError("Preconditions not met; nothing was proposed", details={"checks": results})
    request = mutation.request(params)
    preview = {"checks": results, "impact": ctx.redactor.redact_payload(mutation.impact(checks)),
               "contract": _contract_excerpt(ctx, op_id),
               "track": mutation.track, "outcome_rule": "Execution returns 'accepted'. Only press_track can report "
                                                        "success, from Press state."}
    record = ctx.store.create("press", op_id, _authority(ctx), mutation.target(params), params, request, preview,
                              mutation.approval, mutation.confirm(params, checks) if mutation.confirm else None)
    return {"proposal_id": record["id"], "state": "pending", "digest12": record["digest"][:12],
            "approval_level": record["approval_level"], "expires_at": record["expires_at"],
            "preview": envelope(preview, ctx.redactor), "request": request,
            "human_approval_command": _approval_command(record["id"]),
            "note": "Nothing was executed. A human must approve this exact proposal in a separate terminal."}


def _approval_command(proposal_id):
    from .proposals import approval_command
    return approval_command(proposal_id)


def press_execute(ctx, args):
    record = ctx.store.require_approved(args["proposal_id"], "press")
    mutation = _require_enabled(ctx, record["operation"])
    if record["authority"] != _authority(ctx):
        raise ApprovalError("Proposal was made for a different Press host, principal or team", code="authority_changed")
    validate(record["params"], mutation.schema)
    if record["request"] != mutation.request(record["params"]):
        raise ApprovalError("Stored request does not match the operation", code="state_tampered")
    client = ctx.press()
    # One execution per (operation, target): preconditions are read again under the lock (see ProposalStore).
    lock = ctx.store.acquire_target_lock(record["operation"], record["target"], record["id"])
    try:
        checks, results = _run_checks(ctx, client, mutation, record["params"], record["id"])
        failed = [r for r in results if r["ok"] is not True]
        if failed:
            raise PreconditionError("Preconditions changed since approval; nothing was executed",
                                    details={"checks": results})
        snapshot = mutation.snapshot(checks) if mutation.snapshot else {}
        ctx.store.consume(record["id"])
        request = record["request"]
        outcome = {"executed_at": iso(ctx.clock()), "snapshot": snapshot, "track": mutation.track, "checks": results}
        # Durable trace before the request is sent: even if the process dies the outcome stays 'unknown', and a blind retry is blocked.
        ctx.store.record_outcome(record["id"], dict(outcome, state="unknown", phase="dispatching"))
        try:
            if request["transport"] == "method":
                response = client.call(request["method"], request["args"])
            else:
                response = client.run_doc_method(request["doctype"], request["name"], request["method"],
                                                 request["args"])
            outcome.update(state="accepted", phase="sent",
                           response=ctx.redactor.redact_payload(_compact_response(response)),
                           references=_references(record["operation"], record["params"], response),
                           meaning="Press accepted the request. This is not success; call press_track.")
        except PressTimeout as error:
            outcome.update(state="unknown", phase="sent", error=error.as_dict(),
                           meaning="No answer in time. The change may or may not have happened. Do not retry; "
                                   "call press_track or ask a human to inspect Press.")
        except PressError as error:
            state = "unknown" if (error.http_status or 0) >= 500 or error.kind in ("network", "protocol") else \
                "rejected_by_press"
            outcome.update(state=state, phase="sent", error=error.as_dict(),
                           meaning=("Press refused the request; nothing should have changed."
                                    if state == "rejected_by_press" else
                                    "Press failed while handling the request; the effect is unknown. Do not retry."))
        ctx.store.record_outcome(record["id"], outcome)
    finally:
        ctx.store.release_target_lock(lock)
    return _wrap_result(dict(outcome, proposal_id=record["id"], operation=record["operation"], target=record["target"]),
                        ctx.redactor)


_CONTROL_KEYS = ("proposal_id", "operation", "target", "state", "phase", "track", "executed_at", "meaning", "note",
                 "last_checked_at", "recorded_at", "resolved_by_human", "checks")


def _wrap_result(operation_result, redactor) -> dict:
    """Audit fields stay plain. Everything derived from Press (response, evidence, snapshot, reference, error) goes
    into the envelope. The evidence in `checks` is already enveloped."""
    out = {k: v for k, v in operation_result.items() if k in _CONTROL_KEYS}
    output_fields = {k: v for k, v in operation_result.items() if k not in _CONTROL_KEYS}
    if output_fields:
        out.update(envelope(output_fields, redactor))
    return out


def _compact_response(response):
    if isinstance(response, dict):
        return _pick_fields(response, ("name", "error", "message", "status", "group", "doctype"))
    return response


def _references(op_id, params, response) -> dict:
    refs = {}
    if isinstance(response, dict):
        if isinstance(response.get("message"), str):
            refs["created"] = response["message"]
        if response.get("name"):
            refs["created"] = response["name"]
        if response.get("error"):
            refs["press_reported_error"] = True
    elif isinstance(response, str):
        refs["created"] = response
    refs.update({k: params[k] for k in ("release_group", "deploy_candidate", "build", "site", "app") if k in params})
    if op_id == "release_group.create" and isinstance(response, str):
        refs["release_group"] = response
    return refs


def press_track(ctx, args):
    proposal_id = args["proposal_id"]
    record = ctx.store.load(proposal_id)
    outcome = ctx.store.outcome(proposal_id)
    if outcome is None:
        return {"proposal_id": proposal_id, "state": "not_executed", "proposal": ctx.store.status(proposal_id)}
    if outcome.get("phase") == "consumed_without_outcome" or not outcome.get("executed_at"):
        # consume -> 'dispatching' record -> send order: if there is no record, the request was never sent. The probe does not run or write.
        return {"proposal_id": proposal_id, "operation": record["operation"], "target": record["target"],
                "state": "unknown", "phase": "not_sent",
                "meaning": "Consumed before dispatch; nothing was sent. A human resolves it with server.py resolve."}
    if outcome.get("state") in ("succeeded", "failed", "no_op", "rejected_by_press"):
        return _wrap_result(dict(outcome, note="Final state recorded earlier."), ctx.redactor)
    if record["authority"] != _authority(ctx):
        raise ApprovalError("Proposal was made for a different Press host, principal or team", code="authority_changed")
    client = ctx.press()
    probe = TRACKERS[outcome.get("track") or MUTATIONS[record["operation"]].track]
    try:
        state, evidence = probe(ctx, client, record, outcome)
    except PressTimeout:
        state, evidence = outcome.get("state", "unknown"), {"note": "Press read timed out; state unchanged"}
    except PressError as error:
        state, evidence = outcome.get("state", "unknown"), {"note": "Press read failed", "error": error.as_dict()}
    if outcome.get("state") == "unknown" and state == "in_progress":
        evidence["note"] = "A matching job/record was found after an unknown result."
    updated = dict(outcome, state=state, evidence=ctx.redactor.redact_payload(evidence), last_checked_at=iso(ctx.clock()))
    ctx.store.record_outcome(proposal_id, updated)
    return _wrap_result(dict(updated, proposal_id=proposal_id, operation=record["operation"]), ctx.redactor)


def implemented_schemas() -> dict:
    """Params schema of the operations in the code allow list (must be exactly the same as `params` in the contract)."""
    schemas = {op_id: op.schema for op_id, op in READS.items()}
    schemas.update({op_id: m.schema for op_id, m in MUTATIONS.items()})
    schemas["build.triage"] = TRIAGE_SCHEMA
    return schemas


TRIAGE_SCHEMA = object_schema([], build=DOCNAME, candidate=DOCNAME)
