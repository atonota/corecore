# SPDX-License-Identifier: MIT
"""Checks before start: edge network, scheduler, jobs, settings, secrets and Press.

The tests run as part of test_remote.RemoteScripts with the harness of remote_harness.py.
"""

import json
import re
import shutil

from remote_harness import DEPLOY, DOMAIN, RQ_JOB_FAILURE_TTL_LIMIT, SITE, commit, release, test_settings


class CheckCases:
    """Checks before start: edge network, scheduler, jobs, settings, secrets and Press."""

    def test_frontends_trust_only_the_edge_subnet(self):
        subnet = "172.29.42.0/24"
        deployment = self.apply("alpha", self.press_backend(1), press_enabled=1,
                            ATONOTA_FIRST_INSTALL="1", FAKE_SUBNET=subnet)
        self.assertEqual(deployment.returncode, 0, deployment.stderr)
        self.assertIn(f"ATONOTA_EDGE_SUBNET={subnet}", self.release_env("alpha", 1).splitlines())
        stack = (DEPLOY / "compose" / "stack.yaml").read_text()
        self.assertNotIn("0.0.0.0/0", stack)
        for service in ("tenant-frontend", "press-frontend"):
            block = stack.split(f"\n  {service}:\n", 1)[1].split("\n\n", 1)[0]
            self.assertIn("UPSTREAM_REAL_IP_ADDRESS: ${ATONOTA_EDGE_SUBNET:?}", block)
            self.assertIn("UPSTREAM_REAL_IP_HEADER: X-Forwarded-For", block)

    def test_invalid_frontend_subnet_stops_before_pull(self):
        for answer in ("", "0.0.0.0/0", "bad", "172.29.0.0/24 172.30.0.0/24"):
            with self.subTest(answer=answer):
                deployment = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1",
                                    FAKE_SUBNET=answer)
                self.assertNotEqual(deployment.returncode, 0)
                self.assertIn("edge network", deployment.stderr)
                self.assertFalse(any(" pull " in line for line in self.calls()))

    def test_each_environment_has_its_own_edge_network(self):
        # alpha containers could reach beta Keycloak over one shared network (finding K2).
        self.first_install("alpha")
        outcome = self.apply("beta", self.backend(1, "beta"), ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.index("network create atonota-edge-beta")
        networks = (self.root / "edge" / "networks.yaml").read_text()
        self.assertIn("name: atonota-edge-alpha", networks)
        self.assertIn("name: atonota-edge-beta", networks)
        stack = (DEPLOY / "compose" / "stack.yaml").read_text()
        self.assertIn("name: atonota-edge-${ATONOTA_ENV:?}", stack)

    def test_g50_checks_scheduler_for_each_site_before_start(self):
        applied = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        for site in release.load_environments()["alpha"]["ATONOTA_TENANT_SITES"].split():
            check = self.index(
                f"--site {site} execute frappe.db.get_single_value "
                '--args ["System Settings","enable_scheduler"]'
            )
            self.assertLess(self.index(f"--site {site} migrate"), check)
            self.assertLess(check, self.index("--remove-orphans"))

    def test_g50_refuses_site_with_disabled_scheduler(self):
        applied = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1", FAKE_SCHEDULER="0")
        self.assertNotEqual(applied.returncode, 0)
        self.assertIn(f"site {SITE} requires System Settings.enable_scheduler=1", applied.stderr)
        self.assertFalse(any("--remove-orphans" in line for line in self.calls()))

    def test_g50_upgrade_of_existing_site_skips_scheduler_check(self):
        # G-50 checks enable_scheduler on each new site only. An upgrade keeps the site's setting.
        self.first_install()
        upgrade_process = self.apply("alpha", self.backend(2), FAKE_SCHEDULER="0")
        self.assertEqual(upgrade_process.returncode, 0, upgrade_process.stderr)
        self.assertFalse(any("execute frappe.db.get_single_value" in line for line in self.calls()))
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(2))

    def test_g50_upgrade_checks_scheduler_of_a_newly_added_site(self):
        # F3: an upgrade that adds a site checks that site only; the running site keeps its setting.
        test_settings.write_env(self.etc / "prod/offsite.env", test_settings.filled("offsite"))
        (self.folder / "bin/rclone").symlink_to(shutil.which("true"))
        self.first_install("prod")
        added = f"new.app.{DOMAIN}"
        keys = json.loads(self.environment["FAKE_SITE_KEYS"])
        keys[added] = keys[f"demo.app.{DOMAIN}"]
        upgrade_process = self.apply("prod", self.backend(2, "prod"), add_sites=(added,), FAKE_SCHEDULER="0",
                                     FAKE_SITE_KEYS=json.dumps(keys))
        self.assertNotEqual(upgrade_process.returncode, 0)
        self.assertIn(f"site {added} requires System Settings.enable_scheduler=1", upgrade_process.stderr)
        reads = [line for line in self.calls() if "execute frappe.db.get_single_value" in line]
        self.assertEqual(len(reads), 1, reads)
        self.assertIn(f"--site {added} ", reads[0])
        self.assertLess(self.index(f"--site {added} migrate"), self.index(f"--site {added} execute"))
        self.assertFalse(any("--remove-orphans" in line for line in self.calls()))
        self.assertEqual(self.link("prod", "backend-current"), self.release_link(1))

        self.log.unlink()
        resumed = self.resume("prod", FAKE_SCHEDULER="1")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        reads = [line for line in self.calls() if "execute frappe.db.get_single_value" in line]
        self.assertEqual(len(reads), 1, reads)
        self.assertIn(f"--site {added} ", reads[0])
        self.assertEqual(self.link("prod", "backend-current"), self.release_link(2))

    def test_g50_refuses_site_when_scheduler_read_fails(self):
        applied = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1",
                             FAKE_FAIL="execute frappe.db.get_single_value")
        self.assertNotEqual(applied.returncode, 0)
        self.assertIn(f"cannot read enable_scheduler for site {SITE}", applied.stderr)
        self.assertFalse(any("--remove-orphans" in line for line in self.calls()))

    def test_failed_jobs_keep_their_arguments_one_hour_at_most(self):
        # G-97: a personal data download job carries every record of the person as its argument.
        # Frappe v16.55.0 keeps a failed job with its arguments in the queue Redis for
        # rq_job_failure_ttl seconds, 7 days by default. The queue Redis writes to disk (AOF).
        applied = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        setting = self.index("rq_job_failure_ttl")
        found = re.search(r"bench set-config -gp -- rq_job_failure_ttl (\d+)$", self.calls()[setting])
        self.assertIsNotNone(found, self.calls()[setting])
        self.assertGreater(int(found.group(1)), 0)
        self.assertLessEqual(int(found.group(1)), RQ_JOB_FAILURE_TTL_LIMIT)
        # The workers start after the setting, so every job they take sees it.
        self.assertLess(setting, self.index("--remove-orphans"))

    def test_two_pdf_files_can_be_made_at_the_same_time(self):
        # G-51: Frappe v16 reads chromium_max_concurrent from the site settings and uses 1 without it
        # (frappe/utils/pdf_generator/chrome_pdf_generator.py).
        applied = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        setting = self.index("chromium_max_concurrent")
        self.assertRegex(self.calls()[setting], r"bench set-config -gp -- chromium_max_concurrent 2$")
        # The web process starts after the setting, so every print request sees it.
        self.assertLess(setting, self.index("--remove-orphans"))

    def test_offsite_backup_loads_settings_before_writing_the_site_brand(self):
        test_settings.write_env(self.etc / "prod/offsite.env", test_settings.filled("offsite"))
        rclone = self.folder / "bin/rclone"
        rclone.write_text('#!/usr/bin/env bash\nset -eu\n'
                          '[[ -n "$RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY" ]]\n'
                          'printf "%s\\n" "$1" >>"$FAKE_RCLONE_LOG"\n')
        rclone.chmod(0o755)
        self.first_install("prod")
        offsite_log = self.folder / "rclone.log"
        outcome = self.apply("prod", self.backend(2, "prod"), FAKE_RCLONE_LOG=str(offsite_log))
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        # One pair for the backup and one pair for the deletion ledger (CC-P187).
        self.assertEqual(offsite_log.read_text().splitlines(), ["copy", "check", "copy", "check"])
        backup = self.index("backup --with-files")
        brand = self.index("set-config -- identity_brand_name")
        migrate = self.index(" migrate", start=brand)
        self.assertLess(backup, brand)
        self.assertLess(brand, migrate)

    def test_status_reports_the_current_backend_release(self):
        self.first_install()
        status = self.run_remote("alpha", "status", "backend")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(status.stdout.strip(), f"backend-{commit(1)[:12]}-b1")
        probe_start = self.index("exec -T tenant-web /home/frappe/frappe-bench/env/bin/python -I -c")
        self.assertGreater(self.index(f" {SITE}", start=probe_start), probe_start)

    def test_status_fails_when_tenant_app_cannot_answer_ping(self):
        self.first_install()
        status = self.run_remote("alpha", "status", "backend", FAKE_FAIL="/api/method/ping")
        self.assertNotEqual(status.returncode, 0, status.stdout)
        self.assertIn("did not return pong", status.stderr)
        self.assertEqual(status.stdout, "")

    # Production settings (blocker E-4): a missing setting stops the release before any change.

    def test_missing_secret_key_stops_before_any_change(self):
        self.first_install()
        values = test_settings.filled("keycloak")
        del values["KC_DB_PASSWORD"]
        test_settings.write_env(self.etc / "alpha" / "keycloak.env", values)
        outcome = self.apply("alpha", self.backend(2))
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn("keycloak.env: KC_DB_PASSWORD (missing)", outcome.stderr)
        self.assertIn("nothing changed", outcome.stderr)
        self.assertNotIn("fake-value-for-tests", outcome.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.root / "alpha" / "backend-pending").is_symlink())
        self.assertFalse((self.root / "alpha" / "releases" / self.release_id(2)).exists())
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))

    def test_missing_secret_file_stops_the_first_install(self):
        (self.etc / "alpha" / "tenant.env").unlink()
        outcome = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1")
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn(f"{self.etc}/alpha/tenant.env: file is missing", outcome.stderr)
        self.assertEqual(self.calls(), [])

    def test_release_with_press_needs_the_press_file(self):
        (self.etc / "alpha" / "press.env").unlink()
        outcome = self.apply("alpha", self.press_backend(1), press_enabled=1, ATONOTA_FIRST_INSTALL="1")
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn("press.env: file is missing", outcome.stderr)
        self.assertEqual(self.calls(), [])

    def test_press_image_without_the_switch_keeps_press_off(self):
        # Review finding B1: a release always carries the Press image. Press starts only after the
        # first install opened the Press site and set ATONOTA_PRESS_ENABLED=1.
        (self.etc / "alpha" / "press.env").unlink()
        outcome = self.apply("alpha", self.press_backend(1), ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertIn("COMPOSE_PROFILES=\n", self.release_env("alpha", 1))
        self.assertIn("ATONOTA_IMAGE_PRESS=", self.release_env("alpha", 1))

    def test_press_switch_turns_the_press_profile_on(self):
        outcome = self.apply("alpha", self.press_backend(1), press_enabled=1, ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertIn("COMPOSE_PROFILES=press\n", self.release_env("alpha", 1))

    def test_press_switch_without_a_press_image_keeps_press_off(self):
        outcome = self.apply("alpha", self.backend(1), press_enabled=1, ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertIn("COMPOSE_PROFILES=\n", self.release_env("alpha", 1))

    def test_server_refuses_the_press_switch_in_rc_and_prod(self):
        # Review 1, finding 5: release.py refuses ATONOTA_PRESS_ENABLED=1 in rc and prod on the
        # Jenkins side. A person may run apply on the server by hand, so the server checks again.
        for env in ("rc", "prod"):
            with self.subTest(env=env):
                # Every other setting is complete, so only the Press switch can stop the release.
                test_settings.fill_server(self.etc, env, press=True, offsite=True)
                outcome = self.apply(env, self.backend(1, env), press_enabled=1, ATONOTA_FIRST_INSTALL="1")
                self.assertNotEqual(outcome.returncode, 0)
                self.assertIn(f"ATONOTA_PRESS_ENABLED=1 is refused in {env}", outcome.stderr)
                self.assertEqual(self.calls(), [])
                self.assertFalse((self.root / env / "releases").exists())

    def test_missing_site_setting_stops_while_the_old_release_runs(self):
        self.first_install()
        keys = [key for key in test_settings.required("tenant-site") if key != "keycloak_client_secret"]
        outcome = self.apply("alpha", self.backend(2),
                            FAKE_SITE_KEYS=json.dumps({SITE: {"set": keys, "differs": []}}))
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn(f"{SITE}, site_config.json: keycloak_client_secret (missing)",
                      outcome.stderr)
        self.assertLess(self.index(" pull --quiet"), self.index("site-settings-probe"))
        self.assertFalse(any("set-maintenance-mode" in line or " stop " in line for line in self.calls()))
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))
        # The release stopped in phase pulling, so the automatic rollback leaves the old one alone.
        self.log.unlink()
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2))
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(self.calls(), [])

    def test_developer_mode_on_a_site_stops_while_the_old_release_runs(self):
        self.first_install()
        report = {"set": sorted(test_settings.required("tenant-site")), "differs": ["developer_mode"]}
        outcome = self.apply("alpha", self.backend(2),
                            FAKE_SITE_KEYS=json.dumps({SITE: report}))
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn("developer_mode (must be 0)", outcome.stderr)
        probe = self.calls()[self.index("site-settings-probe")]
        self.assertIn('"developer_mode": "0"', probe)
        # The image entrypoint prints to stdout and relinks the assets of the running release.
        self.assertIn("--entrypoint /home/frappe/frappe-bench/env/bin/python tenant-web -I -", probe)
        self.assertFalse(any("set-maintenance-mode" in line for line in self.calls()))

    def test_missing_site_after_the_first_install_stops_before_the_old_release_stops(self):
        self.first_install()
        outcome = self.apply("alpha", self.backend(2), FAKE_SITE_KEYS="{}")
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn("does not exist", outcome.stderr)
        self.assertFalse(any("set-maintenance-mode" in line for line in self.calls()))

    def test_release_keeps_the_lists_it_was_checked_with(self):
        self.first_install()
        folder = self.root / "alpha" / "releases" / self.release_id(1)
        names = {path.name for path in (folder / "settings").iterdir()}
        self.assertIn("keycloak.production.env.example", names)
        probe = json.loads((folder / "site-settings.json").read_text())
        self.assertIn(SITE, probe)
