# SPDX-License-Identifier: MIT
"""CC-26 tenant load isolation trial on the local development stack.

Each company has its own Frappe site. A trial load on the first company must not slow down the
second company. The trial checks this in three steps:

1. It sends the second company's query a number of times while nothing else runs ("before").
2. It starts the trial load on the first company. The load sends requests in parallel threads.
3. While the load runs, it sends the same query of the second company again ("during").

The same query with the same data is measured in both steps. The p95 of each step is compared
with the limit. The limit is 100 milliseconds unless --limit-ms names another value. The trial
never changes the limit. If a p95 is above the limit, the trial fails and the exit code is 1.

A "during" sample counts only if the load was running for the whole request. If too few
samples overlap the load, the trial fails: it did not measure under load.

The trial reaches only local http addresses: localhost, 127.0.0.1, ::1 and *.localhost.
It never sends load to a customer system. A trial on a live server is a DevOps task with its
own approval. The default load only reads. Use --load-type upload on disposable sites: it
creates private 5 MiB files (at most 32). For --load-type long run the script from the local
bench sites directory with ../env/bin/python. It uses the two sites' configured queues and
compares the short job's actual start delay with --limit-ms.

A signed-in request needs an Authorization header, for example "token <key>:<secret>".
--first-auth-env and --second-auth-env name environment variables that hold the header. The
header value never appears in the arguments or in the report.

Usage: python3 deploy/tenant_load_isolation.py --base-url http://127.0.0.1:8001 \
           --first-site test-a.localhost --second-site test-b.localhost --result result.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
from collections.abc import Callable
from http.client import HTTPConnection, HTTPException
from math import ceil
from pathlib import Path
from time import monotonic, perf_counter, sleep
from urllib.parse import urlsplit

DEFAULT_LIMIT_MS = 100.0
DEFAULT_QUERY = "/api/method/frappe.client.get_count?doctype=ToDo"
DEFAULT_LOAD_PATH = "/api/method/frappe.client.get_list?doctype=ToDo&limit_page_length=500"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
MAX_SAMPLES = 1_000
MAX_LOAD_REQUESTS = 10_000
MAX_CONCURRENCY = 32
# At least this share of the "during" samples must overlap the load.
MIN_OVERLAP_SHARE = 0.8
REPORT_FORMAT = 1

# request(site, path, headers) -> (HTTP status or None, duration in milliseconds)
Request = Callable[[str, str, dict], tuple]


def percentile(values: list[float], rank: float) -> float | None:
    """Nearest-rank percentile. Returns None for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(ceil(rank / 100 * len(ordered)), 1) - 1]


def local_target(base_url: str) -> tuple[str, int] | None:
    parts = urlsplit(base_url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "http" or not (host in LOCAL_HOSTS or host.endswith(".localhost")):
        return None
    return host, parts.port or 80


def local_site(site: str) -> bool:
    return bool(re.fullmatch(r"(?:[a-z0-9_-]+\.)+localhost", site.lower()))


def http_request(host: str, port: int) -> Callable:
    """Send a read or a file upload to the local stack. The site is chosen with the X-Frappe-Site-Name header."""

    def send(site: str, path: str, headers: dict, body: bytes | None = None) -> tuple:
        connection = HTTPConnection(host, port, timeout=30)
        started = perf_counter()
        try:
            connection.request("POST" if body else "GET", path, body=body, headers={"X-Frappe-Site-Name": site, **headers})
            response = connection.getresponse()
            response.read()
            status = response.status
        except (OSError, HTTPException):
            status = None
        finally:
            connection.close()
        return status, (perf_counter() - started) * 1000

    return send


def upload_request(send: Callable) -> Request:
    boundary = os.urandom(16).hex()
    prefix = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="is_private"\r\n\r\n1\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="trial-{{name}}.bin"\r\n'
        'Content-Type: application/octet-stream\r\n\r\n'
    ).encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}

    payload = os.urandom(5 * 1024 * 1024 - 16)

    def upload(site, path, auth):
        nonce = os.urandom(16)
        body = prefix.replace(b"{name}", nonce.hex().encode()) + payload + nonce + f"\r\n--{boundary}--\r\n".encode()
        status, duration = send(site, path, {**auth, **headers}, body)
        return (status if status and 200 <= status < 300 else None), duration

    return upload


def enqueue_probe(site: str, queue: str):
    import frappe

    frappe.init(site=site)
    try:
        frappe.connect()
        if queue == "long":
            return frappe.enqueue("frappe.utils.background_jobs.test_job", queue="long", s=3)
        return frappe.enqueue("frappe.ping", queue="short")
    finally:
        frappe.destroy()


