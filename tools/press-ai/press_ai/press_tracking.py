# SPDX-License-Identifier: MIT
"""Outcome tracking probes for executed Press proposals.

`TRACKERS` verifies real Press state (`in_progress`, `succeeded`, `failed`, `no_op` or `unknown`)
without retrying any mutation.
"""
from __future__ import annotations

import datetime as _dt

from . import triage
from .press_mutations import TRACK_JOB_TYPE, deploy_info_app, release_error_logs
from .press_preconditions import app_names
from .press_reads import (
    dict_rows,
    read_agent_job,
    read_build,
    read_candidate_doc,
    read_group,
    read_group_apps,
    read_installed_apps,
    read_site,
    read_site_jobs,
)
from .util import parse_iso

_SITE_JOB_WINDOW = _dt.timedelta(minutes=10)


def _elapsed(ctx, outcome) -> _dt.timedelta:
    return ctx.clock() - parse_iso(outcome["executed_at"])


def _track_release_group(ctx, client, record, outcome):
    params = record["params"]
    name = (outcome.get("references") or {}).get("release_group") or params.get("release_group")
    if not name:
        return "unknown", {"note": "Press did not return the group name"}
    group = read_group(client, name)
    apps = read_group_apps(client, name)
    if record["operation"] == "release_group.add_app":
        match = [a for a in apps if (a.get("app") or a.get("name")) == params["app"]]
        if not match:
            return "failed", {"group": name, "note": "app is not in the group after the call"}
        source = match[0].get("source")
        if source and source != params["source"]:
            return "unknown", {"group": name, "source_in_group": source, "expected": params["source"]}
        return "succeeded", {"group": name, "app": match[0]}
    expected = (record.get("authority") or {}).get("team")
    if expected and group.get("team") and group.get("team") != expected:
        return "failed", {"group": group, "configured_team": expected,
                          "note": "The group was created under another team (Press team fallback); a human decides."}
    return "succeeded", {"group": group, "apps": [a.get("app") or a.get("name") for a in apps],
                         "note": "Group exists. No bench is deployed until build and deploy succeed separately."}


def _track_app_release(ctx, client, record, outcome):
    before = (outcome.get("snapshot") or {}).get("deploy_information") or {}
    after = deploy_info_app(client, record["params"])
    if not after:
        return "unknown", {"note": "app not found in deploy information", "before": before}
    changed = (after.get("next_release") != before.get("next_release")
               or after.get("update_available") != before.get("update_available"))
    if changed:
        return "succeeded", {"before": before, "after": after}
    if _elapsed(ctx, outcome) < _dt.timedelta(minutes=2):
        return "in_progress", {"before": before, "after": after, "note": "release may still be created"}
    row = next((a for a in read_group_apps(client, record["params"]["release_group"])
                if (a.get("app") or a.get("name")) == record["params"]["app"]), {})
    if row.get("last_github_poll_failed"):
        return "failed", {"before": before, "after": after, "last_github_poll_failed": True,
                          "note": "Press could not poll the source; create_release returned without a release "
                                  "(the error is logged as 'Create Release Error'). Fix source access first."}
    logs_before = (outcome.get("snapshot") or {}).get("release_error_logs")
    if logs_before is None:
        return "unknown", {"before": before, "after": after, "note": "No new release visible and Create Release Error "
                                                                     "logs cannot be read by this principal."}
    new_logs = sorted(set(release_error_logs(client, record["params"]) or []) - set(logs_before))
    if new_logs:
        return "failed", {"before": before, "after": after, "create_release_errors": new_logs,
                          "note": "create_release failed and Press logged it; read error_log.list for these entries."}
    return "no_op", {"before": before, "after": after, "last_github_poll_failed": False,
                     "note": "No new release and no new Create Release Error; the source may already be at its "
                             "latest commit."}


def _track_candidate(ctx, client, record, outcome):
    name = (outcome.get("references") or {}).get("created")
    if not name:
        return "unknown", {"note": "Press did not return the candidate name"}
    candidate = read_candidate_doc(client, name)
    missing = [a.get("app") for a in candidate["apps"] if not a.get("release") or not a.get("hash")]
    evidence = {"candidate": candidate["name"], "group": candidate["group"], "apps": candidate["apps"],
                "builds": candidate["builds"]}
    if missing:
        evidence["warning"] = f"Apps without release/hash: build.start will refuse: {missing}"
    return "succeeded", evidence


def _track_build(ctx, client, record, outcome):
    refs = outcome.get("references") or {}
    name = refs.get("created")
    if not name or refs.get("press_reported_error"):
        return "failed" if refs.get("press_reported_error") else "unknown", {"references": refs}
    build_classification = triage.classify(read_build(ctx, client, name), ctx.redactor)
    return {"in_progress": "in_progress", "succeeded": "succeeded", "failed": "failed"}.get(
        build_classification["state"], "unknown"), {"build": name, "triage": build_classification}


