# SPDX-License-Identifier: MIT
"""Machine preconditions, deploy artifact pinning and backup recency checks.

`Checks` caches Press reads across one proposal or execution pass, and `PRECONDITIONS` maps each
contract precondition ID to its live verification function.
"""
from __future__ import annotations

import datetime as _dt

from . import triage
from .errors import KitError, PressError, PressTimeout
from .press_reads import (
    FALLBACK_NOTE,
    dict_rows,
    pick_fields,
    read_build,
    read_candidate_doc,
    read_group,
    read_group_activity,
    read_group_apps,
    read_installed_apps,
    read_site,
    resolved_team,
)
from .redaction import envelope
from .util import canonical_json, parse_frappe_datetime, sha256_hex

_PLATFORM_FIELD = {"x86_64": "intel_build", "arm64": "arm_build"}
_AUTO_UPDATE_STATUSES = ("Active", "Inactive", "Suspended")
_SITE_SCAN_LIMIT = 500


class Checks:
    """Computes the preconditions in one proposal or execution round; does not repeat the same read."""

    def __init__(self, ctx, client, params):
        self.ctx, self.client, self.params = ctx, client, params
        self.cache = {}

    def get(self, key, fn):
        if key not in self.cache:
            self.cache[key] = fn()
        return self.cache[key]

    def group_name(self):
        """The operation's group: a direct parameter or the group on the candidate/build record (for tenant scope)."""
        if "release_group" in self.params:
            return self.params["release_group"]
        if "deploy_candidate" in self.params:
            return candidate_for_checks(self).get("group")
        if "build" in self.params:
            return build_for_checks(self).get("group")
        return None

    def group(self):
        return self.get("group", lambda: read_group(self.client, self.group_name()))

    def group_apps(self):
        return self.get("group_apps", lambda: read_group_apps(self.client, self.group_name()))

    def site(self):
        return self.get("site", lambda: read_site(self.client, self.params["site"]))

    def run(self, ids) -> list:
        results = []
        for check_id in ids:
            try:
                ok, evidence = PRECONDITIONS[check_id](self)
            except PressTimeout:
                ok, evidence = None, {"error": "timeout while checking"}
            except PressError as error:
                ok, evidence = None, {"error": error.code, "message": str(error)}
            results.append({"id": check_id, "ok": ok, "evidence": envelope(evidence, self.ctx.redactor)})
        return results


def _owned(checks, team_value):
    team = checks.client.config.team
    if not team:
        return True, {"note": "operator without a configured team: Press does not scope System User reads"}
    return team_value == team, {"expected_team": team, "actual_team": team_value}


def _pre_team_resolved(checks):
    if checks.client.principal != "team":
        return True, {"note": "System User requests keep the configured team header"}
    team = checks.get("resolved_team", lambda: resolved_team(checks.client))
    expected = checks.client.config.team
    return bool(team) and team == expected, {"configured_team": expected, "resolved_team": team,
                                             "note": FALLBACK_NOTE}


def _pre_principal(name):
    def check(checks):
        actual = checks.client.principal
        return actual == name, {"principal": actual}
    return check


def _pre_group_owned(checks):
    return _owned(checks, checks.group().get("team"))


def _pre_no_deploy(checks):
    group = checks.group_name()
    if not group:
        return None, {"note": "release group could not be determined"}
    activity = checks.get("group_activity", lambda: read_group_activity(checks.client, group))
    if "deploy_in_progress" not in activity:
        return None, {"note": "deploy_information did not report deploy_in_progress"}
    return not activity["busy"], activity


def app_names(apps):
    return {a.get("app") or a.get("name") for a in apps}


def _pre_app_absent(checks):
    names = app_names(checks.group_apps())
    return checks.params["app"] not in names, {"apps_in_group": sorted(n for n in names if n)}


def _pre_app_present(checks):
    names = app_names(checks.group_apps())
    return checks.params["app"] in names, {"apps_in_group": sorted(n for n in names if n)}


