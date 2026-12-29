# SPDX-License-Identifier: MIT
"""CC-P191: a slow request must not hold up the others.

The server runs every request in its own thread. Reads run side by side. Writes share one lock
and run one after another. A cap limits the threads that run at once; extra requests wait.

The store is a real SQLite file, so each thread opens its own connection. Keycloak is a fake.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable
from unittest import mock

from identity_sync import server
from identity_sync.server import make_server

from .fakes import ORG_ID, SUBJECT, Stack, keycloak_user
from .test_server import SESSION_TOKEN, ServerCase

SID = "55555555-5555-4555-8555-555555555555"
SECOND_SID = "77777777-7777-4777-8777-777777777777"
EVENT = {"kind": "user", "type": "VERIFY_EMAIL", "realm": "platform", "time": 1, "user_id": SUBJECT}


class InFlight:
    """Counts the fake Keycloak calls that run at the same time. Several routes may share one count."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._now = 0
        self.most = 0
        self.started = threading.Event()

    def slow(self, route: Callable, pause: float) -> Callable:
        def wrapped(request):
            with self._lock:
                self._now += 1
                self.most = max(self.most, self._now)
            self.started.set()
            try:
                time.sleep(pause)
                return route(request)
            finally:
                with self._lock:
                    self._now -= 1

        return wrapped


