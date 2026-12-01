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
5. It compares the table with the recorded state. Equal state means "pass".

The container and its volume are always removed at the end. The drill never touches
a server or the running development stack.

Usage: python3 -I dev/binlog_drill.py --result result.json
"""

import argparse
import json
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEV = Path(__file__).resolve().parent
TENANT_COMPOSE = DEV / "compose.tenant.yaml"
NAME = re.compile(r"fs-binlog-drill-[a-z0-9-]+")
DUMP = "/tmp/drill.sql"
STATE_SQL = "SELECT COUNT(*), COALESCE(BIT_XOR(CRC32(CONCAT_WS('|', id, body, changed))), 0) FROM drill.note;"
START_ROWS = 20
LAST_HOUR_ROWS = 40
READY_TRIES = 90


class DrillError(Exception):
    pass


def stack_image(compose=TENANT_COMPOSE):
    """The pinned database image of the local tenant stack."""
    match = re.search(r"tenant-db:\s*\n\s*image:\s*(\S+)", compose.read_text(encoding="utf-8"))
    if not match:
        raise DrillError("tenant-db image not found in compose.tenant.yaml")
    return match.group(1)


def docker_cli(args, stdin=None):
    completed = subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise DrillError(f"docker {args[0]} failed: {completed.stderr.strip()[-400:]}")
    return completed.stdout


def _rows(values):
    return ", ".join(f"('{body}', '2026-01-01 00:00:00')" for body in values)


def run_drill(docker, image, name, sleep=time.sleep):
    if not NAME.fullmatch(name):
        raise DrillError("container name must start with fs-binlog-drill-")

    def sql(text):
        return docker(["exec", "-i", name, "mariadb", "-N", "-B"], stdin=text)

    def shell(script):
        return docker(["exec", name, "sh", "-c", script])

    try:
        docker(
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
        )
        for attempt in range(READY_TRIES):
            try:
                docker(["exec", name, "healthcheck.sh", "--connect", "--innodb_initialized"])
                break
            except DrillError:
                if attempt == READY_TRIES - 1:
                    raise
                sleep(1)

        sql(
            "CREATE DATABASE drill; "
            "CREATE TABLE drill.note (id INT AUTO_INCREMENT PRIMARY KEY, "
            "body VARCHAR(64) NOT NULL, changed DATETIME NOT NULL); "
            f"INSERT INTO drill.note (body, changed) VALUES "
            f"{_rows(f'start-{n}' for n in range(START_ROWS))};"
        )

        shell(f"mariadb-dump --single-transaction --master-data=2 --databases drill > {DUMP}")
        header = shell(f"head -c 65536 {DUMP} | grep -m1 MASTER_LOG_FILE")
        found = re.search(r"MASTER_LOG_FILE='([^']+)',\s*MASTER_LOG_POS=(\d+)", header)
        if not found:
            raise DrillError("backup has no binary log position")
        start_file, start_pos = found.group(1), int(found.group(2))

        sql(
            f"INSERT INTO drill.note (body, changed) VALUES "
            f"{_rows(f'last-hour-{n}' for n in range(LAST_HOUR_ROWS))}; "
            "UPDATE drill.note SET body = CONCAT(body, '-edited'), changed = NOW() "
            "WHERE id % 7 = 0; DELETE FROM drill.note WHERE id % 11 = 0;"
        )

        stop_file, stop_pos = sql("SHOW MASTER STATUS;").split()[:2]
        stop_pos = int(stop_pos)
        expected = sql(STATE_SQL).strip()

        sql("DROP DATABASE drill;")

        logs = [line.split()[0] for line in sql("SHOW BINARY LOGS;").splitlines() if line.strip()]
        if start_file not in logs or stop_file not in logs:
            raise DrillError("binary log files of the drill are missing")
        files = logs[logs.index(start_file) : logs.index(stop_file) + 1]

        shell(f"mariadb < {DUMP}")
        shell(
            "cd /var/lib/mysql && mariadb-binlog "
            f"--start-position={start_pos} --stop-position={stop_pos} "
            f"{' '.join(files)} | mariadb"
        )
        restored = sql(STATE_SQL).strip()

        report = {
            "requirement": "G-55",
            "status": "pass" if restored == expected else "fail",
            "image": image,
            "backup_position": f"{start_file}:{start_pos}",
            "stop_position": f"{stop_file}:{stop_pos}",
            "binary_logs_replayed": files,
            "expected_state": expected,
            "restored_state": restored,
        }
    except BaseException:
        # Keep the first error; a failing cleanup must not replace it.
        try:
            docker(["rm", "-f", "-v", name])
        except DrillError:
            pass
        raise
    docker(["rm", "-f", "-v", name])
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--result", type=Path, required=True, help="JSON result file")
    args = parser.parse_args(argv)
    name = f"fs-binlog-drill-{secrets.token_hex(4)}"
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        report = run_drill(docker_cli, stack_image(), name)
    except DrillError as error:
        report = {"requirement": "G-55", "status": "fail", "error": str(error)}
    report["started"] = started
    report["container"] = name
    args.result.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"binlog drill: {report['status']}")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