def _pre_auto_deploy_off(checks):
    """A new App Release triggers build+deploy together when enable_auto_deploy is on in the row
    (press/press/doctype/app_release/app_release.py after_insert -> auto_deploy)."""
    if checks.client.principal != "operator":
        return None, {"note": "The team principal cannot read Release Group App.enable_auto_deploy; a new release "
                              "could start build and deploy together. Use the operator principal or the Dashboard."}
    rows = dict_rows(checks.client.children("Release Group", "Release Group App", checks.params["release_group"],
                                            ["app", "source", "enable_auto_deploy"]))
    row = next((r for r in rows if r.get("app") == checks.params["app"]), None)
    if row is None:
        return False, {"note": "app row not found in the group"}
    source = row.get("source")
    # auto_deploy runs in every group for the rows that use this source with enable_auto_deploy=1 (app_release.py).
    auto_rows = dict_rows(checks.client.get_list("Release Group App", {"source": source, "enable_auto_deploy": 1},
                                                 ["parent", "app", "source"], 100, "idx asc", parent="Release Group"))
    evidence = {"app": row.get("app"), "source": source,
                "groups_with_auto_deploy": sorted({r.get("parent") for r in auto_rows if r.get("parent")})}
    marker = (checks.client.call("frappe.client.get_value", {"doctype": "Press Settings",
                                                             "fieldname": ["deploy_marker"]}) or {}).get("deploy_marker")
    evidence.update(deploy_marker_configured=bool(marker),
                    rule="A new App Release starts build and deploy together where enable_auto_deploy is on (after_insert "
                         "-> auto_deploy); a release is proposed only when there is none.")
    if evidence["groups_with_auto_deploy"]:
        return False, evidence
    if marker:
        # <marker>-<group> deploys an untagged, named group; <marker> deploys the team's auto-deploy groups; which one
        # happens is decided by the new commit's message (app_release.py _has_auto_deploy_marker). It cannot be verified in advance.
        return None, dict(evidence, note="Press Settings deploy_marker is set: the next commit message decides whether "
                                         "Press builds and deploys a named group or the team's auto-deploy groups. A "
                                         "human checks the commit or clears the marker first.")
    return True, evidence


def _pre_title_available(checks):
    exists = checks.client.call("press.api.bench.exists", {"title": checks.params["title"]})
    return exists is False or exists == 0, {"exists": exists}


def _pre_source_matches(checks):
    p = checks.params
    if "apps" in p:  # release_group.create: every app/source pair must be offered in the selected version
        options = checks.get("bench_options", lambda: checks.client.call("press.api.bench.options"))
        versions = {v.get("name"): v for v in dict_rows((options or {}).get("versions"))}
        version = versions.get(p["version"])
        if not version:
            return False, {"version": p["version"], "available_versions": sorted(v for v in versions if v)}
        offered = {(a.get("name"), s.get("name"))
                   for a in dict_rows(version.get("apps")) for s in dict_rows(a.get("sources"))}
        missing = [x for x in p["apps"] if (x["app"], x["source"]) not in offered]
        if missing:
            return None, {"unverifiable_pairs": missing,
                          "note": "press.api.bench.options lists framework sources only (only_frappe=True). Create "
                                  "the group with the framework source, then add other apps with release_group.add_app."}
        return True, {"verified_pairs": p["apps"]}
    if checks.client.principal == "operator":
        # Desk: the App Source record is read directly (app, enabled state, version rows).
        source = checks.client.get_one("App Source", p["source"], ["name", "app", "enabled", "branch",
                                                                    "repository_url", "public", "team"])
        versions = [v.get("version") for v in dict_rows(checks.client.children(
            "App Source", "App Source Version", p["source"], ["version"]))]
        group_version = checks.group().get("version")
        evidence = {"source": p["source"], "source_app": source.get("app"), "enabled": source.get("enabled"),
                    "source_versions": versions, "group_version": group_version}
        ok = source.get("app") == p["app"] and bool(source.get("enabled")) and group_version in versions
        return ok, evidence
    # Team: App Source cannot be read in the Dashboard (press.api.client ALLOWED_DOCTYPES). installable_apps/options return
    # only framework sources; app sources are seen with all_apps (Published Marketplace, the group's version).
    rows = checks.client.call("press.api.bench.all_apps", {"name": p["release_group"]})
    pairs = {(a.get("app") or a.get("name"), s.get("name"))
             for a in dict_rows(rows) for s in dict_rows(a.get("sources"))}
    if (p["app"], p["source"]) in pairs:
        return True, {"app": p["app"], "source": p["source"], "verified_via": "press.api.bench.all_apps"}
    return None, {"app": p["app"], "source": p["source"], "verified_via": None,
                  "note": "Only public Marketplace sources for the group's version can be verified by a team principal. "
                          "Private App Source records are not readable by the team; verify in the Dashboard or use "
                          "the operator principal."}


def candidate_for_checks(checks):
    return checks.get("candidate", lambda: read_candidate_doc(checks.client, checks.params["deploy_candidate"]))


def _pre_candidate_released(checks):
    apps = candidate_for_checks(checks)["apps"]
    missing = [a.get("app") for a in apps if not a.get("release") or not a.get("hash")]
    return bool(apps) and not missing, {"apps": len(apps), "without_release_or_hash": missing}


