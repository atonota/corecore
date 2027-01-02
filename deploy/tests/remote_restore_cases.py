# SPDX-License-Identifier: MIT
"""Restore of a site from the backup files that the checked list names.

The tests run as part of test_remote.RemoteScripts with the harness of remote_harness.py.
"""

import hashlib
import shlex
import shutil
from pathlib import Path

from remote_harness import SITE


class RestoreCases:
    """Restore of a site from the backup files that the checked list names."""

    def restore_with_backup_files(self, *names, added_later=(), list_comment="", failing_tool=None):
        """Fail the migration of release 2 and restore the backup that holds these files.

        A name in added_later comes into the folder of the site after the backup was taken.
        list_comment is a line that someone adds to the checked list after the backup.
        failing_tool is (tool, words, exit code): after the backup, the tool ends with that code
        when its arguments hold the words. Every other call goes to the real tool.
        """
        self.first_install()
        backup_files = " ".join(names)
        self.apply("alpha", self.backend(2), FAKE_FAIL=" migrate", FAKE_BACKUP_FILES=backup_files)
        self.log.unlink()
        failed = self.release_id(2)
        taken = (self.root / "alpha" / "releases" / failed / "backup-before").read_text().strip()
        for name in added_later:
            (Path(taken) / "tenant" / SITE / name).write_bytes(b"")
        if list_comment:
            with (Path(taken) / "SHA256SUMS").open("a", encoding="utf-8") as checked_list:
                checked_list.write(list_comment + "\n")
        if not failing_tool:
            return self.run_remote("alpha", "rollback", "backend", "--failed", failed, "--restore-backup")
        tool, words, code = failing_tool
        real_tool = shutil.which(tool)
        stand_in = self.folder / "bin" / tool
        stand_in.write_text(
            f'#!/bin/sh\ncase "$*" in *{shlex.quote(words)}*) exit {code} ;; esac\n'
            f'exec {shlex.quote(real_tool)} "$@"\n'
        )
        stand_in.chmod(0o755)
        try:
            return self.run_remote("alpha", "rollback", "backend", "--failed", failed, "--restore-backup")
        finally:
            stand_in.unlink()

    def restore_command(self):
        """The shell text that restores SITE, with one space between its words."""
        text = self.log.read_text()
        start = text.index(f"bench --site '{SITE}' --force restore")
        return " ".join(text[start : text.index("rm -rf", start)].replace("\\\n", " ").split())

    def test_restore_names_the_encrypted_backup_files(self):
        # G-37, G-49: with the backup switch on, Frappe puts "-enc" into every file name.
        rolled = self.restore_with_backup_files(
            "stamp-database-enc.sql.gz", "stamp-files-enc.tar", "stamp-private-files-enc.tar"
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        inside = f"/home/frappe/frappe-bench/sites/deploy-restore/{SITE}"
        self.assertEqual(
            self.restore_command(),
            f"bench --site '{SITE}' --force restore '{inside}/stamp-database-enc.sql.gz'"
            f" --with-public-files '{inside}/stamp-files-enc.tar'"
            f" --with-private-files '{inside}/stamp-private-files-enc.tar'"
            ' --db-root-password "$MARIADB_ROOT_PASSWORD"',
        )

    def test_restore_names_the_plain_backup_files(self):
        rolled = self.restore_with_backup_files(
            "stamp-database.sql.gz", "stamp-files.tar", "stamp-private-files.tar"
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        inside = f"/home/frappe/frappe-bench/sites/deploy-restore/{SITE}"
        self.assertEqual(
            self.restore_command(),
            f"bench --site '{SITE}' --force restore '{inside}/stamp-database.sql.gz'"
            f" --with-public-files '{inside}/stamp-files.tar'"
            f" --with-private-files '{inside}/stamp-private-files.tar'"
            ' --db-root-password "$MARIADB_ROOT_PASSWORD"',
        )

    def test_restore_prefers_the_encrypted_file_of_a_part(self):
        rolled = self.restore_with_backup_files("stamp-database.sql.gz", "stamp-database-enc.sql.gz")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        inside = f"/home/frappe/frappe-bench/sites/deploy-restore/{SITE}"
        self.assertEqual(
            self.restore_command(),
            f"bench --site '{SITE}' --force restore '{inside}/stamp-database-enc.sql.gz'"
            ' --db-root-password "$MARIADB_ROOT_PASSWORD"',
        )

    def test_restore_never_takes_the_private_files_for_the_public_files(self):
        rolled = self.restore_with_backup_files("stamp-database-enc.sql.gz", "stamp-private-files-enc.tar")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        inside = f"/home/frappe/frappe-bench/sites/deploy-restore/{SITE}"
        self.assertEqual(
            self.restore_command(),
            f"bench --site '{SITE}' --force restore '{inside}/stamp-database-enc.sql.gz'"
            f" --with-private-files '{inside}/stamp-private-files-enc.tar'"
            ' --db-root-password "$MARIADB_ROOT_PASSWORD"',
        )

    def test_restore_takes_public_files_whose_name_holds_the_private_mark(self):
        # Only the ending of a file name tells the private part from the public part.
        rolled = self.restore_with_backup_files(
            "old-private-files-stamp-database-enc.sql.gz", "old-private-files-stamp-files-enc.tar"
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        inside = f"/home/frappe/frappe-bench/sites/deploy-restore/{SITE}"
        self.assertEqual(
            self.restore_command(),
            f"bench --site '{SITE}' --force restore '{inside}/old-private-files-stamp-database-enc.sql.gz'"
            f" --with-public-files '{inside}/old-private-files-stamp-files-enc.tar'"
            ' --db-root-password "$MARIADB_ROOT_PASSWORD"',
        )

    def test_restore_takes_only_files_that_the_checked_list_names(self):
        # The checksum list is checked before the restore. A file that came later is in no list.
        rolled = self.restore_with_backup_files(
            "stamp-database.sql.gz",
            "stamp-files.tar",
            added_later=("old-database-enc.sql.gz", "old-files-enc.tar", "old-private-files-enc.tar"),
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        inside = f"/home/frappe/frappe-bench/sites/deploy-restore/{SITE}"
        self.assertEqual(
            self.restore_command(),
            f"bench --site '{SITE}' --force restore '{inside}/stamp-database.sql.gz'"
            f" --with-public-files '{inside}/stamp-files.tar'"
            ' --db-root-password "$MARIADB_ROOT_PASSWORD"',
        )

    def test_restore_passes_a_later_file_whose_name_holds_a_listed_name_and_a_line_break(self):
        # One line of such a name is a name of the checked list. The whole name is in no list.
        rolled = self.restore_with_backup_files(
            "stamp-database.sql.gz", added_later=("stamp-database.sql.gz\nextra-database-enc.sql.gz",)
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        inside = f"/home/frappe/frappe-bench/sites/deploy-restore/{SITE}"
        self.assertEqual(
            self.restore_command(),
            f"bench --site '{SITE}' --force restore '{inside}/stamp-database.sql.gz'"
            ' --db-root-password "$MARIADB_ROOT_PASSWORD"',
        )

    def test_restore_refuses_a_listed_file_whose_name_holds_a_backslash(self):
        # The checked list writes such a name in another way. The file must not count as absent.
        rolled = self.restore_with_backup_files("stamp-database.sql.gz", "stamp\\part-files.tar")
        self.assertNotEqual(rolled.returncode, 0)
        self.assertIn("is not a name Frappe writes", rolled.stderr)
        self.assertFalse(any("restore" in line or "dropdb" in line for line in self.calls()), self.calls())

    def test_restore_passes_a_later_file_that_only_a_comment_of_the_list_names(self):
        # sha256sum skips a comment, so the file that the comment names was never checked. The
        # comment holds the whole record of the later file, which is an empty file.
        record = f"{hashlib.sha256(b'').hexdigest()}  ./tenant/{SITE}/extra-database-enc.sql.gz"
        comment = "#" + record
        rolled = self.restore_with_backup_files(
            "stamp-database.sql.gz", added_later=("extra-database-enc.sql.gz",), list_comment=comment
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        inside = f"/home/frappe/frappe-bench/sites/deploy-restore/{SITE}"
        self.assertEqual(
            self.restore_command(),
            f"bench --site '{SITE}' --force restore '{inside}/stamp-database.sql.gz'"
            ' --db-root-password "$MARIADB_ROOT_PASSWORD"',
        )

    def test_restore_refuses_two_checked_files_of_one_part(self):
        part_pairs = (
            ("older-database.sql.gz", "newer-database.sql.gz"),
            ("older-database-enc.sql.gz", "newer-database-enc.sql.gz"),
            ("stamp-database.sql.gz", "older-files.tar", "newer-files.tar"),
            ("stamp-database.sql.gz", "older-private-files-enc.tar", "newer-private-files-enc.tar"),
        )
        for names in part_pairs:
            with self.subTest(names=names):
                self.log.unlink(missing_ok=True)
                shutil.rmtree(self.root, ignore_errors=True)
                rolled = self.restore_with_backup_files(*names)
                self.assertNotEqual(rolled.returncode, 0)
                self.assertIn("holds 2 files that end with", rolled.stderr)
                self.assertFalse(
                    any("restore" in line or "dropdb" in line for line in self.calls()), self.calls()
                )

    def test_restore_stops_when_a_file_or_the_list_cannot_be_read_again(self):
        # The first check of the whole backup passes. The second reading of one file fails.
        broken_tools = (
            (("sha256sum", f"-- ./tenant/{SITE}/stamp-files.tar", 1), "stamp-files.tar could not be read"),
            (("sha256sum", f"-- ./tenant/{SITE}/stamp-database-enc.sql.gz", 1),
             "stamp-database-enc.sql.gz could not be read"),
            (("grep", "-qxF", 2), "the list SHA256SUMS could not be read"),
        )
        for failing_tool, said in broken_tools:
            with self.subTest(failing_tool=failing_tool):
                self.log.unlink(missing_ok=True)
                shutil.rmtree(self.root, ignore_errors=True)
                rolled = self.restore_with_backup_files(
                    "stamp-database-enc.sql.gz", "stamp-database.sql.gz", "stamp-files.tar",
                    failing_tool=failing_tool,
                )
                self.assertNotEqual(rolled.returncode, 0)
                self.assertIn(said, rolled.stderr)
                self.assertFalse(
                    any("restore" in line or "dropdb" in line for line in self.calls()), self.calls()
                )

    def test_restore_takes_the_one_encrypted_file_when_two_plain_files_exist(self):
        rolled = self.restore_with_backup_files(
            "older-database.sql.gz", "newer-database.sql.gz", "stamp-database-enc.sql.gz"
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertIn("restore '/home/frappe/frappe-bench/sites/deploy-restore/"
                      f"{SITE}/stamp-database-enc.sql.gz'", self.restore_command())

    def test_restore_without_a_database_file_changes_no_database(self):
        rolled = self.restore_with_backup_files("stamp-files-enc.tar", "stamp-private-files-enc.tar")
        self.assertNotEqual(rolled.returncode, 0)
        self.assertIn(f"holds no database file of {SITE}", rolled.stderr)
        self.assertFalse(
            any("restore" in line or "dropdb" in line for line in self.calls()), self.calls()
        )

    def test_restore_refuses_a_file_name_that_could_change_the_command(self):
        # Two database files of one site would stop the restore earlier, for another reason.
        backups_with_an_unsafe_name = (
            ("stamp';id;'-database.sql.gz",),
            ("stamp-database.sql.gz", "stamp$(id)-files.tar"),
            ("stamp-database.sql.gz", "stamp`id`-private-files-enc.tar"),
        )
        for names in backups_with_an_unsafe_name:
            with self.subTest(names=names):
                self.log.unlink(missing_ok=True)
                shutil.rmtree(self.root, ignore_errors=True)
                rolled = self.restore_with_backup_files(*names)
                self.assertNotEqual(rolled.returncode, 0)
                self.assertIn("is not a name Frappe writes", rolled.stderr)
                self.assertFalse(
                    any("restore" in line or "dropdb" in line for line in self.calls()), self.calls()
                )
