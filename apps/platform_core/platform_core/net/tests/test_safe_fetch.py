"""G-146 acceptance cases. No request leaves the test process."""

import os
import socket
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

from platform_core.net import safe_fetch


def resolution(address, port=443):
	family = socket.AF_INET6 if ":" in address else socket.AF_INET
	sockaddr = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
	return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]


def response(status=200, *, location=None, chunks=(b"fixture", b"")):
	reply = MagicMock()
	reply.status_code = status
	reply.headers = {"Location": location} if location else {}
	reply.raw.read1.side_effect = chunks
	reply.raw._fp = None
	return reply


class SafeFetchTests(unittest.TestCase):
	def test_private_special_and_metadata_addresses_never_open_a_socket(self):
		for address in (
			"127.0.0.1",
			"10.1.2.3",
			"172.16.0.1",
			"192.168.1.1",
			"169.254.169.254",
			"0.0.0.0",
			"100.64.0.1",
			"224.0.0.1",
			"::1",
			"fe80::1",
			"fc00::1",
			"::ffff:127.0.0.1",
			"64:ff9b::a00:1",
			"2002:7f00:1::",
			"fec0::1",
		):
			with (
				self.subTest(address=address),
				patch("socket.getaddrinfo", return_value=resolution(address)),
				patch("socket.socket") as create,
				self.assertRaises(safe_fetch.FetchError),
			):
				safe_fetch.SafeHTTPSConnection("fixture.test", timeout=1)._new_conn()
			create.assert_not_called()

	def test_mixed_public_and_private_dns_answers_are_rejected(self):
		with (
			patch("socket.getaddrinfo", return_value=resolution("1.1.1.1") + resolution("::1")),
			patch("socket.socket") as create,
			self.assertRaises(safe_fetch.FetchError),
		):
			safe_fetch.SafeHTTPSConnection("fixture.test", timeout=1)._new_conn()
		create.assert_not_called()

	def test_dns_is_pinned_then_a_rebound_connection_is_rejected(self):
		with (
			patch("socket.getaddrinfo", side_effect=[resolution("1.1.1.1"), resolution("127.0.0.1")]) as dns,
			patch("socket.socket") as create,
		):
			connection = safe_fetch.SafeHTTPSConnection("fixture.test", timeout=1)
			connection._new_conn()
			self.assertEqual(dns.call_count, 1)
			create.return_value.connect.assert_called_once_with(("1.1.1.1", 443))
			self.assertEqual(connection.host, "fixture.test")
			with self.assertRaises(safe_fetch.FetchError):
				safe_fetch.SafeHTTPSConnection("fixture.test", timeout=1)._new_conn()
			self.assertEqual(create.call_count, 1)

	def test_default_redirect_policy_rejects_without_reading_body(self):
		reply = response(302, location="https://127.0.0.1/secret")
		with patch.object(safe_fetch.SafeSession, "request", return_value=reply) as get:
			with self.assertRaises(safe_fetch.FetchError):
				safe_fetch.fetch("https://fixture.test")
		self.assertEqual(get.call_count, 1)
		reply.raw.read1.assert_not_called()
		reply.close.assert_called_once()

	def test_redirect_chain_to_private_address_is_rejected(self):
		replies = [response(302, location="/next"), response(307, location="https://169.254.169.254/latest")]
		with patch.object(safe_fetch.SafeSession, "request", side_effect=replies) as get:
			with self.assertRaises(safe_fetch.FetchError):
				safe_fetch.fetch("https://fixture.test/start", max_redirects=3)
		self.assertEqual(get.call_count, 2)
		for reply in replies:
			reply.close.assert_called_once()

	def test_redirect_limit_closes_every_response(self):
		replies = [response(302, location="/loop") for attempt in range(4)]
		with patch.object(safe_fetch.SafeSession, "request", side_effect=replies) as get:
			with self.assertRaises(safe_fetch.FetchError):
				safe_fetch.fetch("https://fixture.test/start", max_redirects=3)
		self.assertEqual(get.call_count, 4)
		for reply in replies:
			reply.close.assert_called_once()

	def test_caller_headers_do_not_follow_a_redirect_to_another_server(self):
		for location in ("https://other.test/next", "https://fixture.test:8443/next", "//other.test/next"):
			replies = [response(302, location=location), response()]
			with (
				self.subTest(location=location),
				patch.object(safe_fetch.SafeSession, "request", side_effect=replies) as get,
			):
				safe_fetch.fetch(
					"https://fixture.test/start", max_redirects=1, headers={"Authorization": "Bearer fixture"}
				)
				self.assertEqual(get.call_args_list[0].kwargs["headers"], {"Authorization": "Bearer fixture"})
				self.assertNotIn("Authorization", get.call_args_list[1].kwargs["headers"] or {})

	def test_caller_headers_stay_on_a_redirect_to_the_same_server(self):
		replies = [response(302, location="/next"), response()]
		with patch.object(safe_fetch.SafeSession, "request", side_effect=replies) as get:
			safe_fetch.fetch("https://Fixture.test/start", max_redirects=1, headers={"X-Fixture": "1"})
		self.assertEqual(get.call_args_list[1].kwargs["headers"], {"X-Fixture": "1"})

	def test_unsafe_urls_are_rejected_before_the_transport(self):
		for url in (
			"http://example.test",
			"file:///etc/passwd",
			"gopher://example.test",
			"https://user:pass@example.test",
			"https://example.test/#fragment",
			"https://[::1]/",
			"https://example.test\\@127.0.0.1/",
			" https://example.test",
		):
			with self.subTest(url=url), patch.object(safe_fetch.SafeSession, "request") as get:
				with self.assertRaises(safe_fetch.FetchError):
					safe_fetch.fetch(url)
				get.assert_not_called()

	def test_body_budget_and_compression_are_enforced(self):
		for reply in (response(chunks=(b"12345", b"")), response()):
			with patch.object(safe_fetch.SafeSession, "request", return_value=reply):
				with self.assertRaises(safe_fetch.FetchError):
					safe_fetch.fetch("https://fixture.test", max_bytes=4)
			reply.close.assert_called_once()
		reply = response()
		reply.headers = {"Content-Encoding": "gzip"}
		with patch.object(safe_fetch.SafeSession, "request", return_value=reply):
			with self.assertRaises(safe_fetch.FetchError):
				safe_fetch.fetch("https://fixture.test")
		reply.raw.read1.assert_not_called()

	def test_public_success_returns_bytes_and_preserves_request_bounds(self):
		reply = response()
		with patch.object(safe_fetch.SafeSession, "request", return_value=reply) as get:
			self.assertEqual(safe_fetch.fetch("https://fixture.test/path?key=fixture"), b"fixture")
		self.assertFalse(get.call_args.kwargs["allow_redirects"])
		self.assertTrue(get.call_args.kwargs["stream"])
		self.assertGreater(get.call_args.kwargs["timeout"], 0)
		reply.close.assert_called_once()

	def test_safe_session_does_not_inherit_proxy_or_netrc_credentials(self):
		with safe_fetch.SafeSession() as session:
			self.assertFalse(session.trust_env)
			self.assertIsNone(session.get_redirect_target(response(302, location="https://example.test")))

	def test_invalid_resource_budgets_fail_before_request(self):
		for kwargs in ({"timeout": 0}, {"timeout": float("nan")}, {"max_bytes": 0}, {"max_redirects": 4}):
			with self.subTest(kwargs=kwargs), patch.object(safe_fetch.SafeSession, "request") as get:
				with self.assertRaises(ValueError):
					safe_fetch.fetch("https://fixture.test", **kwargs)
				get.assert_not_called()


