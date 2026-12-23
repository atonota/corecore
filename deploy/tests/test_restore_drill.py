"""G-37: the local restore drill backs up a site, restores it to a new site and compares them.

A fake bench stands in for the containers. It keeps the state of the sites, so the tests
check what the drill concludes from each answer, not only the order of the commands.
The last test checks the result of the real drill on the local stack (docs/evidence).
"""

import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "docs" / "evidence" / "g37-restore-drill.json"
spec = importlib.util.spec_from_file_location("restore_drill", ROOT / "deploy" / "restore_drill.py")
restore_drill = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = restore_drill
spec.loader.exec_module(restore_drill)

SOURCE = "tenant1.localhost"
DRILL_ID = "a1b2c3d4"
DRILL = f"restore-drill-{DRILL_ID}.localhost"
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


def source_state():
    """The source site before the drill. The drill must leave it like this."""
    return {"DocType": 400, "User": 3, "Note": {"n-old"}, "File": {}, "members": set(), "files": {}, "shares": set()}


class FakeBench:
    """Answers the drill's commands like bench would, from an in-memory copy of the sites."""

    def __init__(self, *, lose_marker=False, lose_user=False, files=None, fail_on=(),
                 raise_on=None, noisy_insert=False, insert_then_fail=False, new_users=0,
                 ignored_deletes=0, corrupt_attachment=False, lose_shares=False, open_to_all=False, change_file=False):
        self.sites = {SOURCE: source_state()}
        self.titles = {"n-old": "an older note"}
        self.backups = {}
        self.calls = []
        self.lose_marker = lose_marker
        self.lose_user = lose_user
        self.files = files
        # Commands with one of these texts exit with an error, like a failed container.
        self.fail_on = (fail_on,) if isinstance(fail_on, str) else tuple(fail_on)
        # A command with this text cannot start at all, like a missing docker binary.
        self.raise_on = raise_on
        # bench prints a warning after the JSON answer of the insert.
        self.noisy_insert = noisy_insert
        # The note is saved, but the container then exits with an error.
        self.insert_then_fail = insert_then_fail
        # Someone adds a user while each of the first backups runs.
        self.new_users = new_users
        # The first deletes exit without an error but leave the note in place.
        self.ignored_deletes = ignored_deletes
        # The restored copy of the attachment holds other bytes than the source copy.
        self.corrupt_attachment = corrupt_attachment
        # CC-15: the restore loses the sharing of files, opens every file to every member,
        # or brings back other bytes for a file.
        self.lose_shares = lose_shares
        self.open_to_all = open_to_all
        self.change_file = change_file

    def __call__(self, argv):
        self.calls.append(list(argv))
        text = " ".join(argv)
        if self.raise_on and self.raise_on in text:
            raise OSError(f"cannot start: {self.raise_on}")
        for part in self.fail_on:
            if part in text:
                raise restore_drill.DrillError(f"command failed: {part}")
        if argv[:1] == ["bench"] and "execute" in argv:
            return self.execute(argv[2], argv[4], argv[5:])
        if argv[:1] == ["bench"] and "backup" in argv:
            path = argv[argv.index("--backup-path") + 1]
            if self.new_users:
                self.new_users -= 1
                self.sites[argv[2]]["User"] += 1
            self.backups[path] = self.copy(self.sites[argv[2]])
            return "Backup Summary\n"
        if argv[:2] == ["sh", "-c"] and "ls -1" in argv[2]:
            names = self.files or [
                "20261128_090000-tenant1_localhost-database.sql.gz",
                "20261128_090000-tenant1_localhost-files.tar",
                "20261128_090000-tenant1_localhost-private-files.tar",
                "20261128_090000-tenant1_localhost-site_config_backup.json",
            ]
            return "\n".join(names) + "\n"
        if argv[:2] == ["sh", "-c"] and "bench new-site" in argv[2]:
            if argv[4] in self.sites:
                raise restore_drill.DrillError("trial site exists")
            self.sites[argv[4]] = {"DocType": 0, "User": 0, "Note": set(), "File": {}}
            return ""
        if argv[:2] == ["sh", "-c"] and "mkdir" in argv[2]:
            return ""
        if argv[:2] == ["sh", "-c"] and " restore " in argv[2]:
            site, database = argv[4], argv[5]
            path = database.rsplit("/", 1)[0]
            copy = self.copy(self.backups[path])
            if self.lose_marker:
                copy["Note"] = {"n-old"}
            if self.lose_user:
                copy["User"] -= 1
            if self.corrupt_attachment:
                for record in copy["File"].values():
                    record["content"] = "changed bytes\n"
            if self.lose_shares:
                copy["shares"] = set()
            if self.open_to_all:
                copy["shares"] = {(name, user) for name in copy["files"] for user in copy["members"]}
            if self.change_file:
                for file in copy["files"].values():
                    file["sha256"] = hashlib.sha256(b"other bytes").hexdigest()
            self.sites[site] = copy
            return f"Site {site} has been restored with files\n"
        if argv[:2] == ["sh", "-c"] and argv[2] == restore_drill.SITE_EXISTS:
            return "present\n" if argv[4] in self.sites else "absent\n"
        if argv[:2] == ["sh", "-c"] and argv[2] == restore_drill.FILE_SHA256:
            site, url = argv[4], argv[5]
            for record in self.sites[site]["File"].values():
                if record["file_url"] == url:
                    digest = hashlib.sha256(record["content"].encode()).hexdigest()
                    return f"{digest}  sites/{site}{url}\n"
            raise restore_drill.DrillError(f"sha256sum: sites/{site}{url}: No such file")
        if argv[:2] == ["sh", "-c"] and "drop-site" in argv[2]:
            # The real command exits with 0 when the site folder does not exist.
            self.sites.pop(argv[4], None)
            return ""
        if argv[:1] == ["rmdir"]:
            return ""
        if argv[:2] == ["rm", "-rf"]:
            self.backups.pop(argv[3], None)
            return ""
        raise AssertionError(f"unexpected command {argv}")

    @staticmethod
    def copy(site):
        return {
            "DocType": site["DocType"],
            "User": site["User"],
            "Note": set(site["Note"]),
            "File": {name: dict(record) for name, record in site.get("File", {}).items()},
            "members": set(site.get("members", [])),
            "files": {name: dict(file) for name, file in site.get("files", {}).items()},
            "shares": set(site.get("shares", [])),
        }

    def insert(self, records, doc):
        if doc["doctype"] == "User":
            if not doc["email"].startswith("restore-drill-") or doc.get("send_welcome_email") != 0:
                raise AssertionError(f"unexpected user {doc}")
            records["members"].add(doc["email"])
            return json.dumps({"name": doc["email"], "doctype": "User"}) + "\n"
        if doc["doctype"] == "File":
            if doc.get("is_private") != 1 or not doc["file_name"].startswith("restore-drill-"):
                raise AssertionError(f"unexpected file {doc}")
            records["files"]["f-drill"] = {
                "file_name": doc["file_name"],
                "file_url": f"/private/files/{doc['file_name']}",
                "sha256": hashlib.sha256(doc["content"].encode()).hexdigest(),
            }
            return json.dumps({"name": "f-drill", "doctype": "File"}) + "\n"
        raise AssertionError(f"unexpected insert {doc}")

    @staticmethod
    def request_file(records, file_url, user):
        """Like the address /private/files/...: only a member the file is shared with gets it."""
        for name, file in records["files"].items():
            if file["file_url"] == file_url and user in records["members"] and (name, user) in records["shares"]:
                return json.dumps({"allowed": True, "sha256": file["sha256"]}) + "\n"
        return json.dumps({"allowed": False}) + "\n"

    def execute(self, site, method, rest):
        records = self.sites[site]
        if method == "frappe.client.insert":
            doc = json.loads(rest[1])["doc"]
            if doc["doctype"] == "File" and "attached_to_name" in doc:
                if doc["attached_to_name"] not in records["Note"] or doc.get("is_private") != 1:
                    raise AssertionError(f"unexpected file {doc}")
                name = f"f-{len(records['File']) + 1}"
                records["File"][name] = {
                    "name": name, "file_name": doc["file_name"], "attached_to_doctype": doc["attached_to_doctype"],
                    "attached_to_name": doc["attached_to_name"], "content": doc["content"],
                    "file_url": f"/private/files/{doc['file_name']}",
                }
                return json.dumps({"name": name, "doctype": "File"}) + "\n"
            if doc["doctype"] != "Note":
                return self.insert(records, doc)
            if not doc["title"].startswith("restore-drill-"):
                raise AssertionError(f"unexpected insert {doc}")
            records["Note"].add("n-marker")
            self.titles["n-marker"] = doc["title"]
            if self.insert_then_fail:
                raise restore_drill.DrillError("command failed after the insert")
            answer = json.dumps({"name": "n-marker", "doctype": "Note"}) + "\n"
            return answer + "Warning: a newer bench is available\n" if self.noisy_insert else answer
        args = json.loads(rest[1])
        if method == "frappe.db.get_value" and args[0] == "File" and isinstance(args[1], dict):
            names = sorted(
                name for name, record in records["File"].items()
                if all(record.get(field) == wanted for field, wanted in args[1].items())
            )
            if names:
                return f"{records['File'][names[0]][args[2]]}\n"
        if method == "frappe.share.add_docshare":
            if args["doctype"] != "File" or args["read"] != 1:
                raise AssertionError(f"unexpected share {args}")
            records["shares"].add((args["name"], args["user"]))
            return json.dumps({"name": "share-1"}) + "\n"
        if method == restore_drill.REQUEST_FILE:
            return self.request_file(records, args["file_url"], args["user"])
        if method == "frappe.db.get_value":
            return self.get_value(records, *args)
        if method == "frappe.db.count":
            if args[0] in ("Note", "File"):
                counted = len(records[args[0]])
            elif args[0] == "User" and len(args) > 1:
                # Only the users beyond Administrator and Guest are counted.
                counted = max(records["User"] - 2, 0)
            elif args[0] == "User":
                counted = records["User"] + len(records.get("members", []))
            else:
                counted = records[args[0]]
            # bench execute prints nothing for a falsy result such as 0.
            return f"{counted}\n" if counted else ""
        if method == "frappe.db.exists":
            return f"{args[1]}\n" if args[1] in records["Note"] else ""
        if method == "frappe.client.delete" and args[0] == "File" and args[1] in records["File"]:
            records["File"].pop(args[1], None)
            return ""
        if method == "frappe.client.delete":
            if self.ignored_deletes:
                self.ignored_deletes -= 1
                return ""
            doctype, name = args
            if doctype == "Note":
                records["Note"].discard(name)
            elif doctype == "File":
                # Frappe deletes the sharing of a deleted record (delete_references, DocShare).
                records["files"].pop(name, None)
                records["shares"] = {share for share in records["shares"] if share[0] != name}
            elif doctype == "User":
                records["members"].discard(name)
                records["shares"] = {share for share in records["shares"] if share[1] != name}
            else:
                raise AssertionError(f"unexpected delete {args}")
            return ""
        raise AssertionError(f"unexpected method {method}")

    def get_value(self, records, doctype, filters, field):
        # bench execute prints a string result without quotes.
        if doctype == "Note" and field == "name":
            names = sorted(n for n in records["Note"] if self.titles.get(n) == filters["title"])
        elif doctype == "File" and field == "name" and "file_name" in filters:
            names = sorted(n for n, f in records["files"].items() if f["file_name"] == filters["file_name"])
        elif doctype == "File" and field == "file_url":
            names = [records["files"][filters]["file_url"]] if filters in records["files"] else []
        elif doctype == "User" and field == "name":
            names = [filters["name"]] if filters["name"] in records["members"] else []
        else:
            raise AssertionError(f"unexpected get_value {doctype} {filters} {field}")
        return f"{names[0]}\n" if names else ""


