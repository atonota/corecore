# SPDX-License-Identifier: MIT
"""Press mutation allow list, request builders, snapshots and deploy impact previews.

`MUTATIONS` defines every Press change `press_propose` and `press_execute` may prepare or run.
Each `Mutation` appends `proposal.no_unknown_outcome` so unresolved outcomes block blind retries.
"""
from __future__ import annotations

from .press_preconditions import (
    artifact_digest,
    auto_update_count,
    build_for_checks,
    candidate_for_checks,
    deploy_artifact,
    group_sites,
)
from .press_reads import (
    APP,
    BOOL,
    BOTH,
    DOCNAME,
    OPERATOR,
    SITE,
    TEAM,
    dict_rows,
    object_schema,
    pick_fields,
    read_site_jobs,
)


class Mutation:
    def __init__(self, op_id, principals, schema, preconditions, request, target, approval, impact, track,
                 snapshot=None, confirm=None):
        self.id = op_id
        self.principals = principals
        self.schema = schema
        self.preconditions = list(preconditions) + ["proposal.no_unknown_outcome"]
        self.request = request
        self.target = target
        self.approval = approval
        self.impact = impact
        self.track = track
        self.snapshot = snapshot
        self.confirm = confirm


def _method(method, args):
    return {"transport": "method", "method": method, "args": args}


def _doc_method(doctype, name, method, args=None):
    return {"transport": "doc_method", "doctype": doctype, "name": name, "method": method, "args": args or {}}


def _job_names(checks):
    return [j["name"] for j in read_site_jobs(checks.client, checks.params["site"], 20)]


def release_error_logs(client, p):
    """Operator: the source's 'Create Release Error' records (create_release swallows and logs the error). Team cannot read them: None."""
    if client.principal != "operator":
        return None
    rows = dict_rows(client.children("Release Group", "Release Group App", p["release_group"], ["app", "source"]))
    source = next((r.get("source") for r in rows if r.get("app") == p["app"]), None)
    if not source:
        return None
    logs = client.get_list("Error Log", {"reference_doctype": "App Source", "reference_name": source,
                                         "method": "Create Release Error"}, ["name"], 50)
    return sorted(r.get("name") for r in dict_rows(logs) if r.get("name"))


def deploy_info_app(client, p) -> dict:
    deployment_details = client.call("press.api.bench.deploy_information", {"name": p["release_group"]}) or {}
    for app in dict_rows(deployment_details.get("apps")):
        if (app.get("app") or app.get("name")) == p["app"]:
            return pick_fields(app, ("app", "source", "release", "hash", "next_release", "update_available"))
    return {}


def _deploy_impact(checks) -> dict:
    build = build_for_checks(checks)
    group = build.get("group")
    sites = group_sites(checks)
    count = auto_update_count(checks)
    artifact = deploy_artifact(checks)
    return {"deploys_build": build.get("name"), "deploy_candidate": build.get("deploy_candidate"),
            "release_group": group, "artifact": artifact, "artifact_sha256": artifact_digest(artifact),
            "effect": "Creates a Deploy: new benches on the group's servers from the pinned artifact.",
            "sites_in_group": sites, "active_sites_in_group": sum(1 for s in sites if s["status"] == "Active"),
            "site_auto_updates": ("Press schedules site updates every 15 minutes (press/hooks.py schedule_updates) for "
                                  f"Active, Inactive and Suspended sites with auto updates on and no fatal update. {count} "
                                  "site(s) here can be moved to the new bench, with migrations, without another "
                                  "approval. Broken sites are not auto-updated.")}


