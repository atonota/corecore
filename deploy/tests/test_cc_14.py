# SPDX-License-Identifier: MIT
"""CC-14: the backup is tested on an empty trial site.

The drill is called the way a developer calls it: through restore_drill.main.
The fake bench of test_restore_drill stands in for the containers and keeps the sites.
Two temporary targets are prepared: an empty one and a full one.
The sample source holds three notes.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_restore_drill import DRILL_ID, NOW, SOURCE, FakeBench, restore_drill  # noqa: E402

EMPTY_TARGET = "restore-drill-empty.localhost"
FULL_TARGET = "restore-drill-full.localhost"
SAMPLE_NOTES = {"n-1", "n-2", "n-3"}


def sample_bench(**options):
    """A source with three notes, an empty trial target and a full trial target."""
    bench = FakeBench(**options)
    bench.sites[SOURCE]["Note"] = set(SAMPLE_NOTES)
    bench.titles.update({name: f"sample note {name}" for name in SAMPLE_NOTES})
    # A new Frappe site holds only Administrator and Guest.
    bench.sites[EMPTY_TARGET] = {"DocType": 400, "User": 2, "Note": set(), "File": {}}
    bench.sites[FULL_TARGET] = {
        "DocType": 400, "User": 5, "Note": {"t-1"},
        "File": {"t-f": {"name": "t-f", "file_name": "x.txt", "attached_to_doctype": "Note",
                         "attached_to_name": "t-1", "content": "kept\n",
                         "file_url": "/private/files/x.txt"}},
    }
    return bench


def call_main(bench, *argv):
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "result.json"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = restore_drill.main(
                ["--site", SOURCE, "--result", str(out), *argv],
                runner=bench, now=lambda: NOW, token=DRILL_ID,
            )
        return code, json.loads(out.read_text()) if out.exists() else None


def writes(bench, site):
    """The commands that could change this site."""
    changing = ("frappe.client.insert", "frappe.client.delete", " restore ", "new-site",
                "drop-site", "backup")
    return [call for call in bench.calls
            if site in call and any(word in " ".join(call) for word in changing)]


class EmptyTrialSiteRestoreTests(unittest.TestCase):
    def test_existing_trial_site_is_never_replaced_or_dropped(self):
        bench = sample_bench()
        before = bench.copy(bench.sites[EMPTY_TARGET])
        code, report = call_main(bench, "--target", EMPTY_TARGET)
        self.assertEqual(code, 1)
        self.assertEqual(bench.sites[EMPTY_TARGET], before)
        self.assertFalse(writes(bench, EMPTY_TARGET))
        self.assertFalse(writes(bench, SOURCE))

    def test_creation_failure_never_drops_a_concurrent_site(self):
        bench = sample_bench(fail_on="bench new-site")
        del bench.sites[EMPTY_TARGET]
        code, report = call_main(bench, "--target", EMPTY_TARGET)
        self.assertEqual(code, 1)
        self.assertFalse(any("drop-site" in " ".join(call) for call in bench.calls))

    def test_cc_14_a_item_and_attachment_open_on_the_new_site(self):
        bench = sample_bench()
        before = bench.copy(bench.sites[SOURCE])
        del bench.sites[EMPTY_TARGET]
        code, report = call_main(bench, "--target", EMPTY_TARGET)

        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "pass", restore_drill.evaluate(report))
        self.assertEqual(report["drill_site"], EMPTY_TARGET)
        # The target was checked first. It was an empty trial site.
        self.assertEqual(report["checks"]["target"]["site"], EMPTY_TARGET)
        self.assertTrue(report["checks"]["target"]["empty"])
        # Three sample notes and the marker note. The marker's attachment is one file.
        self.assertEqual(report["checks"]["counts"]["Note"], [4, 4])
        self.assertEqual(report["checks"]["counts"]["File"], [1, 1])
        self.assertTrue(report["checks"]["marker_restored"])
        attachment = report["checks"]["attachment"]
        self.assertTrue(attachment["restored"])
        self.assertEqual(attachment["restored_sha256"], attachment["source_sha256"])
        self.assertTrue(attachment["matches"])
        # The trial target is dropped. The source is as before.
        self.assertNotIn(EMPTY_TARGET, bench.sites)
        self.assertEqual(bench.sites[SOURCE], before)
        self.assertEqual(bench.backups, {})

    def test_cc_14_a_changed_attachment_bytes_fail_the_drill(self):
        bench = sample_bench(corrupt_attachment=True)
        del bench.sites[EMPTY_TARGET]
        code, report = call_main(bench, "--target", EMPTY_TARGET)
        self.assertEqual(code, 1)
        self.assertFalse(report["checks"]["attachment"]["matches"])
        self.assertIn("attachment", " ".join(restore_drill.evaluate(report)))
        self.assertEqual(bench.sites[SOURCE]["File"], {})

    def test_cc_14_b_preflight_on_a_full_target_writes_nothing(self):
        bench = sample_bench()
        source_before = bench.copy(bench.sites[SOURCE])
        target_before = bench.copy(bench.sites[FULL_TARGET])
        code, report = call_main(bench, "--target", FULL_TARGET, "--preflight-only")

        self.assertEqual(code, 1)
        self.assertEqual(report["kind"], "restore-preflight")
        self.assertEqual(report["status"], "fail")
        self.assertFalse(report["checks"]["target"]["empty"])
        self.assertEqual(report["checks"]["target"]["records"], {"Note": 1, "File": 1, "User": 3})
        self.assertFalse(report["written"])
        self.assertEqual(writes(bench, FULL_TARGET), [])
        self.assertEqual(writes(bench, SOURCE), [])
        self.assertEqual(bench.sites[FULL_TARGET], target_before)
        self.assertEqual(bench.sites[SOURCE], source_before)

    def test_cc_14_b_preflight_on_the_empty_target_passes_without_writing(self):
        bench = sample_bench()
        code, report = call_main(bench, "--target", EMPTY_TARGET, "--preflight-only")
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "pass")
        self.assertTrue(report["checks"]["target"]["empty"])
        self.assertEqual(writes(bench, EMPTY_TARGET), [])
        self.assertIn(EMPTY_TARGET, bench.sites)

    def test_cc_14_b_full_drill_refuses_a_full_target_before_any_write(self):
        bench = sample_bench()
        target_before = bench.copy(bench.sites[FULL_TARGET])
        code, report = call_main(bench, "--target", FULL_TARGET)
        self.assertEqual(code, 1)
        self.assertIn("not empty", report["error"])
        self.assertFalse(report["checks"]["target"]["empty"])
        self.assertEqual(bench.sites[FULL_TARGET], target_before)
        self.assertEqual(writes(bench, FULL_TARGET), [])
        # The marker note is never written to the source.
        self.assertFalse(any("frappe.client.insert" in call for call in bench.calls))

    def test_target_must_be_a_local_trial_site(self):
        for target in (SOURCE, "test-a.localhost", "restore-drill-x.example.com", "../x"):
            with self.subTest(target=target):
                bench = sample_bench()
                code, report = call_main(bench, "--target", target, "--preflight-only")
                self.assertEqual(code, 2)
                self.assertIsNone(report)
                self.assertEqual(bench.calls, [])

    def test_preflight_only_needs_a_target(self):
        bench = sample_bench()
        code, report = call_main(bench, "--preflight-only")
        self.assertEqual(code, 2)
        self.assertEqual(bench.calls, [])


if __name__ == "__main__":
    unittest.main()