class SafeRequestTests(unittest.TestCase):
	"""safe_fetch.request serves callers that need a response object, such as webhooks."""

	def test_request_returns_a_response_with_a_bounded_body(self):
		reply = response(201, chunks=(b"created", b""))
		with patch.object(safe_fetch.SafeSession, "request", return_value=reply) as send:
			answer = safe_fetch.request("POST", "https://fixture.test/hook", body=b"{}", headers={"X-A": "1"})
		self.assertIs(answer, reply)
		self.assertEqual(answer._content, b"created")
		self.assertEqual(send.call_args.args[:2], ("POST", "https://fixture.test/hook"))
		self.assertFalse(send.call_args.kwargs["allow_redirects"])
		self.assertTrue(send.call_args.kwargs["stream"])
		self.assertEqual(send.call_args.kwargs["data"], b"{}")
		reply.close.assert_called_once()

	def test_request_refuses_a_redirect_by_default(self):
		reply = response(302, location="https://fixture.test/next")
		with patch.object(safe_fetch.SafeSession, "request", return_value=reply) as send:
			with self.assertRaises(safe_fetch.FetchError):
				safe_fetch.request("POST", "https://fixture.test/hook")
		self.assertEqual(send.call_count, 1)
		reply.raw.read1.assert_not_called()

	def test_request_checks_every_redirect_hop_again(self):
		replies = [response(307, location="/next"), response(302, location="https://[fd00::1]/meta")]
		with patch.object(safe_fetch.SafeSession, "request", side_effect=replies) as send:
			with self.assertRaises(safe_fetch.FetchError):
				safe_fetch.request("POST", "https://fixture.test/hook", body=b"x", max_redirects=3)
		self.assertEqual(send.call_count, 2)
		self.assertEqual(send.call_args_list[1].args, ("POST", "https://fixture.test/next"))
		self.assertEqual(send.call_args_list[1].kwargs["data"], b"x")

	def test_request_turns_a_see_other_redirect_into_get_without_body(self):
		replies = [response(303, location="/done"), response()]
		with patch.object(safe_fetch.SafeSession, "request", side_effect=replies) as send:
			safe_fetch.request("POST", "https://fixture.test/hook", body=b"x", max_redirects=1)
		self.assertEqual(send.call_args_list[1].args, ("GET", "https://fixture.test/done"))
		self.assertIsNone(send.call_args_list[1].kwargs["data"])

	def test_request_refuses_unknown_methods_and_unsafe_urls(self):
		for method, url in (
			("CONNECT", "https://fixture.test"),
			("POST", "http://fixture.test"),
			("POST", "https://10.0.0.1/"),
		):
			with (
				self.subTest(method=method, url=url),
				patch.object(safe_fetch.SafeSession, "request") as send,
			):
				with self.assertRaises(safe_fetch.FetchError):
					safe_fetch.request(method, url)
				send.assert_not_called()

	def test_rebound_dns_is_refused_on_the_real_transport(self):
		"""The DNS answer changes from public to private between two requests."""
		with (
			patch("socket.getaddrinfo", side_effect=[resolution("1.1.1.1"), resolution("169.254.169.254")]),
			patch("socket.socket") as create,
		):
			create.return_value.connect.side_effect = OSError("fixture network is closed")
			with self.assertRaises(safe_fetch.FetchError):
				safe_fetch.request("POST", "https://rebind.fixture.test/a")
			self.assertEqual(create.call_count, 1)
			create.return_value.connect.assert_called_once_with(("1.1.1.1", 443))
			with self.assertRaises(safe_fetch.FetchError):
				safe_fetch.request("POST", "https://rebind.fixture.test/b")
			self.assertEqual(create.call_count, 1)

	def test_request_follows_the_requests_method_rules_on_a_found_redirect(self):
		replies = [response(302, location="/done"), response()]
		with patch.object(safe_fetch.SafeSession, "request", side_effect=replies) as send:
			safe_fetch.request(
				"PUT",
				"https://fixture.test/hook",
				body=b"x",
				headers={"Content-Type": "application/json", "X-Fixture": "1"},
				max_redirects=1,
			)
		second = send.call_args_list[1]
		self.assertEqual(second.args, ("GET", "https://fixture.test/done"))
		self.assertIsNone(second.kwargs["data"])
		self.assertEqual(second.kwargs["headers"], {"X-Fixture": "1"})


