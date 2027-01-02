# SPDX-License-Identifier: MIT
"""CC-P521: the restore drill is split by responsibility and keeps its public names.

deploy/restore_drill.py keeps the drill steps and the command line. The report checks and
the recovery timer live in restore_drill_checks.py. The backup parts, the backup record and
the keyring live in restore_drill_backup.py. The drill is called through restore_drill.main,
as a developer calls it, with the fake bench of test_restore_drill in place of the containers.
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

DEPLOY = Path(__file__).resolve().parents[1]
PARTS = ("restore_drill.py", "restore_drill_checks.py", "restore_drill_backup.py")
CHECK_NAMES = (
    "DrillError", "PARTS", "COUNTED_DOCTYPES", "REPORT_FORMAT", "CLEANUP_KEYS", "evaluate",
    "integrity_problems", "recovery_problems", "RecoveryTimer",
)
BACKUP_NAMES = (
    "Keyring", "classify", "encrypted_parts", "open_parts", "read_backup_record",
    "OPEN_PART", "READ_FILE", "BACKUP_RECORD", "REPOSITORY",
)


def line_count(path: Path) -> int:
    content = path.read_bytes()
    return content.count(b"\n") + (1 if content and not content.endswith(b"\n") else 0)


class RestoreDrillSplitTest(unittest.TestCase):
    def test_public_names_come_from_the_responsible_part(self):
        checks = sys.modules["restore_drill_checks"]
        backup = sys.modules["restore_drill_backup"]
        for name in CHECK_NAMES:
            self.assertIs(getattr(restore_drill, name), getattr(checks, name), name)
        for name in BACKUP_NAMES:
            self.assertIs(getattr(restore_drill, name), getattr(backup, name), name)
        for part in PARTS:
            self.assertLessEqual(line_count(DEPLOY / part), 999, part)

    def test_error_of_the_backup_part_stops_main_with_the_same_refusal(self):
        """A keyring inside the checkout is refused by the backup part and reported by main."""
        bench = FakeBench()
        with tempfile.TemporaryDirectory() as folder:
            report_path = Path(folder) / "result.json"
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = restore_drill.main(
                    ["--site", SOURCE, "--keyring", str(DEPLOY / "README.md"), "--result", str(report_path)],
                    runner=bench, now=lambda: NOW, token=DRILL_ID,
                )
            self.assertFalse(report_path.exists())
        self.assertEqual(code, 2)
        self.assertEqual(
            err.getvalue(),
            "restore drill refused: The keyring must stay in the trial folder, outside this checkout\n",
        )
        self.assertEqual(bench.calls, [])

    def test_report_of_a_passing_drill_is_evaluated_by_the_checks_part(self):
        bench = FakeBench()
        with tempfile.TemporaryDirectory() as folder:
            report_path = Path(folder) / "result.json"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = restore_drill.main(
                    ["--site", SOURCE, "--result", str(report_path)], runner=bench, now=lambda: NOW, token=DRILL_ID,
                )
            report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(code, 0, restore_drill.evaluate(report))
        self.assertEqual(report["format"], sys.modules["restore_drill_checks"].REPORT_FORMAT)
        self.assertEqual(sys.modules["restore_drill_checks"].evaluate(report), [])


if __name__ == "__main__":
    unittest.main()