MUTATIONS = {
    "release_group.create": Mutation(
        "release_group.create", TEAM,
        object_schema(["title", "version", "cluster", "apps"], title=DOCNAME, version=DOCNAME, cluster=DOCNAME,
            server={"type": ["string", "null"], "minLength": 1, "maxLength": 140,
                    "pattern": DOCNAME["pattern"]},
            apps={"type": "array", "minItems": 1, "maxItems": 50,
                  "items": object_schema(["app", "source"], app=APP, source=DOCNAME)}),
        ["principal.team", "team.resolved_matches_config", "release_group.title_available", "app_source.matches_app"],
        lambda p: _method("press.api.bench.new", {"bench": {
            "title": p["title"], "version": p["version"], "cluster": p["cluster"], "saas_app": "",
            "server": p.get("server"), "apps": [{"name": a["app"], "source": a["source"]} for a in p["apps"]]}}),
        lambda p: p["title"], "single",
        lambda c: {"creates": "Release Group '{}' ({}, {} apps)".format(c.params["title"], c.params["version"],
                                                                        len(c.params["apps"])),
                   "running_sites_affected": 0,
                   "note": "No bench exists until a candidate is built and deployed separately."},
        "track.release_group"),
    "release_group.add_app": Mutation(
        "release_group.add_app", BOTH,
        object_schema(["release_group", "app", "source"], release_group=DOCNAME, app=APP, source=DOCNAME),
        ["team.resolved_matches_config", "release_group.owned_by_team", "release_group.app_absent",
         "app_source.matches_app", "release_group.no_deploy_in_progress"],
        lambda p: _method("press.api.bench.add_app", {"name": p["release_group"], "source": p["source"],
                                                      "app": p["app"]}),
        lambda p: p["release_group"], "single",
        lambda c: {"changes": "Adds app '{}' with source '{}' to the group's Apps table".format(
            c.params["app"], c.params["source"]),
            "running_sites_affected": 0,
            "note": "Takes effect only in the next Deploy Candidate; order dependencies before dependants."},
        "track.release_group"),
    "app_release.create": Mutation(
        "app_release.create", BOTH,
        object_schema(["release_group", "app"], release_group=DOCNAME, app=APP),
        ["team.resolved_matches_config", "release_group.owned_by_team", "release_group.app_present",
         "release_group.auto_deploy_off"],
        lambda p: _method("press.api.bench.fetch_latest_app_update", {"name": p["release_group"], "app": p["app"]}),
        lambda p: "{}/{}".format(p["release_group"], p["app"]), "single",
        lambda c: {"changes": "Press fetches the latest commit of the group's source for '{}' and records an App "
                              "Release (create_release(force=True))".format(c.params["app"]),
                   "auto_deploy": "None found for this source (see release_group.auto_deploy_off); the release "
                                  "alone does not build or deploy."},
        "track.app_release",
        snapshot=lambda c: {"deploy_information": deploy_info_app(c.client, c.params),
                            "release_error_logs": release_error_logs(c.client, c.params)}),
    "deploy_candidate.create": Mutation(
        "deploy_candidate.create", OPERATOR,
        object_schema(["release_group"], release_group=DOCNAME),
        ["principal.operator", "release_group.owned_by_team", "release_group.no_deploy_in_progress"],
        lambda p: _doc_method("Release Group", p["release_group"], "create_deploy_candidate"),
        lambda p: p["release_group"], "single",
        lambda c: {"creates": "Draft Deploy Candidate for '{}' with the latest release of every app".format(
            c.params["release_group"]), "builds": False, "deploys": False,
            "apps": [a.get("app") or a.get("name") for a in c.group_apps()]},
        "track.candidate"),
    "build.start": Mutation(
        "build.start", OPERATOR,
        object_schema(["deploy_candidate"], deploy_candidate=DOCNAME, no_cache=BOOL),
        ["principal.operator", "release_group.owned_by_team", "deploy_candidate.apps_released",
         "deploy_candidate.no_active_build"],
        lambda p: _doc_method("Deploy Candidate", p["deploy_candidate"], "build",
                              {"no_cache": bool(p.get("no_cache", False))}),
        lambda p: p["deploy_candidate"], "single",
        lambda c: {"creates": "Deploy Candidate Build (build only, no deploy)",
                   "apps": candidate_for_checks(c)["apps"], "uses": "build server CPU, disk and registry push",
                   "no_cache": bool(c.params.get("no_cache", False))},
        "track.build"),
    "deploy.start": Mutation(
        "deploy.start", OPERATOR,
        object_schema(["build"], build=DOCNAME),
        ["principal.operator", "release_group.owned_by_team", "build.success_all_steps",
         "deploy.artifact_matches_build", "deploy.not_created_for_candidate", "release_group.no_deploy_in_progress"],
        lambda p: _doc_method("Deploy Candidate Build", p["build"], "deploy"),
        lambda p: p["build"], "double",
        lambda c: _deploy_impact(c), "track.deploy",
        confirm=lambda p, c: "DEPLOY {} AUTO-UPDATE {}".format(p["build"], auto_update_count(c))),
    "site.backup": Mutation(
        "site.backup", BOTH,
        object_schema(["site"], site=SITE, with_files=BOOL),
        ["team.resolved_matches_config", "site.owned_by_team", "site.active", "site.no_running_jobs"],
        lambda p: _method("press.api.site.backup", {"name": p["site"], "with_files": bool(p.get("with_files", False))}),
        lambda p: p["site"], "single",
        lambda c: {"creates": "Backup Site job for {}".format(c.params["site"]),
                   "with_files": bool(c.params.get("with_files", False)), "site_stays_online": True},
        "track.site_backup", snapshot=lambda c: {"job_names": _job_names(c)}),
    "site.migrate": Mutation(
        "site.migrate", BOTH,
        object_schema(["site"], site=SITE, skip_failing_patches=BOOL),
        ["team.resolved_matches_config", "site.owned_by_team", "site.active", "site.no_running_jobs",
         "site.recent_backup"],
        lambda p: _method("press.api.site.migrate", {"name": p["site"],
                                                     "skip_failing_patches": bool(p.get("skip_failing_patches", False))}),
        lambda p: p["site"], "double",
        lambda c: {"changes": "Runs bench migrate on the live site (patches, schema sync); site status becomes "
                              "Pending while the job runs",
                   "skip_failing_patches": bool(c.params.get("skip_failing_patches", False)),
                   "warning": ("Skipping failing patches can leave data inconsistent."
                               if c.params.get("skip_failing_patches") else None)},
        "track.site_job", snapshot=lambda c: {"job_names": _job_names(c)},
        confirm=lambda p, c: "MIGRATE " + p["site"]),
    "site.install_app": Mutation(
        "site.install_app", BOTH,
        object_schema(["site", "app"], site=SITE, app=APP),
        ["team.resolved_matches_config", "site.owned_by_team", "site.active", "site.no_running_jobs",
         "site.app_available", "site.recent_backup"],
        # plan is always None on purpose: a plan makes Press open a Marketplace subscription (site.py install_marketplace_conf).
        # A paid plan is the account owner's decision.
        lambda p: _method("press.api.site.install_app", {"name": p["site"], "app": p["app"], "plan": None}),
        lambda p: "{}:{}".format(p["site"], p["app"]), "double",
        lambda c: {"changes": "Installs app '{}' on live site {} (install hooks and app migrations run)".format(
            c.params["app"], c.params["site"]),
            "subscription": "No Marketplace plan is sent; Press records a free app subscription. Paid plans are "
                            "the account holder's decision in the Dashboard."},
        "track.site_job", snapshot=lambda c: {"job_names": _job_names(c)},
        confirm=lambda p, c: "INSTALL {} {}".format(p["app"], p["site"])),
}

TRACK_JOB_TYPE = {
    "site.migrate": "Migrate Site",
    "site.install_app": "Install App on Site",
    "site.backup": "Backup Site",
}