class ProxyStub:
	"""A local egress proxy. It records each request head and gives one fixed answer."""

	def __init__(self, answer, *, delay=0, drip=0, hold=False):
		self.answer = answer
		self.delay = delay
		self.drip = drip
		self.hold = hold
		self.heads = []
		self.tunnelled = []
		self.server = socket.create_server(("127.0.0.1", 0))
		self.port = self.server.getsockname()[1]
		threading.Thread(target=self._serve, daemon=True).start()

	def _serve(self):
		while True:
			try:
				client, _address = self.server.accept()
			except OSError:
				return
			with client:
				client.settimeout(5)
				head = b""
				while b"\r\n\r\n" not in head and (chunk := client.recv(4096)):
					head += chunk
				self.heads.append(head)
				time.sleep(self.delay)
				try:
					if self.drip:
						for index in range(len(self.answer)):
							client.sendall(self.answer[index : index + 1])
							time.sleep(self.drip)
					client.sendall(b"" if self.drip else self.answer)
					if self.hold:
						client.recv(1)
					elif self.answer == TUNNEL_OPEN:
						self.tunnelled.append(client.recv(4096))
						client.sendall(b"echo:" + self.tunnelled[-1])
				except OSError:
					continue

	def close(self):
		self.server.close()


TUNNEL_OPEN = b"HTTP/1.1 200 Connection Established\r\n\r\n"


