"""G-55 point-in-time recovery drill from the binary log, on this Mac only.

The drill starts a throwaway database container from the image of the local tenant stack
(dev/compose.tenant.yaml). The container has no network and no published port. Then:

1. It writes starting rows and takes a full logical backup. The backup records its
   binary log position.
2. It writes more rows and changes some. These stand for the work of the last hour.
3. It records the binary log position and the table state. Then it drops the database.
   This is the accident.
4. It restores the backup and replays the binary log from the backup position up to
   the position before the accident.
5. It compares every row, in id order, with the recorded rows. Equal rows mean "pass".

The container and its volume are always removed at the end. The drill never touches
a server or the running development stack.

Usage: python3 -I dev/binlog_drill.py --result result.json
"""

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEV = Path(__file__).resolve().parent
TENANT_COMPOSE = DEV / "compose.tenant.yaml"
NAME = re.compile(r"fs-binlog-drill-[a-z0-9-]+")
BINLOG_FILE = re.compile(r"mysql-bin\.[0-9]{6}")
# The dump stays inside the throwaway container; it is removed with the container.
DUMP = "/root/drill.sql"
# All SQL is constant text. seq_1_to_N tables come from the built-in Sequence engine.
# The client opens without a default database, so every table names the drill database.
SETUP_SQL = (
    "CREATE DATABASE drill; "
    "CREATE TABLE drill.note (id INT AUTO_INCREMENT PRIMARY KEY, "
    "body VARCHAR(64) NOT NULL, changed DATETIME NOT NULL); "
    "INSERT INTO drill.note (body, changed) "
    "SELECT CONCAT('start-', seq), '2026-01-01 00:00:00' FROM drill.seq_1_to_20;"
)
# Work after the backup. It stands for the last hour before the accident.
LAST_HOUR_SQL = (
    "INSERT INTO drill.note (body, changed) "
    "SELECT CONCAT('last-hour-', seq), '2026-01-01 00:00:00' FROM drill.seq_1_to_40; "
    "UPDATE drill.note SET body = CONCAT(body, '-edited'), changed = NOW() WHERE id % 7 = 0; "
    "DELETE FROM drill.note WHERE id % 11 = 0;"
)
# Every row in id order. An order-free sum (for example BIT_XOR of CRC32) stays equal when
# two rows swap their bodies, so the drill compares the full rows instead.
STATE_SQL = "SELECT id, body, changed FROM drill.note ORDER BY id;"
# Values reach the shell scripts as positional parameters; they are never joined into the text.
DUMP_SCRIPT = 'mariadb-dump --single-transaction --master-data=2 --databases drill > "$1"'
HEADER_SCRIPT = 'head -c 65536 "$1" | grep -m1 MASTER_LOG_FILE'
RESTORE_SCRIPT = 'mariadb < "$1"'
REPLAY = "/root/replay.sql"
# No pipe: in "reader | mariadb" only the last exit code counts. The reader writes a file first,
# so its own failure stops the script before anything is replayed.
REPLAY_SCRIPT = (
    'out="$1"; start="$2"; stop="$3"; shift 3; cd /var/lib/mysql && '
    'mariadb-binlog --start-position="$start" --stop-position="$stop" "$@" > "$out" && '
    'mariadb < "$out"'
)
READY_TRIES = 90
# Local Colima profiles only; the active Docker context may point at another server.
CONTEXTS = {"factory": "colima-factory", "default": "colima"}
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")


class DrillError(Exception):
    def __init__(self, message, report=None):
        super().__init__(message)
        # A finished drill whose cleanup failed keeps its report here.
        self.report = report


def stack_image(compose=TENANT_COMPOSE):
    """The pinned database image of the local tenant stack."""
    match = re.search(r"tenant-db:\s*\n\s*image:\s*(\S+)", compose.read_text(encoding="utf-8"))
    if not match:
        raise DrillError("tenant-db image not found in compose.tenant.yaml")
    return match.group(1)