class ConcurrentServerCase(ServerCase):
    """A server on a SQLite file. `max_threads` None keeps the server's own cap."""

    max_threads: int | None = None

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = os.path.join(folder.name, "identity-sync.sqlite3")
        # Every catalog read reaches Keycloak, so the fake sees each request.
        patcher = mock.patch.object(server, "LOGIN_PROVIDER_CACHE_SECONDS", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stack = Stack(self.db_path)
        self.addCleanup(self.stack.close)
        self.now = 1_795_000_000.0
        self._next_timestamp = 1_795_000_000 - 100
        self.start_server(None)
        organization = self.stack.keycloak.add_organization(ORG_ID, "tenant1")
        self.stack.keycloak.add_user(keycloak_user(), [organization])

    def start_server(self, _verifier) -> None:
        from .test_server import fake_verifier

        extra = {} if self.max_threads is None else {"max_threads": self.max_threads}
        self.httpd = make_server(
            self.stack.app, fake_verifier, host="127.0.0.1", port=0, clock=lambda: self.now, **extra
        )
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def slow_keycloak(self, method: str, path: str, pause: float, count: InFlight) -> None:
        keycloak = self.stack.keycloak
        key = (method, keycloak.admin + path)
        keycloak.routes[key] = count.slow(keycloak.routes[key], pause)

    def in_thread(self, call: Callable[[], object]) -> tuple[threading.Thread, list]:
        replies: list = []
        thread = threading.Thread(target=lambda: replies.append(call()), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 15)
        return thread, replies

    def revoke(self, sid: str = SID) -> tuple[int, object]:
        return self.post_json("/v1/sessions/revoke", {"sid": sid, "subject": SUBJECT}, SESSION_TOKEN)

    def providers(self) -> tuple[int, object]:
        return self.call("GET", "/v1/login-providers", None, {"Authorization": f"Bearer {SESSION_TOKEN}"})


class SlowWriteDoesNotHoldReadsTest(ConcurrentServerCase):
    def test_cc_p191_a_read_returns_within_500_ms_while_a_write_waits_3_seconds(self) -> None:
        self.stack.keycloak.add_session(SUBJECT, SID)
        write = InFlight()
        self.slow_keycloak("DELETE", f"/sessions/{SID}", 3.0, write)
        writer, written = self.in_thread(self.revoke)
        self.assertTrue(write.started.wait(5), "the write never reached Keycloak")

        started = time.monotonic()
        status, body = self.providers()
        elapsed = time.monotonic() - started

        self.assertEqual((status, body), (200, {"providers": []}))
        self.assertLess(elapsed, 0.5, f"the read waited {elapsed:.2f} s for the slow write")
        writer.join(10)
        self.assertEqual(written, [(200, {"sid": SID, "revoked": True})])


class WritesRunOneAfterAnotherTest(ConcurrentServerCase):
    def test_cc_p191_b_two_writes_at_once_run_in_turn_and_keep_the_data_whole(self) -> None:
        keycloak = self.stack.keycloak
        keycloak.add_session(SUBJECT, SID)
        keycloak.add_session(SUBJECT, SECOND_SID)
        deletes = InFlight()
        self.slow_keycloak("DELETE", f"/sessions/{SID}", 0.5, deletes)
        self.slow_keycloak("DELETE", f"/sessions/{SECOND_SID}", 0.5, deletes)

        calls = [self.in_thread(lambda sid=sid: self.revoke(sid)) for sid in (SID, SECOND_SID)]
        # Two signed events at the same time as well. Both must be recorded.
        calls += [
            self.in_thread(lambda event_id=event_id: self.post_event({**EVENT, "id": event_id}))
            for event_id in ("e-p191-1", "e-p191-2")
        ]
        for thread, _ in calls:
            thread.join(15)
        results = [replies for _, replies in calls]

        self.assertEqual(results[0], [(200, {"sid": SID, "revoked": True})])
        self.assertEqual(results[1], [(200, {"sid": SECOND_SID, "revoked": True})])
        self.assertEqual([replies[0][0] for replies in results[2:]], [202, 202])
        self.assertEqual(deletes.most, 1, "two writes reached Keycloak at the same time")
        self.assertEqual(keycloak.sessions[SUBJECT], [])
        self.assertTrue(self.stack.app.store.is_processed("e-p191-1"))
        self.assertTrue(self.stack.app.store.is_processed("e-p191-2"))
        with sqlite3.connect(self.db_path) as check:
            self.assertEqual(check.execute("PRAGMA integrity_check").fetchone(), ("ok",))


class ExtraRequestsWaitTest(ConcurrentServerCase):
    max_threads = 2

    def test_cc_p191_c_more_requests_than_the_cap_wait_and_the_service_keeps_running(self) -> None:
        reads = InFlight()
        self.slow_keycloak("GET", "/identity-provider/instances", 0.3, reads)

        started = time.monotonic()
        calls = [self.in_thread(self.providers) for _ in range(6)]
        for thread, _ in calls:
            thread.join(15)
        elapsed = time.monotonic() - started

        self.assertEqual([replies for _, replies in calls], [[(200, {"providers": []})]] * 6)
        self.assertEqual(reads.most, 2, "the reads did not run side by side up to the cap")
        # Six reads, two at a time, 0.3 s each: the extra reads waited for a free thread.
        self.assertGreaterEqual(elapsed, 0.85)
        self.assertEqual(self.call("GET", "/healthz"), (200, {"status": "ok"}))


class WaitingWritesLeaveThreadsForReadsTest(ConcurrentServerCase):
    max_threads = 2

    def test_writes_waiting_for_the_lock_do_not_use_up_the_threads(self) -> None:
        keycloak = self.stack.keycloak
        keycloak.add_session(SUBJECT, SID)
        keycloak.add_session(SUBJECT, SECOND_SID)
        deletes = InFlight()
        self.slow_keycloak("DELETE", f"/sessions/{SID}", 1.5, deletes)
        self.slow_keycloak("DELETE", f"/sessions/{SECOND_SID}", 1.5, deletes)
        self.in_thread(lambda: self.revoke(SID))
        self.assertTrue(deletes.started.wait(5))
        # More writes than the cap wait for the lock behind the slow write.
        for _ in range(3):
            self.in_thread(lambda: self.revoke(SECOND_SID))
        time.sleep(0.2)

        started = time.monotonic()
        read = self.providers()
        health = self.call("GET", "/healthz")
        elapsed = time.monotonic() - started

        self.assertEqual(read, (200, {"providers": []}))
        self.assertEqual(health, (200, {"status": "ok"}))
        self.assertLess(elapsed, 0.5, f"the read waited {elapsed:.2f} s behind the waiting writes")


class ThreadConnectionsAreClosedTest(ConcurrentServerCase):
    def test_each_request_thread_closes_its_own_connection(self) -> None:
        store = self.stack.app.store
        for _ in range(5):
            self.assertEqual(self.call("GET", "/v1/operations", None, self.bearer())[0], 200)

        # The server thread closes its connection after it sends the reply.
        for _ in range(100):
            if len(store._connections) == 1:
                break
            time.sleep(0.01)
        self.assertEqual(len(store._connections), 1, "a request thread left its connection open")
