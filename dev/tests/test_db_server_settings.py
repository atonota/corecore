"""G-55 database server settings and the local binlog recovery drill."""

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

DEV = Path(__file__).resolve().parents[1]
SETTINGS = DEV / "db_server_settings.json"
SIZING = DEV / "worker_sizing.json"
GIB = 1024**3
MIB = 1024**2


def load(name):
    spec = importlib.util.spec_from_file_location(name, DEV / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


db = load("db_server_settings")
drill = load("binlog_drill")


class BufferPoolTest(unittest.TestCase):
    """G-55: innodb_buffer_pool_size is about 60-70 % of the server RAM."""

    def test_three_ram_sizes_stay_between_60_and_70_percent(self):
        for ram in (4 * GIB, 16 * GIB, 64 * GIB):
            with self.subTest(ram_gib=ram // GIB):
                size = db.buffer_pool_bytes(ram)
                self.assertGreaterEqual(size, 0.60 * ram)
                self.assertLessEqual(size, 0.70 * ram)
                self.assertEqual(size % db.BUFFER_POOL_CHUNK, 0)

    def test_known_values(self):
        self.assertEqual(db.buffer_pool_bytes(16 * GIB), 10624 * MIB)
        self.assertEqual(db.buffer_pool_bytes(4 * GIB), 2560 * MIB)

    def test_odd_ram_size_rounds_into_the_range(self):
        ram = 1536 * MIB
        size = db.buffer_pool_bytes(ram)
        self.assertGreaterEqual(size, 0.60 * ram)
        self.assertLessEqual(size, 0.70 * ram)

    def test_too_small_ram_is_refused(self):
        with self.assertRaises(ValueError):
            db.buffer_pool_bytes(256 * MIB)


class ConnectionsTest(unittest.TestCase):
    """G-55: max_connections >= sum(worker x thread) + background + margin."""

    def test_limit_is_not_below_the_worker_total(self):
        sizing = json.loads(SIZING.read_text(encoding="utf-8"))
        group = sizing["release_group"]
        for benches in (1, 3, 10):
            with self.subTest(benches=benches):
                workers = benches * (
                    group["max_gunicorn_workers"] * group["gunicorn_threads_per_worker"]
                    + group["max_background_workers"]
                )
                limit = db.max_connections(group, benches=benches, margin=0)
                self.assertGreaterEqual(limit, workers)

    def test_margin_is_added(self):
        group = {"max_gunicorn_workers": 4, "gunicorn_threads_per_worker": 2, "max_background_workers": 3}
        # 4 x 2 + 3 + 1 scheduler = 12 per bench.
        self.assertEqual(db.max_connections(group, benches=2, margin=0), 24)
        self.assertEqual(db.max_connections(group, benches=2, margin=30), 54)

    def test_bad_input_is_refused(self):
        group = {"max_gunicorn_workers": 4, "gunicorn_threads_per_worker": 2, "max_background_workers": 3}
        for benches, margin in ((0, 10), (1, -1), (True, 10)):
            with self.subTest(benches=benches, margin=margin), self.assertRaises(ValueError):
                db.max_connections(group, benches=benches, margin=margin)


class SettingsFileTest(unittest.TestCase):
    def setUp(self):
        self.settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
        self.fields = self.settings["database_server"]

    def test_audit_log_is_on_write_only_and_kept_365_days(self):
        self.assertEqual(self.fields["is_database_audit_log_enabled"], 1)
        self.assertEqual(self.fields["audit_log_retention_days"], 365)
        events = self.settings["mariadb_system_variables"]["server_audit_events"]
        self.assertEqual(set(events.split(",")), {"QUERY_DDL", "QUERY_DML_NO_SELECT"})

    def test_performance_schema_physical_backup_and_binlog(self):
        self.assertEqual(self.fields["is_performance_schema_enabled"], 1)
        self.assertEqual(self.fields["enable_physical_backup"], 1)
        self.assertEqual(self.fields["enable_binlog_indexing"], 1)
        days = self.fields["binlog_retention_days"]
        self.assertIsInstance(days, int)
        self.assertGreaterEqual(days, 1)
        self.assertEqual(self.fields["memory_allocator"], "jemalloc")

    def test_slow_query_log_threshold_is_one_second(self):
        # G-149: Press turns the slow query log on, but MariaDB keeps a 10 s default.
        # Press accepts long_query_time as a dynamic server variable (Str).
        self.assertEqual(self.settings["mariadb_system_variables"]["long_query_time"], "1")

    def test_no_secret_like_keys(self):
        text = SETTINGS.read_text(encoding="utf-8").lower()
        for word in ("password", "secret", "token", "key_id"):
            self.assertNotIn(word, text)


class RenderTest(unittest.TestCase):
    def test_render_fills_calculated_variables(self):
        out = db.render(ram_bytes=16 * GIB, benches=2)
        variables = out["mariadb_system_variables"]
        self.assertEqual(variables["innodb_buffer_pool_size"], str(10624 * MIB))
        sizing = json.loads(SIZING.read_text(encoding="utf-8"))["release_group"]
        margin = json.loads(SETTINGS.read_text(encoding="utf-8"))["connection_margin"]
        self.assertEqual(
            variables["max_connections"], str(db.max_connections(sizing, benches=2, margin=margin))
        )
        self.assertEqual(variables["tmp_table_size"], variables["max_heap_table_size"])
        self.assertEqual(out["database_server"]["audit_log_retention_days"], 365)

    def test_cli_prints_json(self):
        completed = subprocess.run(
            [sys.executable, "-B", str(DEV / "db_server_settings.py"), "--ram-gib", "16", "--benches", "1"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        out = json.loads(completed.stdout)
        self.assertIn("innodb_buffer_pool_size", out["mariadb_system_variables"])

    def test_cli_refuses_too_small_ram(self):
        completed = subprocess.run(
            [sys.executable, "-B", str(DEV / "db_server_settings.py"), "--ram-gib", "0.25"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 2)


CONTAINER_ID = "c0ffee" * 10 + "abcd"  # 64 hex characters, like docker run -d


class FakeDocker:
    """Records docker calls and answers the drill's queries."""

    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def __call__(self, args, stdin=None):
        self.calls.append(list(args))
        sql = stdin or ""
        joined = " ".join(args)
        if self.fail_on and self.fail_on in joined + sql:
            raise drill.DrillError(f"fake failure at {self.fail_on}")
        if args[:2] == ["run", "-d"]:
            return CONTAINER_ID + "\n"
        if "SHOW MASTER STATUS" in sql:
            return "mysql-bin.000002\t900\n"
        if "SHOW BINARY LOGS" in sql:
            return "mysql-bin.000001\t300\nmysql-bin.000002\t900\n"
        if drill.STATE_SQL in sql:
            return "1\tstart-1\t2026-01-01 00:00:00\n2\tstart-2\t2026-01-01 00:00:00\n"
        if "head -c" in joined:
            return "-- CHANGE MASTER TO MASTER_LOG_FILE='mysql-bin.000001', MASTER_LOG_POS=300;\n"
        return ""


class DrillTest(unittest.TestCase):
    def test_container_is_isolated_and_always_removed(self):
        docker = FakeDocker()
        outcome = drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-t1")
        self.assertEqual(outcome["status"], "pass")
        start = docker.calls[0]
        self.assertEqual(start[:2], ["run", "-d"])
        self.assertIn("--network=none", start)
        self.assertIn("--log-bin=mysql-bin", start)
        self.assertNotIn("-p", start)
        self.assertEqual(docker.calls[-1], ["rm", "-f", "-v", CONTAINER_ID])

    def test_replay_stops_before_the_accident(self):
        docker = FakeDocker()
        drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-t2")
        replay = [c for c in docker.calls if any("mariadb-binlog" in part for part in c)]
        self.assertEqual(len(replay), 1)
        # Values travel as positional parameters after the constant script, never inside it.
        call = replay[0]
        script = call[call.index("-c") + 1]
        self.assertEqual(
            call[call.index("-c") + 2 :],
            ["sh", drill.REPLAY, "300", "900", "mysql-bin.000001", "mysql-bin.000002"],
        )
        self.assertNotIn("300", script)
        self.assertNotIn("mysql-bin.0", script)

    def test_sql_and_shell_text_is_constant(self):
        docker = FakeDocker()
        drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-t6")
        constants = {
            drill.SETUP_SQL,
            drill.LAST_HOUR_SQL,
            drill.STATE_SQL,
            drill.DUMP_SCRIPT,
            drill.HEADER_SCRIPT,
            drill.RESTORE_SCRIPT,
            drill.REPLAY_SCRIPT,
            "SHOW MASTER STATUS;",
            "SHOW BINARY LOGS;",
            "DROP DATABASE drill;",
        }
        for call in docker.calls:
            if "-c" in call:
                self.assertIn(call[call.index("-c") + 1], constants)

    def test_unexpected_binlog_name_is_refused(self):
        docker = FakeDocker()
        original = docker.__call__

        def answer(args, stdin=None):
            if stdin and "SHOW BINARY LOGS" in stdin:
                docker.calls.append(list(args))
                return "mysql-bin.000001\t300\nmysql-bin.000001;rm\t1\nmysql-bin.000002\t900\n"
            return original(args, stdin)

        with self.assertRaises(drill.DrillError):
            drill.run_drill(answer, image="mariadb:test", name="fs-binlog-drill-t7")
        self.assertEqual(docker.calls[-1], ["rm", "-f", "-v", CONTAINER_ID])

    def test_checksum_mismatch_fails(self):
        docker = FakeDocker()
        original = docker.__call__
        seen = []

        def answer(args, stdin=None):
            out = original(args, stdin)
            if stdin and drill.STATE_SQL in stdin:
                seen.append(1)
                if len(seen) > 1:
                    return "1\tstart-1\t2026-01-01 00:00:00\n"
            return out

        outcome = drill.run_drill(answer, image="mariadb:test", name="fs-binlog-drill-t3")
        self.assertEqual(outcome["status"], "fail")
        self.assertEqual(docker.calls[-1], ["rm", "-f", "-v", CONTAINER_ID])

    def test_state_query_reads_every_row_in_id_order(self):
        # An order-free sum such as BIT_XOR(CRC32(...)) stays equal when two rows swap bodies.
        query = " ".join(drill.STATE_SQL.split()).upper()
        self.assertIn("SELECT ID, BODY, CHANGED FROM DRILL.NOTE", query)
        self.assertTrue(query.rstrip("; ").endswith("ORDER BY ID"))
        for word in ("BIT_XOR", "CRC32", "COUNT(", "SUM("):
            self.assertNotIn(word, query)

    def test_swapped_bodies_fail(self):
        docker = FakeDocker()
        original = docker.__call__
        seen = []
        rows = "1\tstart-1\t2026-01-01 00:00:00\n2\tstart-2\t2026-01-01 00:00:00\n"
        swapped = "1\tstart-2\t2026-01-01 00:00:00\n2\tstart-1\t2026-01-01 00:00:00\n"

        def answer(args, stdin=None):
            out = original(args, stdin)
            if stdin and drill.STATE_SQL in stdin:
                seen.append(1)
                return rows if len(seen) == 1 else swapped
            return out

        outcome = drill.run_drill(answer, image="mariadb:test", name="fs-binlog-drill-t8")
        self.assertEqual(outcome["status"], "fail")
        self.assertEqual(outcome["expected_rows"], 2)
        self.assertEqual(outcome["restored_rows"], 2)
        self.assertNotEqual(outcome["expected_sha256"], outcome["restored_sha256"])

    def test_failure_still_removes_the_container(self):
        docker = FakeDocker(fail_on="DROP DATABASE")
        with self.assertRaises(drill.DrillError):
            drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-t4")
        self.assertEqual(docker.calls[-1], ["rm", "-f", "-v", CONTAINER_ID])

    def test_cleanup_error_does_not_hide_the_first_error(self):
        def docker(args, stdin=None):
            if args[0] == "run":
                return CONTAINER_ID + "\n"
            raise drill.DrillError(f"fake {args[0]} failure")

        with self.assertRaisesRegex(drill.DrillError, "fake exec failure"):
            drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-t5", sleep=lambda _: None)

    def test_failed_start_removes_nothing(self):
        # The name may belong to another container; a failed start must not delete it.
        docker = FakeDocker(fail_on="run -d")
        with self.assertRaises(drill.DrillError):
            drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-t8")
        self.assertFalse([c for c in docker.calls if c[0] == "rm"])

    def test_cleanup_uses_the_started_container_id_not_the_name(self):
        docker = FakeDocker(fail_on="DROP DATABASE")
        with self.assertRaises(drill.DrillError):
            drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-t9")
        removals = [c for c in docker.calls if c[0] == "rm"]
        self.assertEqual(removals, [["rm", "-f", "-v", CONTAINER_ID]])

    def test_replay_does_not_hide_a_binlog_reader_failure(self):
        # In "reader | mariadb" only the last exit code counts, so a reader error could pass.
        script = drill.REPLAY_SCRIPT
        self.assertNotIn("|", script)
        reader = script.index("mariadb-binlog")
        self.assertIn("&&", script[reader:])
        self.assertIn("mariadb <", script[reader:])

    def test_handoff_commands_run_from_the_repository_root(self):
        handoff = (DEV.parent / "docs" / "handoff" / "g55-db-server.md").read_text(encoding="utf-8")
        for command in re.findall(r"^python3 -I (\S+)", handoff, re.MULTILINE):
            self.assertTrue((DEV.parent / command).is_file(), command)
        self.assertIn("python3 -I dev/binlog_drill.py", handoff)
        self.assertIn("python3 -I dev/db_server_settings.py", handoff)

    def test_every_exec_targets_the_started_container_id(self):
        # Another container could take the name during the drill; DROP DATABASE must not reach it.
        docker = FakeDocker()
        drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-t10")
        execs = [c for c in docker.calls if c[0] == "exec"]
        self.assertTrue(execs)
        for call in execs:
            target = call[2] if call[1] == "-i" else call[1]
            self.assertEqual(target, CONTAINER_ID, call)

    def test_sequence_tables_name_the_drill_database(self):
        # The client starts without a default database, so bare seq_1_to_N does not resolve.
        for text in (drill.SETUP_SQL, drill.LAST_HOUR_SQL):
            tables = re.findall(r"\bFROM\s+([\w.]+)", text)
            self.assertTrue(tables)
            for table in tables:
                self.assertTrue(table.startswith("drill."), table)

    def test_docker_cli_pins_the_local_colima_context(self):
        seen = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            seen["env"] = kwargs.get("env")
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

        environ = {"PATH": "/usr/bin", "DOCKER_HOST": "tcp://remote:2376", "DOCKER_CONTEXT": "remote"}
        with (
            mock.patch.object(drill.shutil, "which", return_value="/usr/local/bin/docker"),
            mock.patch.object(drill.subprocess, "run", side_effect=fake_run),
            mock.patch.dict(drill.os.environ, environ, clear=True),
        ):
            drill.docker_cli(["ps"])
            self.assertEqual(
                seen["command"][:4], ["/usr/local/bin/docker", "--context", "colima-factory", "ps"]
            )
            self.assertNotIn("DOCKER_HOST", seen["env"])
            self.assertNotIn("DOCKER_CONTEXT", seen["env"])
            drill.docker_cli(["ps"], profile="default")
            self.assertEqual(seen["command"][1:3], ["--context", "colima"])
        with self.assertRaises(drill.DrillError):
            drill.docker_cli(["ps"], profile="remote")

    def test_only_drill_container_names_are_accepted(self):
        with self.assertRaises(drill.DrillError):
            drill.run_drill(FakeDocker(), image="mariadb:test", name="tenant-db")

    def test_image_comes_from_the_local_stack(self):
        image = drill.stack_image()
        self.assertTrue(image.startswith("mariadb:"))
        self.assertIn("@sha256:", image)


class DrillErrorPathTest(unittest.TestCase):
    """Error paths of the drill: an empty binlog position and a failing cleanup."""

    def empty_master_status(self):
        docker = FakeDocker()
        original = docker.__call__

        def answer(args, stdin=None):
            if stdin and "SHOW MASTER STATUS" in stdin:
                docker.calls.append(list(args))
                return ""  # binary log is off: the query returns no row
            return original(args, stdin)

        return docker, answer

    def run_main(self, docker, result_file):
        def fake_cli(call, stdin=None, profile="factory"):
            return docker(call, stdin)

        with (
            mock.patch.object(drill, "docker_cli", side_effect=fake_cli),
            mock.patch.object(drill, "stack_image", return_value="mariadb:test"),
            mock.patch("sys.stdout"),
        ):
            return drill.main(["--result", str(result_file), "--profile", "factory"])

    def test_empty_master_status_is_a_drill_error(self):
        docker, answer = self.empty_master_status()
        with self.assertRaisesRegex(drill.DrillError, "binary log position"):
            drill.run_drill(answer, image="mariadb:test", name="fs-binlog-drill-e1")
        self.assertEqual(docker.calls[-1], ["rm", "-f", "-v", CONTAINER_ID])

    def test_empty_master_status_overwrites_an_old_pass(self):
        docker, answer = self.empty_master_status()
        with tempfile.TemporaryDirectory() as folder:
            result_file = Path(folder) / "result_file.json"
            result_file.write_text(json.dumps({"requirement": "G-55", "status": "pass"}), encoding="utf-8")
            code = self.run_main(answer, result_file)
            report = json.loads(result_file.read_text(encoding="utf-8"))
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "fail")
        self.assertIn("binary log position", report["error"])

    def test_unexpected_error_still_writes_a_fail_report(self):
        def docker(args, stdin=None):
            raise ValueError("unexpected answer")

        with tempfile.TemporaryDirectory() as folder:
            result_file = Path(folder) / "result_file.json"
            result_file.write_text(json.dumps({"requirement": "G-55", "status": "pass"}), encoding="utf-8")
            code = self.run_main(docker, result_file)
            report = json.loads(result_file.read_text(encoding="utf-8"))
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "fail")
        self.assertIn("unexpected answer", report["error"])

    def cleanup_also_fails(self):
        def docker(args, stdin=None):
            if args[:2] == ["run", "-d"]:
                return CONTAINER_ID + "\n"
            if args[0] == "rm":
                raise drill.DrillError("fake rm failure")
            raise drill.DrillError("fake exec failure")

        return docker

    def test_failing_cleanup_is_reported_with_the_first_error(self):
        with self.assertRaises(drill.DrillError) as caught:
            drill.run_drill(
                self.cleanup_also_fails(), image="mariadb:test", name="fs-binlog-drill-e2", sleep=lambda _: None
            )
        message = str(caught.exception)
        self.assertIn("fake exec failure", message)
        self.assertIn("fake rm failure", message)
        # The person must know which container and volume may still be on disk.
        self.assertIn(CONTAINER_ID, message)
        self.assertLess(message.index("fake exec failure"), message.index("fake rm failure"))

    def test_report_shows_both_errors_when_cleanup_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            result_file = Path(folder) / "result_file.json"
            with mock.patch.object(drill, "READY_TRIES", 1):
                code = self.run_main(self.cleanup_also_fails(), result_file)
            report = json.loads(result_file.read_text(encoding="utf-8"))
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "fail")
        self.assertIn("fake exec failure", report["error"])
        self.assertIn("fake rm failure", report["error"])
        self.assertIn(CONTAINER_ID, report["error"])

    def test_malformed_master_position_is_refused(self):
        docker = FakeDocker()
        original = docker.__call__

        def answer(args, stdin=None):
            if stdin and "SHOW MASTER STATUS" in stdin:
                docker.calls.append(list(args))
                return "mysql-bin.000002\t123bad\n"
            return original(args, stdin)

        with self.assertRaisesRegex(drill.DrillError, "binary log position"):
            drill.run_drill(answer, image="mariadb:test", name="fs-binlog-drill-e3")

    def test_cleanup_os_error_keeps_the_first_error_and_container(self):
        def docker(args, stdin=None):
            if args[:2] == ["run", "-d"]:
                return CONTAINER_ID + "\n"
            if args[0] == "rm":
                raise OSError("fake rm os error")
            raise drill.DrillError("fake exec failure")

        with self.assertRaises(drill.DrillError) as caught:
            drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-e4", sleep=lambda _: None)
        message = str(caught.exception)
        self.assertIn("fake exec failure", message)
        self.assertIn("fake rm os error", message)
        self.assertIn(CONTAINER_ID, message)

    def test_cleanup_failure_after_a_finished_drill_names_the_container(self):
        docker = FakeDocker(fail_on="rm -f")
        with self.assertRaises(drill.DrillError) as caught:
            drill.run_drill(docker, image="mariadb:test", name="fs-binlog-drill-e5")
        self.assertIn(CONTAINER_ID, str(caught.exception))

    def test_row_mismatch_and_cleanup_failure_keep_both_in_the_report(self):
        docker = FakeDocker(fail_on="rm -f")
        original = docker.__call__
        answers = iter(["1\tstart-1\n2\tstart-2\n", "1\tstart-1\n"])

        def answer(args, stdin=None):
            if stdin and drill.STATE_SQL in stdin:
                docker.calls.append(list(args))
                return next(answers)  # the restored rows differ from the expected rows
            return original(args, stdin)

        with tempfile.TemporaryDirectory() as folder:
            result_file = Path(folder) / "result_file.json"
            code = self.run_main(answer, result_file)
            report = json.loads(result_file.read_text(encoding="utf-8"))
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "fail")
        # The comparison of the first failure stays in the report.
        self.assertEqual(report["expected_rows"], 2)
        self.assertEqual(report["restored_rows"], 1)
        self.assertNotEqual(report["expected_sha256"], report["restored_sha256"])
        # The cleanup failure is added to it, with the container that may remain.
        self.assertIn("fake failure at rm -f", report["error"])
        self.assertIn(CONTAINER_ID, report["error"])

if __name__ == "__main__":
    unittest.main()
