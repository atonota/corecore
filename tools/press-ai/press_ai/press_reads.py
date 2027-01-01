# SPDX-License-Identifier: MIT
"""Press read operations, schema fragments and record projections.

`READS` holds the read allow list exposed through `press_read`. Helper readers in this module
use explicit field lists so secret fields on Press DocTypes are never requested.
"""
from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.request

from .errors import KitError
from .redaction import truncate

# -- schema fragments ----------------------------------------------------------------------------
DOCNAME = {"type": "string", "minLength": 1, "maxLength": 140, "pattern": r"[A-Za-z0-9][A-Za-z0-9 ._@:()+-]{0,139}"}
APP = {"type": "string", "minLength": 1, "maxLength": 64, "pattern": r"[a-z][a-z0-9_]{0,63}"}
SITE = {"type": "string", "minLength": 4, "maxLength": 253,
        "pattern": r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+"}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 50}
BOOL = {"type": "boolean"}


def object_schema(required=(), **properties) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": properties}


def pick_fields(response_fields, keys) -> dict:
    if not isinstance(response_fields, dict):
        return {}
    return {key: response_fields.get(key) for key in keys if key in response_fields}


def dict_rows(response_payload) -> list:
    return [row for row in response_payload if isinstance(row, dict)] if isinstance(response_payload, list) else []


def redact_tail(ctx, text, limit: int) -> str:
    excerpt, _ = truncate(str(text or ""), limit)
    return ctx.redactor.text(excerpt)


# -- read operations -----------------------------------------------------------------------------
class ReadOp:
    def __init__(self, op_id, principals, schema, fn):
        self.id, self.principals, self.schema, self.fn = op_id, principals, schema, fn


READS = {}


def read(op_id, principals, schema):
    def register(fn):
        READS[op_id] = ReadOp(op_id, principals, schema, fn)
        return fn
    return register


BOTH = ("team", "operator")
OPERATOR = ("operator",)
TEAM = ("team",)

FALLBACK_NOTE = ("Press silently falls back to the user's default team when the user is not a member of the team in "
                 "X-Press-Team (press/utils get_current_team); team mutations require both to match.")


def resolved_team(client) -> str | None:
    """The team Press resolves for this request (press.api.account.current_team); personal fields are not taken."""
    return pick_fields(client.call("press.api.account.current_team"), ("name",)).get("name")


@read("team.context", BOTH, object_schema())
def _team_context(ctx, client, p):
    user = client.call("frappe.auth.get_logged_user", http_method="GET")
    out = {"user": user, "principal": client.principal, "team_header": client.config.team}
    if client.principal == "team":
        team = resolved_team(client)
        out.update(resolved_team=team, team_matches_config=team == client.config.team, note=FALLBACK_NOTE)
    else:
        out.update(resolved_team=None, team_matches_config=None,
                   note="System User requests keep the configured team header; Press does not resolve a team.")
    return out


@read("release_group.list", BOTH, object_schema(limit=LIMIT))
def _release_group_list(ctx, client, p):
    keys = ("name", "title", "version", "status", "team", "enabled", "number_of_sites", "number_of_apps", "creation")
    if client.principal == "team":
        groups = client.call("press.api.bench.all")
    else:
        filters = {"enabled": 1}
        if client.config.team:  # System User sees all teams; narrowed to the configured team.
            filters["team"] = client.config.team
        groups = client.get_list("Release Group", filters, ["name", "title", "version", "team", "enabled",
                                                            "creation"], p.get("limit", 20))
    return [pick_fields(g, keys) for g in dict_rows(groups)][: p.get("limit", 20)]


_GROUP_KEYS = ("name", "title", "team", "version", "status", "public", "no_sites", "creation", "last_updated")
_APP_KEYS = ("name", "app", "title", "source", "branch", "repository", "repository_owner", "repository_url", "hash",
             "release", "update_available", "next_release", "enabled", "last_github_poll_failed")


def read_group(client, name) -> dict:
    return pick_fields(client.call("press.api.bench.get", {"name": name}), _GROUP_KEYS)


def read_group_apps(client, name) -> list:
    return [pick_fields(a, _APP_KEYS) for a in dict_rows(client.call("press.api.bench.apps", {"name": name}))]


@read("release_group.get", BOTH, object_schema(["release_group"], release_group=DOCNAME))
def _release_group_get(ctx, client, p):
    return {"group": read_group(client, p["release_group"]), "apps": read_group_apps(client, p["release_group"])}


@read("release_group.dependencies", BOTH, object_schema(["release_group"], release_group=DOCNAME))
def _release_group_dependencies(ctx, client, p):
    return client.call("press.api.bench.dependencies", {"name": p["release_group"]})


@read("app_source.branches", BOTH, object_schema(["release_group", "app"], release_group=DOCNAME, app=APP))
def _app_source_branches(ctx, client, p):
    return client.call("press.api.bench.branch_list", {"name": p["release_group"], "app": p["app"]})


@read("deploy_candidate.list", BOTH, object_schema(["release_group"], release_group=DOCNAME, limit=LIMIT))
def _candidate_list(ctx, client, p):
    limit = p.get("limit", 10)
    if client.principal == "team":
        candidate_rows = client.call("press.api.bench.candidates", {"filters": {"group": p["release_group"]},
                                                                    "limit_page_length": limit})
        return {"candidates": [pick_fields(c, ("name", "creation", "status", "apps"))
                               for c in dict_rows(candidate_rows)],
                "note": "Deploy Candidate has no status column at frappe/press@ebf3e22; this list's status may "
                        "be stale. Use deploy_candidate.get or build.get for the build status."}
    rows = dict_rows(client.get_list("Deploy Candidate", {"group": p["release_group"]}, ["name", "creation"], limit))
    names = [r["name"] for r in rows if r.get("name")]
    builds = dict_rows(client.get_list("Deploy Candidate Build", {"deploy_candidate": ["in", names or ["__none__"]]},
                                       ["name", "deploy_candidate", "status", "creation"], 100)) if names else []
    for row in rows:
        mine = [b for b in builds if b.get("deploy_candidate") == row.get("name")]
        row["latest_build"] = mine[0] if mine else None
        row["builds"] = len(mine)
    return {"candidates": rows, "note": "A candidate has no status of its own; latest_build carries it."}


_CANDIDATE_APP_FIELDS = ["app", "source", "release", "hash", "idx"]
_BUILD_FIELDS = ["name", "status", "deploy_candidate", "group", "creation", "build_start", "build_end",
                 "build_duration", "retry_count", "manually_failed", "build_error"]
_BUILD_STEP_FIELDS = ["idx", "stage", "step", "stage_slug", "step_slug", "status", "duration", "cached", "output"]


def read_candidate_doc(client, name) -> dict:
    """Operator: candidate rows (app/source/release/hash) and linked builds; with an explicit field list."""
    head = client.get_one("Deploy Candidate", name, ["name", "group", "team", "creation"])
    apps = [pick_fields(a, ("app", "source", "release", "hash")) for a in
            dict_rows(client.children("Deploy Candidate", "Deploy Candidate App", name, _CANDIDATE_APP_FIELDS))]
    builds = client.get_list("Deploy Candidate Build", {"deploy_candidate": name},
                             ["name", "status", "creation", "build_start", "build_end"], 20)
    return {"name": head.get("name"), "group": head.get("group"), "team": head.get("team"),
            "creation": head.get("creation"), "apps": apps, "builds": dict_rows(builds)}


@read("deploy_candidate.get", BOTH, object_schema(["deploy_candidate"], deploy_candidate=DOCNAME))
def _candidate_get(ctx, client, p):
    if client.principal == "operator":
        return read_candidate_doc(client, p["deploy_candidate"])
    candidate_details = client.call("press.api.bench.candidate", {"name": p["deploy_candidate"]})
    out = pick_fields(candidate_details, ("name", "status", "creation", "build_start", "build_end", "build_duration",
                                          "apps", "jobs"))
    out["build_steps"] = [_step(ctx, s) for s in dict_rows((candidate_details or {}).get("build_steps"))]
    out["note"] = "status is the latest build's status (press.api.bench.candidate)"
    return out


def _step(ctx, s) -> dict:
    row = pick_fields(s, ("idx", "stage", "step", "stage_slug", "step_slug", "status", "duration", "cached"))
    row["output_tail"] = redact_tail(ctx, s.get("output"), 600)
    return row


def read_build(ctx, client, name) -> dict:
    if client.principal == "team":
        doc = client.dashboard_get("Deploy Candidate Build", name) or {}
        steps = dict_rows(doc.get("build_steps"))
    else:
        doc = client.get_one("Deploy Candidate Build", name, _BUILD_FIELDS)
        steps = dict_rows(client.children("Deploy Candidate Build", "Deploy Candidate Build Step", name,
                                          _BUILD_STEP_FIELDS))
    out = pick_fields(doc, ("name", "status", "deploy_candidate", "group", "creation", "build_start", "build_end",
                            "build_duration", "retry_count", "deployed", "manually_failed"))
    out["build_error_tail"] = redact_tail(ctx, doc.get("build_error"), 800)
    out["build_steps"] = [dict(_step(ctx, s), output=s.get("output")) for s in steps]
    return out


@read("build.get", BOTH, object_schema(["build"], build=DOCNAME))
def _build_get(ctx, client, p):
    build = read_build(ctx, client, p["build"])
    for step in build["build_steps"]:
        step.pop("output", None)
    return build


_DEPLOY_INFO_KEYS = ("deploy_in_progress", "has_running_release_pipeline", "bench_creation_underway", "last_deploy",
                     "update_available")


def read_deploy_information(client, group) -> dict:
    """ReleaseGroup.deploy_information (press.api.bench.deploy_information): deploy_in_progress covers the last build,
    the benches of that build and in-place update jobs. press.api.bench.deploy_status looks only at the Release
    Pipeline. A Desk or press-ai build opens no pipeline, so that call misses the busy state."""
    deployment_details = client.call("press.api.bench.deploy_information", {"name": group})
    return deployment_details if isinstance(deployment_details, dict) else {}


_BENCH_BUSY = ["Pending", "Installing"]


def read_group_activity(client, group) -> dict:
    """Deploy or bench work in progress in the group. Besides deploy_information the benches are read directly:
    Press's last_benches_info compares Bench.candidate with the build name (release_group.py) and misses bench
    creation. bench_creation_underway is computed only when a Release Pipeline exists."""
    deployment_details = read_deploy_information(client, group)
    out = pick_fields(deployment_details, ("deploy_in_progress", "has_running_release_pipeline",
                                           "bench_creation_underway", "last_deploy"))
    if client.principal == "operator":
        out["benches_in_progress"] = dict_rows(client.get_list(
            "Bench", {"group": group, "status": ["in", _BENCH_BUSY]}, ["name", "status", "server", "candidate"], 20))
        out["queued_bench_creations"] = dict_rows(client.get_list(
            "New Bench Queue", {"group": group, "status": "Queued"}, ["name", "status"], 20))
    else:
        out["benches_in_progress"] = [pick_fields(b, ("name", "status")) for b in dict_rows(
            client.call("press.api.bench.versions", {"name": group})) if b.get("status") in _BENCH_BUSY]
        out["queued_bench_creations"] = None
        out["note"] = ("A team principal cannot read New Bench Queue; a deploy whose benches are not created yet is "
                       "invisible.")
    out["busy"] = bool(out.get("deploy_in_progress") or out.get("has_running_release_pipeline")
                       or out.get("bench_creation_underway") or out["benches_in_progress"]
                       or out["queued_bench_creations"])
    return out


@read("deploy.status", BOTH, object_schema(["release_group"], release_group=DOCNAME))
def _deploy_status(ctx, client, p):
    group = p["release_group"]
    deployment_details = read_deploy_information(client, group)
    out = pick_fields(deployment_details, _DEPLOY_INFO_KEYS)
    activity = read_group_activity(client, group)
    out.update(busy=activity["busy"], benches_in_progress=activity["benches_in_progress"],
               queued_bench_creations=activity["queued_bench_creations"])
    if client.principal == "team":
        out["benches"] = [pick_fields(b, ("name", "status")) for b in dict_rows(
            client.call("press.api.bench.versions", {"name": group}))]
    else:
        out["benches"] = dict_rows(client.get_list("Bench", {"group": group, "status": ["not in", ["Archived"]]},
                                                   ["name", "status", "server", "candidate", "build", "creation"], 20))
    out["note"] = ("busy = deploy_in_progress, a running Release Pipeline, bench creation, a Pending/Installing bench "
                   "or (operator) a queued bench creation. Build, bench and site states are separate; an Active bench "
                   "is not site success.")
    return out


@read("bench.list", BOTH, object_schema(["release_group"], release_group=DOCNAME))
def _bench_list(ctx, client, p):
    return client.call("press.api.bench.versions", {"name": p["release_group"]})


@read("site.create_options", BOTH, object_schema(["release_group"], release_group=DOCNAME))
def _site_create_options(ctx, client, p):
    return client.call("press.api.site.get_new_site_options", {"group": p["release_group"]})


_SITE_KEYS = ("name", "host_name", "status", "group", "team", "server", "frappe_version", "latest_frappe_version",
              "setup_wizard_complete", "pending_for_long", "archive_failed", "site_migration", "version_upgrade")


def read_site(client, name) -> dict:
    site_record = client.call("press.api.site.get", {"name": name}) or {}
    out = pick_fields(site_record, _SITE_KEYS)
    site_info = site_record.get("info") if isinstance(site_record.get("info"), dict) else {}
    out["info"] = pick_fields(site_info, ("created_on", "last_deployed", "auto_updates_enabled"))
    return out


def read_installed_apps(client, name) -> list:
    rows = client.call("press.api.site.installed_apps", {"name": name})
    return [pick_fields(a, ("app", "name", "title", "branch", "hash", "release", "version")) for a in dict_rows(rows)]


@read("site.get", BOTH, object_schema(["site"], site=SITE))
def _site_get(ctx, client, p):
    return {"site": read_site(client, p["site"]), "installed_apps": read_installed_apps(client, p["site"])}


def read_site_jobs(client, site, limit=20) -> list:
    rows = client.call("press.api.site.jobs", {"filters": {"site": site}, "limit_page_length": limit})
    return [pick_fields(j, ("name", "job_type", "status", "creation", "start", "end", "duration"))
            for j in dict_rows(rows)]


@read("site.jobs", BOTH, object_schema(["site"], site=SITE, limit=LIMIT))
def _site_jobs_read(ctx, client, p):
    return {"jobs": read_site_jobs(client, p["site"], p.get("limit", 20)),
            "note": "Press shows Undelivered jobs as Pending in this list."}


@read("site.https_check", BOTH, object_schema(["site"], site=SITE))
def _site_https_check(ctx, client, p):
    # Requests go only to a site this principal can see in Press (never to an arbitrary host).
    site = read_site(client, p["site"])
    if site.get("name") != p["site"]:
        raise KitError("Press did not confirm this site for the configured principal", code="press_not_found")
    return https_probe(p["site"], ctx.https_timeout)


def https_probe(host: str, timeout: float) -> dict:
    """Two GET requests with TLS verification on: Frappe `ping` and `/login`. Redirects are not followed and no content is returned."""
    context = ssl.create_default_context()
    probe_report = {"host": host, "tls_verification": "enabled"}
    try:
        with socket.create_connection((host, 443), timeout=timeout) as raw, context.wrap_socket(
            raw, server_hostname=host
        ) as tls:
            cert = tls.getpeercert() or {}
            probe_report["tls_valid"] = True
            probe_report["certificate"] = {"not_after": cert.get("notAfter"),
                                           "issuer": dict(x[0] for x in cert.get("issuer", ()) if x)}
            probe_report["tls_version"] = tls.version()
    except ssl.SSLError as error:
        probe_report.update(tls_valid=False, error="TLS verification failed: " + type(error).__name__)
        return probe_report
    except OSError as error:
        probe_report.update(tls_valid=None, error="Connection failed: " + type(error).__name__)
        return probe_report
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), _NoFollow())
    for key, path in (("ping", "/api/method/ping"), ("login_page", "/login")):
        try:
            with opener.open(urllib.request.Request("https://" + host + path, method="GET"), timeout=timeout) as resp:
                body = resp.read(4096)
                entry = {"http_status": resp.status}
                if key == "ping":
                    try:
                        entry["message"] = json.loads(body.decode("utf-8")).get("message")
                    except (ValueError, AttributeError):
                        entry["message"] = None
                probe_report[key] = entry
        except urllib.error.HTTPError as error:
            probe_report[key] = {"http_status": error.code}
        except (OSError, urllib.error.URLError) as error:
            probe_report[key] = {"error": type(error).__name__}
    probe_report["meaning"] = ("TLS and HTTP answers only. Login, setup wizard and installed apps are separate checks; "
                               "'Active' in Press is not proof that the site works.")
    return probe_report