def _track_deploy(ctx, client, record, outcome):
    refs = outcome.get("references") or {}
    name = refs.get("created")
    build = read_build(ctx, client, record["params"]["build"])
    if not name:
        rows = dict_rows(client.get_list("Deploy", {"candidate": build.get("deploy_candidate")},
                                         ["name", "status", "creation"], 5))
        if not rows:
            return "failed", {"note": "Press returned no Deploy and none exists for the candidate; read Error Log "
                                      "('Deploy Creation Error')."}
        name = rows[0]["name"]
    client.get_one("Deploy", name, ["name", "group", "candidate", "creation"])
    # The expected servers are the Deploy Bench rows; at @ebf3e22 Deploy Bench.bench is linked to the New Bench Queue.
    # As the queue is processed, a Bench (candidate field) and a New Bench job are created step by step on each server.
    rows = dict_rows(client.children("Deploy", "Deploy Bench", name, ["server", "bench"]))
    queue_names = [r.get("bench") for r in rows if r.get("bench")]
    queues = {q.get("name"): q for q in dict_rows(client.get_list(
        "New Bench Queue", {"name": ["in", queue_names]}, ["name", "status", "bench"], 50))} if queue_names else {}
    bench_names = [q.get("bench") for q in queues.values() if q.get("bench")]
    benches = {b.get("name"): b for b in dict_rows(client.get_list(
        "Bench", {"name": ["in", bench_names]}, ["name", "status", "server", "build"], 50))} if bench_names else {}
    approved = (((record.get("preview") or {}).get("impact") or {}).get("artifact") or {}).get("servers") or {}
    servers = []
    for row in rows:
        queue = queues.get(row.get("bench")) or {}
        # Only the bench this deploy's queue points to is counted; not another bench of the same candidate.
        bench = benches.get(queue.get("bench")) if queue.get("bench") else None
        job = None
        if bench:
            jobs = dict_rows(client.get_list("Agent Job", {"bench": bench.get("name"), "job_type": "New Bench"},
                                             ["name", "status"], 1))
            job = jobs[0] if jobs else None
        expected_build = (approved.get(row.get("server")) or {}).get("deploys_build")
        servers.append({"server": row.get("server"), "queue": row.get("bench"), "queue_status": queue.get("status"),
                        "bench": (bench or {}).get("name"), "bench_status": (bench or {}).get("status"),
                        "bench_build": (bench or {}).get("build"), "approved_build": expected_build,
                        "artifact_matches": (None if not bench or not expected_build
                                             else (bench or {}).get("build") == expected_build),
                        "new_bench_job": job})
    evidence = {"deploy": name, "expected_servers": [r.get("server") for r in rows], "benches": servers}
    if not rows:
        return "unknown", dict(evidence, note="Deploy has no Deploy Bench rows; a human must inspect Press")
    if any(s["artifact_matches"] is False for s in servers):
        return "failed", dict(evidence, note="A bench was built from a different build than the approved artifact.")
    if any(s["queue_status"] == "Failure" or s["bench_status"] in ("Broken", "Archived")
           or (s["new_bench_job"] or {}).get("status") in ("Failure", "Delivery Failure") for s in servers):
        return "failed", evidence
    if all(s["bench_status"] == "Active" and (s["new_bench_job"] or {}).get("status") == "Success"
           and s["artifact_matches"] is not False for s in servers):
        return "succeeded", dict(evidence, note="Bench Active on every expected server is not site success; check "
                                                "sites separately.")
    return "in_progress", dict(evidence, note="Waiting for every expected server's bench and New Bench job.")


def _track_site_job(ctx, client, record, outcome):
    params = record["params"]
    expected = TRACK_JOB_TYPE[record["operation"]]
    before = set((outcome.get("snapshot") or {}).get("job_names") or [])
    jobs = read_site_jobs(client, params["site"], 20)
    new = [j for j in jobs if j["name"] not in before and j.get("job_type") == expected]
    if not new:
        if record["operation"] == "site.install_app":
            installed = app_names(read_installed_apps(client, params["site"]))
            if params["app"] in installed:
                return "no_op", {"note": "No new job, app already installed (Press returns without a job)."}
        if _elapsed(ctx, outcome) < _SITE_JOB_WINDOW:
            return "in_progress", {"note": f"No new '{expected}' job visible yet"}
        return "unknown", {"note": f"No new '{expected}' job appeared within {int(_SITE_JOB_WINDOW.total_seconds() // 60)} minutes; a human must inspect Press. "
                                   "Do not retry."}
    if len(new) > 1:
        return "unknown", {"candidates": new,
                           "note": f"More than one new '{expected}' job appeared (a scheduled job may have started); this "
                                   "execution's job cannot be identified. A human must inspect."}
    job = new[0]
    evidence = {"job": job}
    status = job.get("status")
    if status in ("Pending", "Running", "Undelivered"):
        return "in_progress", evidence
    if status != "Success":
        return "failed", evidence
    site = read_site(client, params["site"])
    evidence["site_status"] = site.get("status")
    if record["operation"] == "site.install_app":
        installed = app_names(read_installed_apps(client, params["site"]))
        evidence["app_installed"] = params["app"] in installed
        if not evidence["app_installed"]:
            return "unknown", evidence
    if site.get("status") != "Active":
        return "unknown", dict(evidence, note="Job Success but site is not Active")
    return "succeeded", evidence


def _track_agent_job(ctx, client, record, outcome):
    name = (outcome.get("references") or {}).get("created")
    if not name:
        return "unknown", {"note": "no job reference"}
    job = read_agent_job(ctx, client, {"job": name})
    status = job.get("status")
    state = {"Success": "succeeded", "Failure": "failed", "Delivery Failure": "failed"}.get(
        status, "in_progress" if status in ("Pending", "Running", "Undelivered") else "unknown")
    return state, {"job": job}


TRACKERS = {
    "track.release_group": _track_release_group,
    "track.app_release": _track_app_release,
    "track.candidate": _track_candidate,
    "track.build": _track_build,
    "track.deploy": _track_deploy,
    "track.site_job": _track_site_job,
    "track.site_backup": _track_site_job,
    "track.agent_job": _track_agent_job,
}