class EgressProxyTests(unittest.TestCase):
	"""CC-P351: with TENANT_EGRESS_PROXY set, the connection leaves through the egress proxy."""

	def use_proxy(self, answer=TUNNEL_OPEN, **behaviour):
		stub = ProxyStub(answer, **behaviour)
		self.addCleanup(stub.close)
		environment = patch.dict(os.environ, {"TENANT_EGRESS_PROXY": f"localhost:{stub.port}"})
		environment.start()
		self.addCleanup(environment.stop)
		# Record every connection and keep it on this machine, even when a test fails.
		self.connected = []
		self.proxy_refuses = False
		connect = socket.socket.connect

		def local_only(sock, address):
			self.connected.append(address[0])
			if address[0] not in ("127.0.0.1", "::1"):
				raise OSError("fixture network is closed")
			if self.proxy_refuses:
				raise ConnectionRefusedError("fixture proxy is down")
			return connect(sock, address)

		network = patch("socket.socket.connect", local_only)
		network.start()
		self.addCleanup(network.stop)
		return stub

	def resolve_target(self, address):
		"""Only the target name gets a test answer. The proxy name resolves for real."""
		lookup = socket.getaddrinfo

		def answer(host, *args, **kwargs):
			return resolution(address) if host != "localhost" else lookup(host, *args, **kwargs)

		return patch("socket.getaddrinfo", side_effect=answer)

	def test_the_connection_goes_through_the_proxy_by_name(self):
		stub = self.use_proxy()
		with self.resolve_target("1.1.1.1"):
			connection = safe_fetch.SafeHTTPSConnection("hooks.fixture.test", port=8443, timeout=5)
			with connection._new_conn() as tunnel:
				tunnel.sendall(b"ping")
				self.assertEqual(tunnel.recv(64), b"echo:ping")
		self.assertEqual(connection.host, "hooks.fixture.test")
		self.assertEqual(stub.heads[0].split(b"\r\n")[0], b"CONNECT hooks.fixture.test:8443 HTTP/1.1")

	def test_a_private_target_is_refused_before_the_proxy_is_asked(self):
		stub = self.use_proxy()
		for address in ("10.0.0.5", "169.254.169.254", "fd00:ec2::254"):
			with self.subTest(address=address), self.resolve_target(address):
				with self.assertRaises(safe_fetch.FetchError):
					safe_fetch.SafeHTTPSConnection("hooks.fixture.test", timeout=5)._new_conn()
		self.assertEqual(stub.heads, [])

	def test_a_refusal_or_a_broken_answer_fails_the_request(self):
		for answer in (
			b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n",
			b"HTTP/1.1 2000 Odd\r\n\r\n",
			b"nonsense\r\n\r\n",
			b"HTTP/1.1 200 OK\r\n",
			b"HTTP/1.1 200 OK\r\n\r\nearly bytes",
		):
			with self.subTest(answer=answer[:40]):
				stub = self.use_proxy(answer)
				with self.resolve_target("1.1.1.1"):
					with self.assertRaisesRegex(NewConnectionError, "refused"):
						safe_fetch.SafeHTTPSConnection("hooks.fixture.test", timeout=5)._new_conn()
					with self.assertRaises(safe_fetch.FetchError):
						safe_fetch.request("POST", "https://hooks.fixture.test/in", body=b"{}", timeout=5)
				self.assertEqual(len(stub.heads), 2)
				self.assertNotIn("1.1.1.1", self.connected)

	def test_an_endless_answer_is_cut_off(self):
		self.use_proxy(b"HTTP/1.1 200 OK\r\nX: " + b"a" * 100000, hold=True)
		with self.resolve_target("1.1.1.1"), self.assertRaisesRegex(NewConnectionError, "refused"):
			safe_fetch.SafeHTTPSConnection("hooks.fixture.test", timeout=3)._new_conn()

	def test_tls_greets_the_target_name_and_not_the_proxy(self):
		"""The name in the greeting is the name that the certificate is checked against."""
		stub = self.use_proxy()
		with self.resolve_target("1.1.1.1"), self.assertRaises(safe_fetch.FetchError):
			safe_fetch.request("POST", "https://hooks.fixture.test/in", body=b"{}", timeout=5)
		self.assertIn(b"hooks.fixture.test", stub.tunnelled[0])
		self.assertNotIn(b"localhost", stub.tunnelled[0])

	def test_a_silent_proxy_cannot_outlast_the_time_limit(self):
		self.use_proxy(delay=3)
		started = time.monotonic()
		with self.resolve_target("1.1.1.1"), self.assertRaises(safe_fetch.FetchError):
			safe_fetch.request("GET", "https://hooks.fixture.test/", timeout=0.3)
		self.assertLess(time.monotonic() - started, 2)

	def test_a_proxy_that_answers_byte_by_byte_cannot_outlast_the_time_limit(self):
		self.use_proxy(drip=0.1)
		started = time.monotonic()
		with self.resolve_target("1.1.1.1"), self.assertRaises(ConnectTimeoutError):
			safe_fetch.SafeHTTPSConnection("hooks.fixture.test", timeout=0.5)._new_conn()
		self.assertLess(time.monotonic() - started, 2)

	def test_a_proxy_that_stops_halfway_gets_only_the_time_that_is_left(self):
		self.use_proxy(b"HTTP/1.1", delay=1, hold=True)
		started = time.monotonic()
		with self.resolve_target("1.1.1.1"), self.assertRaises(ConnectTimeoutError):
			safe_fetch.SafeHTTPSConnection("hooks.fixture.test", timeout=1.5)._new_conn()
		self.assertLess(time.monotonic() - started, 2.2)

	def test_the_tls_step_gets_only_the_time_that_is_left(self):
		self.use_proxy(delay=0.5)
		with self.resolve_target("1.1.1.1"):
			with safe_fetch.SafeHTTPSConnection("hooks.fixture.test", timeout=5)._new_conn() as tunnel:
				self.assertLess(tunnel.gettimeout(), 4.6)

	def test_an_unreachable_proxy_never_falls_back_to_a_direct_connection(self):
		stub = self.use_proxy()
		# Refuse in the test itself: a closed port answers differently on macOS and Linux.
		self.proxy_refuses = True
		with self.resolve_target("1.1.1.1"), self.assertRaises(safe_fetch.FetchError):
			safe_fetch.request("GET", "https://hooks.fixture.test/", timeout=5)
		self.assertEqual(stub.heads, [])
		self.assertTrue(self.connected)
		self.assertNotIn("1.1.1.1", self.connected)

	def test_an_invalid_proxy_setting_refuses_the_request(self):
		for setting in ("no-port", "host:0", "host:65536", "http://host:3128", "host:x", ":3128"):
			with (
				self.subTest(setting=setting),
				patch.dict(os.environ, {"TENANT_EGRESS_PROXY": setting}),
				self.resolve_target("1.1.1.1"),
				patch("socket.socket") as create,
				self.assertRaises(safe_fetch.FetchError),
			):
				safe_fetch.request("GET", "https://hooks.fixture.test/", timeout=5)
			create.assert_not_called()

	def test_general_proxy_variables_are_still_ignored(self):
		general = {"HTTPS_PROXY": "http://localhost:9", "https_proxy": "http://localhost:9"}
		with patch.dict(os.environ, general), self.resolve_target("1.1.1.1"):
			os.environ.pop("TENANT_EGRESS_PROXY", None)
			with patch("socket.socket") as create:
				create.return_value.connect.side_effect = OSError("fixture network is closed")
				with self.assertRaises(safe_fetch.FetchError):
					safe_fetch.request("GET", "https://hooks.fixture.test/", timeout=5)
			create.return_value.connect.assert_called_once_with(("1.1.1.1", 443))