def docker_cli(args, stdin=None, profile="factory"):
    if profile not in CONTEXTS:
        raise DrillError("profile must be factory or default")
    docker = shutil.which("docker")
    if not docker:
        raise DrillError("docker command not found")
    # --context names the local profile; DOCKER_HOST and DOCKER_CONTEXT must not redirect it.
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKER_HOST", "DOCKER_CONTEXT")}
    completed = subprocess.run(
        [docker, "--context", CONTEXTS[profile], *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if completed.returncode != 0:
        raise DrillError(f"docker {args[0]} failed: {completed.stderr.strip()[-400:]}")
    return completed.stdout


def run_drill(docker, image, name, sleep=time.sleep):
    if not NAME.fullmatch(name):
        raise DrillError("container name must start with fs-binlog-drill-")

    # Every call after the start targets the container id, not the name. Another container
    # could take the name during the drill.
    def sql(text):
        return docker(["exec", "-i", container, "mariadb", "-N", "-B"], stdin=text)

    def shell(script, *params):
        return docker(["exec", container, "sh", "-c", script, "sh", *params])

    container = None
    try:
        started = docker(
            [
                "run",
                "-d",
                "--name",
                name,
                "--network=none",
                "-e",
                "MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1",
                image,
                "--log-bin=mysql-bin",
                "--binlog-format=ROW",
                "--server-id=1",
            ]
        ).strip()
        if not CONTAINER_ID.fullmatch(started):
            raise DrillError("docker run returned no container id")
        container = started
        for attempt in range(READY_TRIES):
            try:
                docker(["exec", container, "healthcheck.sh", "--connect", "--innodb_initialized"])
                break
            except DrillError:
                if attempt == READY_TRIES - 1:
                    raise
                sleep(1)

        sql(SETUP_SQL)
        shell(DUMP_SCRIPT, DUMP)
        header = shell(HEADER_SCRIPT, DUMP)
        found = re.search(r"MASTER_LOG_FILE='([^']+)',\s*MASTER_LOG_POS=(\d+)", header)
        if not found:
            raise DrillError("backup has no binary log position")
        start_file, start_pos = found.group(1), int(found.group(2))

        sql(LAST_HOUR_SQL)

        # An empty answer means the binary log is off; there is nothing to replay.
        # The position must be whole digits; "123bad" must not pass as 123.
        status = re.match(r"(\S+)\s+(\d+)(?:\s|$)", sql("SHOW MASTER STATUS;").strip())
        if not status:
            raise DrillError("server reports no binary log position")
        stop_file, stop_pos = status.group(1), int(status.group(2))
        expected = sql(STATE_SQL)

        sql("DROP DATABASE drill;")

        logs = [line.split()[0] for line in sql("SHOW BINARY LOGS;").splitlines() if line.strip()]
        if start_file not in logs or stop_file not in logs:
            raise DrillError("binary log files of the drill are missing")
        files = logs[logs.index(start_file) : logs.index(stop_file) + 1]
        if not all(BINLOG_FILE.fullmatch(file) for file in files):
            raise DrillError("unexpected binary log file name")

        shell(RESTORE_SCRIPT, DUMP)
        shell(REPLAY_SCRIPT, REPLAY, str(start_pos), str(stop_pos), *files)
        restored = sql(STATE_SQL)

        report = {
            "requirement": "G-55",
            "status": "pass" if restored == expected else "fail",
            "image": image,
            "backup_position": f"{start_file}:{start_pos}",
            "stop_position": f"{stop_file}:{stop_pos}",
            "binary_logs_replayed": files,
            # The full rows stay out of the report; the row count and a digest identify them.
            "expected_rows": len(expected.splitlines()),
            "restored_rows": len(restored.splitlines()),
            "expected_sha256": hashlib.sha256(expected.encode("utf-8")).hexdigest(),
            "restored_sha256": hashlib.sha256(restored.encode("utf-8")).hexdigest(),
        }
    except BaseException as error:
        # Remove only the container this run started, by its id. If the start failed,
        # the name may belong to another container, so nothing is removed.
        # Keep the first error first; a failing cleanup is added after it, never instead of it.
        if container:
            try:
                docker(["rm", "-f", "-v", container])
            except Exception as cleanup:
                left = f"cleanup also failed, container {container} and its volume may remain: {cleanup}"
                if isinstance(error, Exception):
                    raise DrillError(f"{error}; {left}") from error
                print(f"binlog drill: {left}", file=sys.stderr)
        raise
    try:
        docker(["rm", "-f", "-v", container])
    except Exception as cleanup:
        raise DrillError(
            f"drill ended with {report['status']}, but cleanup failed, "
            f"container {container} and its volume may remain: {cleanup}",
            report=report,
        ) from cleanup
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--result", type=Path, required=True, help="JSON result file")
    parser.add_argument(
        "--profile",
        choices=sorted(CONTEXTS),
        default=os.environ.get("FS_COLIMA_PROFILE", "factory"),
        help="local Colima profile (default: FS_COLIMA_PROFILE or factory)",
    )
    args = parser.parse_args(argv)
    if args.profile not in CONTEXTS:
        parser.error("FS_COLIMA_PROFILE must be factory or default")

    def docker(call, stdin=None):
        return docker_cli(call, stdin, profile=args.profile)

    name = f"fs-binlog-drill-{secrets.token_hex(4)}"
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        report = run_drill(docker, stack_image(), name)
    except DrillError as error:
        # Add the error to a finished report; never replace its comparison.
        report = dict(error.report or {"requirement": "G-55"})
        report["status"] = "fail"
        report["error"] = str(error)
    except Exception as error:
        # Any other error must still replace an old "pass" in a reused result file.
        report = {"requirement": "G-55", "status": "fail", "error": f"{type(error).__name__}: {error}"}
    report["started"] = started
    report["container"] = name
    report["docker_context"] = CONTEXTS[args.profile]
    args.result.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"binlog drill: {report['status']}")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