class _NoFollow(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect not followed", headers, fp)


_JOB_KEYS = ("name", "job_type", "status", "creation", "start", "end", "duration", "server", "bench", "site",
             "reference_doctype", "reference_name", "request_path", "request_method")
_JOB_FILTERS = ("reference_doctype", "reference_name", "job_type", "server", "bench", "site", "status")


@read("agent_job.list", BOTH, object_schema([], site=SITE, release_group=DOCNAME, reference_doctype=DOCNAME,
                                            reference_name=DOCNAME, job_type=DOCNAME, server=DOCNAME, status=DOCNAME,
                                            limit=LIMIT))
def _agent_job_list(ctx, client, p):
    limit = p.get("limit", 20)
    if client.principal == "team":
        if p.get("site"):
            return read_site_jobs(client, p["site"], limit)
        if p.get("release_group"):
            rows = client.call("press.api.bench.jobs", {"filters": {"name": p["release_group"]},
                                                        "limit_page_length": limit})
            return [pick_fields(j, _JOB_KEYS) for j in dict_rows(rows)]
        raise KitError("The team principal lists jobs per site or release_group", code="invalid_params")
    filters = {key: p[key] for key in _JOB_FILTERS if key in p}
    if p.get("release_group"):
        filters["bench"] = ["in", [b.get("name") for b in dict_rows(client.get_list(
            "Bench", {"group": p["release_group"]}, ["name"], 50))] or ["__none__"]]
    rows = client.get_list("Agent Job", filters, list(_JOB_KEYS), limit)
    return {"jobs": [pick_fields(j, _JOB_KEYS) for j in dict_rows(rows)], "filters": filters,
            "note": "An empty filtered list is not proof that no job ran; widen the filter by server and time. "
                    "Agent Job has no team field: a System User sees every team's jobs unless filtered by the "
                    "team's site, bench or release_group."}


@read("agent_job.get", BOTH, object_schema(["job"], job=DOCNAME))
def read_agent_job(ctx, client, p):
    if client.principal == "team":
        job_record = client.call("press.api.site.job", {"job": p["job"]}) or {}
        out = pick_fields(job_record, _JOB_KEYS)
    else:
        # The request_data, request_files and data fields may hold a registry password or a build token, so they are not read.
        job_record = client.get_one("Agent Job", p["job"], list(_JOB_KEYS) + ["output", "traceback"])
        out = pick_fields(job_record, _JOB_KEYS)
        out["output_tail"] = redact_tail(ctx, job_record.get("output"), 1200)
        out["traceback_tail"] = redact_tail(ctx, job_record.get("traceback"), 1200)
        job_record["steps"] = client.get_list("Agent Job Step", {"agent_job": p["job"]},
                                              ["step_name", "status", "start", "end", "duration", "output"], 50,
                                              "creation asc")
    out["steps"] = [dict(pick_fields(s, ("step_name", "status", "start", "end", "duration")),
                         output_tail=redact_tail(ctx, s.get("output"), 600)) for s in dict_rows(job_record.get("steps"))]
    return out


@read("error_log.list", OPERATOR, object_schema([], reference_doctype=DOCNAME, reference_name=DOCNAME,
                                                method_contains={"type": "string", "minLength": 3, "maxLength": 80,
                                                                 "pattern": r"[A-Za-z0-9 ._:/-]{3,80}"},
                                                limit=LIMIT, include_text=BOOL))
def _error_log_list(ctx, client, p):
    filters = {key: p[key] for key in ("reference_doctype", "reference_name") if key in p}
    if p.get("method_contains"):
        filters["method"] = ["like", "%" + p["method_contains"] + "%"]
    rows = dict_rows(client.get_list("Error Log", filters, ["name", "creation", "method", "reference_doctype",
                                                            "reference_name"], p.get("limit", 10)))
    if p.get("include_text"):
        for row in rows[:3]:
            doc = client.get_one("Error Log", row["name"], ["name", "error"])
            row["error_tail"] = redact_tail(ctx, doc.get("error"), 2000)
    return {"logs": rows, "filters": filters,
            "note": "Traceback text is redacted and truncated; it can still contain personal data. An empty filtered "
                    "list does not mean there was no error. Error Log is not scoped to a team; filter by the "
                    "reference document."}


@read("press.version", OPERATOR, object_schema())
def _press_version(ctx, client, p):
    return client.call("frappe.utils.change_log.get_versions", http_method="GET")


@read("site.backups", BOTH, object_schema(["site"], site=SITE))
def _site_backups(ctx, client, p):
    keys = ("name", "creation", "status", "with_files", "offsite", "database_size", "public_size", "private_size")
    rows = client.call("press.api.site.backups", {"name": p["site"]})
    return {"backups": [pick_fields(b, keys) for b in dict_rows(rows)],
            "note": "Download URLs are omitted on purpose. Only backups whose files are available are listed."}


@read("server.list", BOTH, object_schema(limit=LIMIT))
def _server_list(ctx, client, p):
    keys = ("name", "title", "status", "cluster", "team", "app_server", "db_server", "region_info")
    if client.principal == "team":
        rows = client.call("press.api.server.all")
    else:
        filters = {"team": client.config.team} if client.config.team else {}
        rows = client.get_list("Server", filters, ["name", "title", "status", "cluster", "team"], p.get("limit", 20))
    return [pick_fields(s, keys) for s in dict_rows(rows)][: p.get("limit", 20)]


@read("server.get", BOTH, object_schema(["server"], server=DOCNAME))
def _server_get(ctx, client, p):
    return pick_fields(client.call("press.api.server.get", {"name": p["server"]}),
                       ("name", "title", "status", "team", "app_server", "region_info"))


_SETTINGS_FIELDS = ["suspend_builds", "use_new_deploy_flow", "use_agent_job_callbacks", "enable_mcp", "log_server",
                    "monitor_server", "build_server", "offsite_backups_count"]


@read("press_settings.flags", OPERATOR, object_schema())
def _press_settings(ctx, client, p):
    settings_record = client.call("frappe.client.get_value", {"doctype": "Press Settings",
                                                              "fieldname": _SETTINGS_FIELDS})
    return {"fields": pick_fields(settings_record, _SETTINGS_FIELDS),
            "note": "Only non-secret flags and links are read; credentials in Press Settings are never requested."}