def wait_for(job, field: str) -> None:
    deadline = monotonic() + 30
    while monotonic() < deadline:
        job.refresh()
        if job.is_failed:
            raise RuntimeError("Queue probe failed")
        if getattr(job, field):
            return
        sleep(0.01)
    raise TimeoutError("Queue probe timed out")


def queue_trial(first: str, second: str, limit_ms: float) -> dict:
    reasons = []
    wait_ms = None
    try:
        long = enqueue_probe(first, "long")
        wait_for(long, "started_at")
        short = enqueue_probe(second, "short")
        wait_for(short, "ended_at")
        wait_for(long, "ended_at")
        wait_ms = (short.started_at - short.enqueued_at).total_seconds() * 1000
        if not long.started_at <= short.enqueued_at < long.ended_at:
            reasons.append("Short job was not queued during the long job")
        if not 0 <= wait_ms <= limit_ms:
            reasons.append("Short job start delay outside the limit")
    except Exception as error:
        reasons.append(f"Local bench queue probe failed: {type(error).__name__}")
    return {"format": REPORT_FORMAT, "first_site": first, "second_site": second,
            "load_type": "long", "limit_ms": limit_ms, "wait_ms": wait_ms,
            "status": "fail" if reasons else "pass", "reasons": reasons}


def ok(status) -> bool:
    return status is not None and 200 <= status < 400


def summary(durations: list[float], errors: int) -> dict:
    return {
        "samples": len(durations),
        "errors": errors,
        "p50_ms": round(percentile(durations, 50), 1) if durations else None,
        "p95_ms": round(percentile(durations, 95), 1) if durations else None,
        "max_ms": round(max(durations), 1) if durations else None,
    }