def _pre_candidate_no_active_build(checks):
    active = [b for b in candidate_for_checks(checks)["builds"] if b.get("status") in triage.INTERMEDIATE]
    return not active, {"active_builds": [b.get("name") for b in active]}


def build_for_checks(checks):
    return checks.get("build", lambda: read_build(checks.ctx, checks.client, checks.params["build"]))


def _pre_build_success(checks):
    build = build_for_checks(checks)
    steps = build["build_steps"]
    not_success = [(s.get("stage"), s.get("step"), s.get("status")) for s in steps if s.get("status") != "Success"]
    ok = build.get("status") == "Success" and bool(steps) and not not_success
    return ok, {"status": build.get("status"), "steps": len(steps), "not_success": not_success[:5]}


def group_sites(checks) -> list:
    """Press schedule_updates set: Active/Inactive/Suspended, skip_auto_updates off, no fatal_site_update
    (site_update.py sites_with_available_update). Broken sites are not updated automatically but are listed."""
    def compute():
        group = build_for_checks(checks).get("group")
        rows = dict_rows(checks.client.get_list(
            "Site", {"group": group, "status": ["in", list(_AUTO_UPDATE_STATUSES) + ["Broken"]]},
            ["name", "status", "skip_auto_updates", "fatal_site_update", "only_update_at_specified_time"],
            _SITE_SCAN_LIMIT)) if group else []
        if len(rows) >= _SITE_SCAN_LIMIT:
            raise KitError(f"The group has {_SITE_SCAN_LIMIT} or more sites; the deploy preview cannot list every site Press may "
                           "auto-update. A human reviews this deploy in Press.",
                           code="preview_incomplete")
        return [{"name": r.get("name"), "status": r.get("status"),
                 "auto_updates_enabled": (r.get("status") in _AUTO_UPDATE_STATUSES and not r.get("skip_auto_updates")
                                          and not r.get("fatal_site_update")),
                 "only_at_specified_time": bool(r.get("only_update_at_specified_time"))} for r in rows]
    return checks.get("group_sites", compute)


def deploy_artifact(checks) -> dict:
    """The image Press will install: for each group server, platform -> candidate.intel_build / arm_build
    (deploy.py _get_build_for_bench). deploy() does not use the build it is called with."""
    def compute():
        build = build_for_checks(checks)
        candidate = checks.client.get_one("Deploy Candidate", build.get("deploy_candidate"),
                                          ["name", "group", "intel_build", "arm_build"])
        group = build.get("group") or candidate.get("group")  # create_deploy takes the group from the build
        servers = [r.get("server") for r in dict_rows(checks.client.children(
            "Release Group", "Release Group Server", group, ["server"])) if r.get("server")]
        platforms = {s.get("name"): s.get("platform") for s in dict_rows(checks.client.get_list(
            "Server", {"name": ["in", servers or ["__none__"]]}, ["name", "platform"], 50))}
        image = checks.client.get_one("Deploy Candidate Build", checks.params["build"],
                                      ["name", "docker_image", "platform"])
        per_server = {}
        for server in servers:
            field = _PLATFORM_FIELD.get(platforms.get(server))
            per_server[server] = {"platform": platforms.get(server),
                                  "deploys_build": candidate.get(field) if field else None}
        return {"build": checks.params["build"], "docker_image": image.get("docker_image"),
                "deploy_candidate": candidate.get("name"), "servers": per_server,
                "auto_update_sites": sorted(s["name"] for s in group_sites(checks) if s["auto_updates_enabled"])}
    return checks.get("artifact", compute)


def artifact_digest(artifact) -> str:
    """Digest of the raw (unmasked) artifact; the comparison is not affected by masking loss."""
    return sha256_hex(canonical_json(artifact))


def auto_update_count(checks) -> int:
    return len(deploy_artifact(checks)["auto_update_sites"])


def _pre_artifact_matches(checks):
    artifact = deploy_artifact(checks)
    servers = artifact["servers"]
    mismatched = {s: v for s, v in servers.items() if v.get("deploys_build") != artifact["build"]}
    ok = bool(servers) and not mismatched and bool(artifact.get("docker_image"))
    digest = artifact_digest(artifact)
    evidence = {"artifact": artifact, "artifact_sha256": digest, "mismatched_servers": mismatched,
                "rule": "Press deploys candidate.intel_build/arm_build for each server platform, not the build passed "
                        "to deploy(); it must be this build, with an image. The auto-update site set is pinned too."}
    proposal_id = checks.cache.get("_proposal_id")
    if ok and proposal_id:  # execution: must be exactly the same as the approved artifact (bound to the digest)
        impact = (checks.ctx.store.load(proposal_id).get("preview") or {}).get("impact") or {}
        evidence["approved_artifact_sha256"] = impact.get("artifact_sha256")
        ok = impact.get("artifact_sha256") == digest
    return ok, evidence


