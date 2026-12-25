# SPDX-License-Identifier: MIT
"""CC-15: a restored private file keeps its permission.

The restore drill shares a private file with one of two members on the source site. After the
restore, each member requests the file by its direct address on the restored site.

CC-15-A: the permitted member downloads the file. It is the same as the source file.
CC-15-B: the member without read permission cannot get the file, not even by its address.

The fake bench of test_restore_drill stands in for the containers. Its address check gives the
file only to a member it is shared with, like Frappe's File permission (file.py has_permission).
"""

import hashlib
import json
import unittest

from test_restore_drill import DRILL, DRILL_ID, SOURCE, FakeBench, drill, restore_drill, source_state

READER = f"restore-drill-{DRILL_ID}-reader@example.com"
OUTSIDER = f"restore-drill-{DRILL_ID}-outsider@example.com"
FILE_URL = f"/private/files/restore-drill-{DRILL_ID}.txt"
SOURCE_SHA = hashlib.sha256(f"G-37 restore drill file {DRILL_ID}\n".encode()).hexdigest()


def file_requests(bench, site):
    """The file requests the drill sent to one site, as (address, member) pairs."""
    pairs = []
    for call in bench.calls:
        if call[:2] == ["bench", "--site"] and call[2] == site and restore_drill.REQUEST_FILE in call:
            kwargs = json.loads(call[-1])
            pairs.append((kwargs["file_url"], kwargs["user"]))
    return pairs


class RestoredFilePermissionTests(unittest.TestCase):
    def test_cc_15_a_permitted_member_downloads_the_same_file(self):
        bench = FakeBench()
        report = drill(bench)
        access = report["checks"]["file_access"]
        self.assertEqual(access["expected_sha256"], SOURCE_SHA)
        self.assertEqual(access["source"]["reader"], {"allowed": True, "sha256": SOURCE_SHA})
        self.assertEqual(access["restored"]["reader"], {"allowed": True, "sha256": SOURCE_SHA})
        self.assertEqual(report["status"], "pass", report)
        # The member asked for the file by its direct address on the restored site.
        self.assertIn((FILE_URL, READER), file_requests(bench, DRILL))

    def test_cc_15_b_member_without_permission_cannot_get_the_file_by_its_address(self):
        bench = FakeBench()
        report = drill(bench)
        access = report["checks"]["file_access"]
        self.assertEqual(access["source"]["outsider"], {"allowed": False})
        self.assertEqual(access["restored"]["outsider"], {"allowed": False})
        self.assertIn((FILE_URL, OUTSIDER), file_requests(bench, DRILL))
        self.assertEqual(report["status"], "pass", report)

    def test_restore_that_opens_the_file_to_every_member_fails(self):
        report = drill(FakeBench(open_to_all=True))
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["checks"]["file_access"]["restored"]["outsider"]["allowed"], True)
        self.assertIn("without read permission is not refused on the restored site",
                      " ".join(restore_drill.evaluate(report)))

    def test_restore_that_changes_the_file_fails(self):
        report = drill(FakeBench(change_file=True))
        self.assertEqual(report["status"], "fail")
        self.assertIn("permitted member does not get the source file on the restored site",
                      " ".join(restore_drill.evaluate(report)))

    def test_restore_that_loses_the_sharing_fails(self):
        report = drill(FakeBench(lose_shares=True))
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["checks"]["file_access"]["restored"]["reader"], {"allowed": False})
        self.assertIn("permitted member does not get the source file on the restored site",
                      " ".join(restore_drill.evaluate(report)))

    def test_source_and_restored_answers_come_from_the_same_requests(self):
        bench = FakeBench()
        drill(bench)
        expected = [(FILE_URL, READER), (FILE_URL, OUTSIDER)]
        self.assertEqual(file_requests(bench, SOURCE), expected)
        self.assertEqual(file_requests(bench, DRILL), expected)

    def test_members_file_and_sharing_are_removed_from_the_source(self):
        bench = FakeBench()
        report = drill(bench)
        self.assertTrue(report["cleanup"]["file_removed"])
        self.assertTrue(report["cleanup"]["members_removed"])
        self.assertEqual(bench.sites, {SOURCE: source_state()})

    def test_members_and_file_are_removed_when_the_restore_fails(self):
        bench = FakeBench(fail_on="--force restore")
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["checks"]["file_access"]["restored"], {})
        self.assertEqual(bench.sites[SOURCE], source_state())

    def test_request_without_an_answer_is_reported(self):
        bench = FakeBench(fail_on=())
        bench.request_file = lambda records, file_url, user: "not json\n"
        report = drill(bench)
        self.assertEqual(report["status"], "fail")
        self.assertIn("gave no answer", report["error"])
        self.assertEqual(bench.sites[SOURCE], source_state())

    def test_report_without_file_checks_does_not_pass(self):
        report = drill(FakeBench())
        report["checks"].pop("file_access")
        problems = " ".join(restore_drill.evaluate(report))
        self.assertIn("permitted member", problems)
        self.assertIn("without read permission", problems)


if __name__ == "__main__":
    unittest.main()


class CleanupOwnershipTest(unittest.TestCase):
    def test_replacement_file_is_not_removed(self):
        deleted = []

        def replacement(argv):
            if "frappe.client.delete" in argv:
                deleted.append(argv)
            return "another-file\n"

        self.assertFalse(restore_drill.remove_record(
            replacement, SOURCE, "File", "first-file", {"file_name": "trial.txt"},
        ))
        self.assertEqual(deleted, [])

    def test_member_failure_does_not_skip_other_member(self):
        attempts = []

        def unavailable(argv):
            attempts.append(json.loads(argv[-1])[1]["name"])
            raise restore_drill.DrillError("Unavailable")

        with self.assertRaises(restore_drill.DrillError):
            restore_drill.remove_members(unavailable, SOURCE, ["first", "second"])
        self.assertEqual(attempts, ["first", "second"])