class TrialLoad:
    """The trial load on the first company. It runs until stop() or until max_requests."""

    def __init__(self, request: Request, site: str, path: str, headers: dict,
                 concurrency: int, max_requests: int):
        self._request = request
        self._site = site
        self._path = path
        self._headers = headers
        self._concurrency = concurrency
        self._max_requests = max_requests
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._started = threading.Event()
        self._threads: list[threading.Thread] = []
        self._sent = 0
        self._in_flight = 0
        self.completed = 0
        self.errors = 0

    def _worker(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                if self._sent >= self._max_requests:
                    return
                self._sent += 1
                self._in_flight += 1
            self._started.set()
            try:
                status, _duration = self._request(self._site, self._path, self._headers)
            except Exception:  # noqa: BLE001 - a broken load request counts as one error.
                status = None
            with self._lock:
                self._in_flight -= 1
                self.completed += 1
                if not ok(status):
                    self.errors += 1

    def start(self) -> None:
        for _index in range(self._concurrency):
            thread = threading.Thread(target=self._worker, daemon=True)
            thread.start()
            self._threads.append(thread)
        # Wait until the first load request is on its way, or every worker has ended.
        while not self._started.wait(0.01):
            if not any(thread.is_alive() for thread in self._threads):
                break

    def active(self) -> bool:
        """The load is running while it was not stopped and has a request in flight."""
        with self._lock:
            return not self._stop.is_set() and self._in_flight > 0

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join()


def measure(request: Request, site: str, path: str, headers: dict, samples: int,
            load: TrialLoad | None = None) -> tuple[list[float], int, int]:
    """Send the query one by one. Returns durations, errors and samples outside the load."""
    durations: list[float] = []
    errors = 0
    outside = 0
    for _index in range(samples):
        before = load is None or load.active()
        status, duration = request(site, path, headers)
        if load is not None and not (before and load.active()):
            outside += 1
            continue
        if ok(status):
            durations.append(duration)
        else:
            errors += 1
    return durations, errors, outside


def run_trial(request: Request, first_site: str, second_site: str, *, load_type="read",
              query: str = DEFAULT_QUERY,
              load_path: str = DEFAULT_LOAD_PATH, limit_ms: float = DEFAULT_LIMIT_MS,
              samples: int = 30, concurrency: int = 4, max_load_requests: int = 2_000,
              first_headers: dict | None = None, second_headers: dict | None = None) -> dict:
    second_headers = second_headers or {}
    before_durations, before_errors, before_outside = measure(request, second_site, query, second_headers, samples)

    load_request = request
    if load_type == "upload":
        load_path = "/api/method/upload_file"
        load_request = upload_request(request)
        max_load_requests = min(32, max_load_requests)
    load = TrialLoad(load_request, first_site, load_path, first_headers or {}, concurrency,
                     max_load_requests)
    load.start()
    try:
        during_durations, during_errors, outside = measure(
            request, second_site, query, second_headers, samples, load)
    finally:
        load.stop()

    before = summary(before_durations, before_errors)
    during = summary(during_durations, during_errors)
    during["outside_load"] = outside
    reasons = []
    for step, step_summary in (("before", before), ("during", during)):
        if step_summary["errors"]:
            reasons.append(f"{step}: {step_summary['errors']} second company requests failed")
        p95_ms = step_summary["p95_ms"]
        if p95_ms is not None and p95_ms > limit_ms:
            reasons.append(f"{step}: p95 {p95_ms} ms is above the limit of {limit_ms} ms")
    if load_type == "upload" and load.errors:
        reasons.append(f"{load.errors} first company requests failed")
    if load.completed == 0:
        reasons.append("the trial load sent no request to the first company")
    if len(during_durations) + during_errors < ceil(samples * MIN_OVERLAP_SHARE):
        reasons.append(f"only {len(during_durations) + during_errors} of {samples} samples ran under load")
    if not before_durations or not during_durations:
        reasons.append("a step has no successful sample")
    return {
        "format": REPORT_FORMAT,
        "first_site": first_site,
        "second_site": second_site,
        "query": query,
        "load_type": load_type,
        "load_path": load_path,
        "limit_ms": limit_ms,
        "metric": "p95 of the second company's response time, measured by the client",
        "before": before,
        "during": during,
        "load": {"concurrency": concurrency, "requests": load.completed, "errors": load.errors},
        "status": "fail" if reasons else "pass",
        "reasons": reasons,
    }


def auth_headers(variable: str | None) -> dict:
    if not variable:
        return {}
    header = os.environ.get(variable, "")
    if not header:
        raise ValueError(f"environment variable {variable} is empty")
    return {"Authorization": header}


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:8001")
    parser.add_argument("--first-site", required=True, help="The company that gets the trial load.")
    parser.add_argument("--second-site", required=True, help="The company whose response is measured.")
    parser.add_argument("--load-type", choices=("read", "upload", "long"), default="read")
    parser.add_argument("--query", default=DEFAULT_QUERY, help="The second company's query.")
    parser.add_argument("--load-path", default=DEFAULT_LOAD_PATH, help="The trial load request.")
    parser.add_argument("--limit-ms", type=float, default=DEFAULT_LIMIT_MS)
    parser.add_argument("--samples", type=int, default=30, help="Samples before and during the load.")
    parser.add_argument("--concurrency", type=int, default=4, help="Parallel load requests.")
    parser.add_argument("--max-load-requests", type=int, default=2_000)
    parser.add_argument("--first-auth-env",
                        help="Variable that holds the first company's Authorization header.")
    parser.add_argument("--second-auth-env",
                        help="Variable that holds the second company's Authorization header.")
    parser.add_argument("--result", required=True, help="Where the JSON report is written.")
    return parser.parse_args(argv)


def main(argv=None, request_factory: Callable[[str, int], Request] = http_request) -> int:
    args = parse_args(argv)
    target = local_target(args.base_url)
    problems = []
    if target is None:
        problems.append("Only local http targets are allowed: localhost, 127.0.0.1, ::1 or *.localhost.")
    if not (local_site(args.first_site) and local_site(args.second_site)):
        problems.append("Both sites must be local *.localhost sites.")
    if args.first_site.lower() == args.second_site.lower():
        problems.append("The two companies must be different sites.")
    if not args.limit_ms > 0:
        problems.append("The limit must be above 0 milliseconds.")
    if not 1 <= args.samples <= MAX_SAMPLES:
        problems.append(f"Use 1-{MAX_SAMPLES} samples.")
    if not 1 <= args.concurrency <= MAX_CONCURRENCY:
        problems.append(f"Use 1-{MAX_CONCURRENCY} parallel load requests.")
    if not 1 <= args.max_load_requests <= MAX_LOAD_REQUESTS:
        problems.append(f"Use 1-{MAX_LOAD_REQUESTS} load requests.")
    try:
        first_headers = auth_headers(args.first_auth_env)
        second_headers = auth_headers(args.second_auth_env)
    except ValueError as error:
        problems.append(str(error))
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        return 2
    if args.load_type == "long":
        report = queue_trial(args.first_site, args.second_site, args.limit_ms)
    else:
        report = run_trial(
            request_factory(*target), args.first_site, args.second_site, query=args.query,
            load_type=args.load_type, load_path=args.load_path, limit_ms=args.limit_ms, samples=args.samples,
            concurrency=args.concurrency, max_load_requests=args.max_load_requests,
            first_headers=first_headers, second_headers=second_headers,
        )
    Path(args.result).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "reasons": report["reasons"]}))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