def _pre_deploy_absent(checks):
    build = build_for_checks(checks)
    candidate = build.get("deploy_candidate")
    rows = checks.client.get_list("Deploy", {"candidate": candidate}, ["name", "status", "creation"], 5)
    return not dict_rows(rows), {"deploy_candidate": candidate,
                                 "existing_deploys": [r.get("name") for r in dict_rows(rows)]}


def _pre_site_owned(checks):
    return _owned(checks, checks.site().get("team"))


def _pre_site_active(checks):
    status = checks.site().get("status")
    return status == "Active", {"status": status}


def _pre_site_no_running_jobs(checks):
    rows = checks.client.call("press.api.site.running_jobs", {"name": checks.params["site"]})
    running = [pick_fields(j, ("name", "job_type", "status")) for j in dict_rows(rows)]
    return not running, {"running_jobs": running}


def backup_age_verdict(creation, now_utc):
    """Is the backup newer than 24 hours? Press writes time in its own time zone and this client does not know that zone.

    `creation` is read as if it were UTC; real difference = naive difference + offset, where the offset is in UTC-12..UTC+14.
    If the naive difference is between -14 h and +10 h, the age is under 24 hours in every zone (True); if it is over
    +36 hours, it is over 24 hours in every zone (False); anything in between cannot be verified (None).
    """
    moment = parse_frappe_datetime(creation)
    if moment is None:
        return None
    naive = now_utc - moment
    if _dt.timedelta(hours=-14) <= naive <= _dt.timedelta(hours=10):
        return True
    if naive > _dt.timedelta(hours=36):
        return False
    return None


def verify_backup_recency(checks):
    rows = dict_rows(checks.client.call("press.api.site.backups", {"name": checks.params["site"]}))
    ok_rows = [r for r in rows if r.get("status") in (None, "Success")]
    if not ok_rows:
        return False, {"latest_backup": None, "rule": "a successful backup newer than 24h is required; "
                                                      "propose site.backup first"}
    latest = ok_rows[0]
    verdict = backup_age_verdict(latest.get("creation"), checks.ctx.clock())
    return verdict, {"latest_backup": pick_fields(latest, ("name", "creation", "with_files", "offsite")),
                     "rule": "newer than 24h in every possible Press timezone; otherwise take a fresh backup "
                             "(site.backup) and track it to success first"}


def _pre_app_available(checks):
    rows = checks.client.call("press.api.site.available_apps", {"name": checks.params["site"]})
    names = {a.get("app") or a.get("name") for a in dict_rows(rows)}
    installed = app_names(read_installed_apps(checks.client, checks.params["site"]))
    app = checks.params["app"]
    return app in names and app not in installed, {"available": app in names, "already_installed": app in installed}


def _pre_no_unknown(checks):
    target = checks.cache.get("_target")
    operation = checks.cache.get("_operation")
    pending = checks.ctx.store.unresolved(operation, target)
    pending = [x for x in pending if x["proposal_id"] != checks.cache.get("_proposal_id")]
    return not pending, {"unresolved_executions": pending,
                         "rule": "resolve earlier outcomes with press_track before trying again"}


PRECONDITIONS = {
    "principal.team": _pre_principal("team"),
    "principal.operator": _pre_principal("operator"),
    "team.resolved_matches_config": _pre_team_resolved,
    "deploy.artifact_matches_build": _pre_artifact_matches,
    "release_group.owned_by_team": _pre_group_owned,
    "release_group.no_deploy_in_progress": _pre_no_deploy,
    "release_group.app_absent": _pre_app_absent,
    "release_group.app_present": _pre_app_present,
    "release_group.title_available": _pre_title_available,
    "release_group.auto_deploy_off": _pre_auto_deploy_off,
    "app_source.matches_app": _pre_source_matches,
    "deploy_candidate.belongs_to_group": lambda c: (None, {"note": "not used by the implemented operations"}),
    "deploy_candidate.apps_released": _pre_candidate_released,
    "deploy_candidate.no_active_build": _pre_candidate_no_active_build,
    "build.success_all_steps": _pre_build_success,
    "deploy.not_created_for_candidate": _pre_deploy_absent,
    "site.owned_by_team": _pre_site_owned,
    "site.active": _pre_site_active,
    "site.no_running_jobs": _pre_site_no_running_jobs,
    "site.recent_backup": verify_backup_recency,
    "site.app_available": _pre_app_available,
    "proposal.no_unknown_outcome": _pre_no_unknown,
}