def container_that_prints(answer):
    """Stand in for docker: the image entrypoint prints one line before it starts the command."""

    def run_container(command, **options):
        start = restore_drill.OUTPUT_START
        started = f"{start}\n" if start in command else ""
        printed = "Linking fresh assets to volume...\n" + started + answer
        return restore_drill.subprocess.CompletedProcess(command, 0, printed, "")

    return run_container


def drill(bench, site=SOURCE):
    return restore_drill.run_drill(site, bench, now=lambda: NOW, token=DRILL_ID)


class RestoreDrillTests(unittest.TestCase):
    def test_full_drill_passes_and_cleans_up(self):
        bench = FakeBench()
        report = drill(bench)
        self.assertEqual(report["status"], "pass", report)
        self.assertEqual(restore_drill.evaluate(report), [])
        self.assertEqual(report["source_site"], SOURCE)
        self.assertEqual(report["drill_site"], DRILL)
        self.assertEqual(report["parts"], ["database", "public", "private"])
        self.assertTrue(report["checks"]["marker_restored"])
        self.assertEqual(report["checks"]["counts"]["Note"], [2, 2])
        self.assertEqual(report["cleanup"], dict.fromkeys(restore_drill.CLEANUP_KEYS, True))
        # The source is as before and the drill site and backup are gone.
        self.assertEqual(bench.sites, {SOURCE: source_state()})
        self.assertEqual(bench.backups, {})

    def test_missing_marker_fails_the_drill_and_still_cleans_up(self):
        bench = FakeBench(lose_marker=True)
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertIn("marker", " ".join(restore_drill.evaluate(report)))
        self.assertNotIn(DRILL, bench.sites)
        self.assertEqual(bench.backups, {})

    def test_different_record_count_fails_the_drill(self):
        report = drill(FakeBench(lose_user=True))
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["checks"]["counts"]["User"], [5, 4])  # 3 users and the 2 drill members
        self.assertIn("User", " ".join(restore_drill.evaluate(report)))

    def test_backup_without_private_files_stops_before_restore(self):
        bench = FakeBench(files=[
            "x-database.sql.gz",
            "x-files.tar",
        ])
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertIn("private", report["error"])
        self.assertFalse(any("restore" in " ".join(call[:3]) for call in bench.calls if call[0] == "sh"
                             and " restore " in call[2]))
        self.assertEqual(bench.backups, {})
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})

    def test_encrypted_backup_is_named_and_stops_before_restore(self):
        bench = FakeBench(files=[
            "20261128_090000-tenant1_localhost-database-enc.sql.gz",
            "20261128_090000-tenant1_localhost-files-enc.tar",
            "20261128_090000-tenant1_localhost-private-files-enc.tar",
            "20261128_090000-tenant1_localhost-site_config_backup-enc.json",
        ])
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["parts"], ["database", "public", "private"])
        self.assertIn("marked as encrypted: database, private, public.", report["error"])
        self.assertFalse(any(call[0] == "sh" and " restore " in call[2] for call in bench.calls))
        self.assertEqual(bench.backups, {})
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})

    def test_one_encrypted_part_is_enough_to_stop(self):
        bench = FakeBench(files=["x-database.sql.gz", "x-files.tar", "x-private-files-enc.tar"])
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertIn("marked as encrypted: private.", report["error"])

    def test_plain_name_of_the_same_part_does_not_hide_the_mark(self):
        plain_parts = ["x-database.sql.gz", "x-files.tar", "x-private-files.tar"]
        for names in (["x-database-enc.sql.gz", *plain_parts], [*plain_parts, "x-database-enc.sql.gz"]):
            with self.subTest(names=names):
                bench = FakeBench(files=names)
                report = drill(bench)
                self.assertEqual(report["status"], "fail")
                self.assertIn("marked as encrypted: database.", report["error"])
                self.assertFalse(any(call[0] == "sh" and " restore " in call[2] for call in bench.calls))

    def test_missing_part_does_not_hide_the_mark(self):
        bench = FakeBench(files=["x-database-enc.sql.gz", "x-files.tar"])
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertIn("marked as encrypted: database.", report["error"])
        self.assertEqual(bench.backups, {})

    def test_classify_tells_the_private_and_public_parts_apart(self):
        names = ["x-private-files-enc.tar", "x-files-enc.tar", "x-database-enc.sql.gz", "x-note-enc.txt"]
        self.assertEqual(
            restore_drill.classify(names),
            {"private": names[0], "public": names[1], "database": names[2]},
        )
        plain = restore_drill.classify(["x-database.sql.gz", "x-files.tar", "x-private-files.tar"])
        self.assertEqual(restore_drill.encrypted_parts(plain), [])

    def test_failed_restore_is_reported_and_the_drill_site_is_dropped(self):
        bench = FakeBench(fail_on="--force restore")
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertIn("restore", report["error"])
        self.assertNotIn(DRILL, bench.sites)
        self.assertTrue(report["cleanup"]["drill_site_dropped"])

    def test_only_local_development_sites_are_accepted(self):
        for site in ["demo.app.example.com", "tenant1.localhost.evil.com", "../x.localhost", ""]:
            with self.subTest(site=site), self.assertRaises(restore_drill.DrillError):
                drill(FakeBench(), site=site)

    def test_passwords_stay_inside_the_container(self):
        bench = FakeBench()
        drill(bench)
        for call in bench.calls:
            text = " ".join(call)
            if "--db-root-password" in text:
                self.assertIn('"$MARIADB_ROOT_PASSWORD"', text)
            self.assertNotIn("--admin-password ", " ".join(call[:2]))

    def test_existing_source_marker_is_never_removed(self):
        bench = FakeBench()
        bench.titles["n-old"] = f"restore-drill-{DRILL_ID}"
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})
        self.assertFalse(any("frappe.client.delete" in call for call in bench.calls))

    def test_marker_is_found_by_its_title_when_bench_prints_extra_lines(self):
        bench = FakeBench(noisy_insert=True)
        report = drill(bench)
        self.assertEqual(report["status"], "pass", report)
        self.assertTrue(report["cleanup"]["marker_removed"])
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})

    def test_marker_is_removed_when_the_insert_step_fails_after_saving_it(self):
        bench = FakeBench(insert_then_fail=True)
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(report["cleanup"]["marker_removed"])
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})

    def test_marker_removed_is_not_true_when_the_marker_cannot_be_looked_up(self):
        class LostConnection(FakeBench):
            def __call__(self, argv):
                if "frappe.client.insert" in argv:
                    self.fail_on = ("frappe.client.insert", "frappe.db.get_value")
                return super().__call__(argv)

        bench = LostConnection()
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertFalse(report["cleanup"]["marker_removed"])
        self.assertIn("cleanup", " ".join(restore_drill.evaluate(report)))

    def test_marker_removed_is_not_true_when_the_delete_fails(self):
        bench = FakeBench(fail_on="frappe.client.delete")
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertFalse(report["cleanup"]["marker_removed"])
        self.assertIn("n-marker", bench.sites[SOURCE]["Note"])

    def test_marker_removed_is_true_when_the_second_delete_removes_the_marker(self):
        bench = FakeBench(ignored_deletes=1)
        report = drill(bench)
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})
        self.assertTrue(report["cleanup"]["marker_removed"])
        self.assertEqual(report["status"], "pass", report)

    def test_marker_removed_is_not_true_when_no_delete_removes_the_marker(self):
        bench = FakeBench(ignored_deletes=99)
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertFalse(report["cleanup"]["marker_removed"])
        self.assertIn("n-marker", bench.sites[SOURCE]["Note"])

    def test_unexpected_error_in_one_cleanup_step_does_not_stop_the_others(self):
        bench = FakeBench(raise_on="drop-site")
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertIn("drop-site", report["error"])
        self.assertEqual(
            report["cleanup"],
            {**dict.fromkeys(restore_drill.CLEANUP_KEYS, True), "drill_site_dropped": False},
        )
        self.assertEqual(bench.backups, {})
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})

    def test_unexpected_error_in_a_drill_step_is_reported_and_cleaned_up(self):
        bench = FakeBench(raise_on="--force restore")
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertIn("restore", report["error"])
        self.assertEqual(report["cleanup"], dict.fromkeys(restore_drill.CLEANUP_KEYS, True))
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})

    def test_compose_runner_reports_a_command_that_cannot_start_as_drill_error(self):
        with (
            patch.object(restore_drill.subprocess, "run", side_effect=FileNotFoundError("compose")),
            self.assertRaises(restore_drill.DrillError),
        ):
            restore_drill.compose_runner(["bench", "version"])

    def test_compose_runner_drops_the_lines_the_container_prints_before_the_command(self):
        for answer in ("", "n-marker\n"):
            with (
                self.subTest(answer=answer),
                patch.object(restore_drill.subprocess, "run", container_that_prints(answer)),
            ):
                self.assertEqual(restore_drill.compose_runner(["bench", "version"]), answer)

    def test_compose_runner_rejects_output_without_its_start_line(self):
        completed = restore_drill.subprocess.CompletedProcess([], 0, "Linking fresh assets to volume...\n", "")
        with (
            patch.object(restore_drill.subprocess, "run", return_value=completed),
            self.assertRaises(restore_drill.DrillError),
        ):
            restore_drill.compose_runner(["bench", "version"])

    def test_record_added_during_the_backup_does_not_fail_the_drill(self):
        bench = FakeBench(new_users=1)
        report = drill(bench)
        self.assertEqual(report["status"], "pass", report)
        self.assertEqual(report["checks"]["counts"]["User"], [6, 6])  # one more user and the 2 drill members
        self.assertEqual(bench.backups, {})

    def test_source_that_keeps_changing_is_reported_as_not_idle(self):
        bench = FakeBench(new_users=99)
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertIn("idle", report["error"])
        self.assertFalse(any(call[0] == "sh" and " restore " in call[2] for call in bench.calls))
        self.assertEqual(bench.backups, {})
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})

    def test_evaluate_rejects_incomplete_cleanup(self):
        report = drill(FakeBench())
        report["cleanup"]["backup_removed"] = False
        self.assertIn("cleanup", " ".join(restore_drill.evaluate(report)))

    def test_cli_writes_the_result_and_exit_code(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "result.json"
            with redirect_stdout(io.StringIO()) as printed:
                code = restore_drill.main(
                    ["--site", SOURCE, "--result", str(out)],
                    runner=FakeBench(), now=lambda: NOW, token=DRILL_ID,
                )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.read_text())["status"], "pass")
            self.assertIn("pass", printed.getvalue())
            with redirect_stdout(io.StringIO()):
                code = restore_drill.main(
                    ["--site", SOURCE, "--result", str(out)],
                    runner=FakeBench(lose_marker=True), now=lambda: NOW, token=DRILL_ID,
                )
            self.assertEqual(code, 1)

    def test_cli_refuses_a_result_folder_that_does_not_exist_before_the_drill_runs(self):
        bench = FakeBench()
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "missing" / "result.json"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                code = restore_drill.main(
                    ["--site", SOURCE, "--result", str(out)],
                    runner=bench, now=lambda: NOW, token=DRILL_ID,
                )
            self.assertEqual(code, 2)
            self.assertEqual(bench.calls, [])
            self.assertIn("--result", errors.getvalue())
            self.assertFalse(out.parent.exists())


class RestoreDrillEvidenceTests(unittest.TestCase):
    def test_last_local_drill_passed(self):
        report = json.loads(EVIDENCE.read_text(encoding="utf-8"))
        self.assertEqual(report["requirement"], "G-37")
        self.assertEqual(report["stack"], "local")
        self.assertTrue(report["source_site"].endswith(".localhost"))
        self.assertEqual(restore_drill.evaluate(report), [])
        self.assertEqual(report["status"], "pass")


if __name__ == "__main__":
    unittest.main()
