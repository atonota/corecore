"""Database server settings for G-55.

The fixed values live in db_server_settings.json. Two values depend on the server:
- innodb_buffer_pool_size is 60-70 % of the RAM,
- max_connections covers every worker thread, background worker and scheduler of the
  benches on the server, plus a margin.

worker_sizing.json (G-50) gives the worker counts. The script prints the Database Server
fields and the system variables as JSON. It does not connect to any server.

Usage: python3 -I db_server_settings.py --ram-gib 16 --benches 2
"""

import argparse
import json
import sys
from pathlib import Path

DEV = Path(__file__).resolve().parent
SETTINGS = DEV / "db_server_settings.json"
SIZING = DEV / "worker_sizing.json"

# innodb_buffer_pool_chunk_size default; the server rounds the pool to a multiple of it.
BUFFER_POOL_CHUNK = 128 * 1024**2
BUFFER_POOL_MIN_RATIO = 0.60
BUFFER_POOL_MAX_RATIO = 0.70
# One scheduler process per bench holds a connection as well.
SCHEDULERS_PER_BENCH = 1


def buffer_pool_bytes(ram_bytes, ratio=0.65):
    """Buffer pool size: `ratio` of the RAM, a whole number of chunks, within 60-70 %."""
    if not BUFFER_POOL_MIN_RATIO <= ratio <= BUFFER_POOL_MAX_RATIO:
        raise ValueError("buffer pool ratio must be between 0.60 and 0.70")
    chunks = int(ram_bytes * ratio) // BUFFER_POOL_CHUNK
    for size in (chunks * BUFFER_POOL_CHUNK, (chunks + 1) * BUFFER_POOL_CHUNK):
        if size and BUFFER_POOL_MIN_RATIO * ram_bytes <= size <= BUFFER_POOL_MAX_RATIO * ram_bytes:
            return size
    raise ValueError("RAM is too small for a buffer pool of 60-70 % in 128 MiB chunks")


def max_connections(release_group, benches, margin):
    """Connections of all benches at their largest worker counts, plus `margin`."""
    for count in (benches, margin):
        if not isinstance(count, int) or isinstance(count, bool):
            raise ValueError("benches and margin must be whole numbers")
    if benches < 1 or margin < 0:
        raise ValueError("benches must be at least 1 and margin at least 0")
    per_bench = (
        release_group["max_gunicorn_workers"] * release_group["gunicorn_threads_per_worker"]
        + release_group["max_background_workers"]
        + SCHEDULERS_PER_BENCH
    )
    return benches * per_bench + margin


def render(ram_bytes, benches, settings_path=SETTINGS, sizing_path=SIZING):
    settings = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    sizing = json.loads(Path(sizing_path).read_text(encoding="utf-8"))
    variables = dict(settings["mariadb_system_variables"])
    variables["innodb_buffer_pool_size"] = str(buffer_pool_bytes(ram_bytes, settings["buffer_pool_ratio"]))
    variables["max_connections"] = str(
        max_connections(sizing["release_group"], benches, settings["connection_margin"])
    )
    return {
        "requirement": settings["requirement"],
        "database_server": dict(settings["database_server"]),
        "mariadb_system_variables": variables,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--ram-gib", type=float, required=True, help="server RAM in GiB")
    parser.add_argument("--benches", type=int, default=1, help="benches that use this server")
    args = parser.parse_args(argv)
    try:
        out = render(int(args.ram_gib * 1024**3), args.benches)
    except ValueError as error:
        parser.error(str(error))
    json.dump(out, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
