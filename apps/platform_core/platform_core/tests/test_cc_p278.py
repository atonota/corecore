# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
"""CC-P278: international domain names and e-mail addresses follow IDNA2008.

Expected behaviour comes from task CC-P278:

- CC-P278-A: the Turkish company domain becomes "xn--irket-idb.com.tr".
- CC-P278-B: the German domain with a sharp s becomes "xn--fa-hia.de". IDNA2003 would give "fass.de".
- CC-P278-C: an address at the Turkish company domain is accepted. Its domain is stored in Punycode.

A custom domain is stored in Punycode and shown in Unicode. A local part with a letter outside
ASCII marks the address as needing SMTPUTF8. When the mail server does not offer SMTPUTF8,
sending stops with a clear error.

The tests call the product where it is called:

- the custom domain endpoints of `platform_core.api.domains` (CC-74),
- `provisioning.provision`, the identity-sync entry that stores a user's e-mail,
- `notification_email.FrappeEmailChannel`, the channel that sends a notification e-mail.

The mail server is a small fake SMTP server on 127.0.0.1. The real `smtplib` client talks to it.
One fake server offers SMTPUTF8 and the other one does not. No test reaches the network.
Frappe is stood in, also on a bench, so each test owns its users and cache. The stand-in checks
addresses with the pattern of Frappe 16. All names and addresses are made up.
"""

import importlib
import json
import socketserver
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ADMIN = "cc-p278-admin@example.test"
ISSUER = "https://idpass.example.test/realms/cc-p278"
# The task's domains in Punycode. Addresses are built from them, so the files hold no full address.
COMPANY_ASCII = "xn--irket-idb.com.tr"
SAMPLE_ASCII = "xn--rnek-4qa.com.tr"

# The pattern of frappe.utils.validate_email_address in Frappe 16 (frappe/utils/__init__.py:51).
# It accepts only ASCII letters, so it stands in for the real check without a bench.
FRAPPE_EMAIL_PATTERN = (
	r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*@"
	r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
)


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _package(name: str, folder: Path) -> types.ModuleType:
	module = _module(name)
	module.__path__ = [str(folder)]
	return module


def _frappe_validate_email_address(email_str, throw=False):
	import re

	address = (email_str or "").strip()
	return address if re.fullmatch(FRAPPE_EMAIL_PATTERN, address, re.IGNORECASE) else ""


class FakeCache:
	def __init__(self):
		self.values = {}

	def get_value(self, key):
		return self.values.get(key)

	def set_value(self, key, cached, expires_in_sec=None):
		self.values[key] = cached

	def delete_value(self, key):
		self.values.pop(key, None)


class FakeUser:
	"""The User document that provisioning fills and saves."""

	def __init__(self, site):
		self._site = site
		self.flags = SimpleNamespace()
		self.name = None
		self.email = None
		self.enabled = 0
		self.user_type = None
		self.first_name = None
		self.last_name = None
		# Frappe's Document method: a document without a name is not saved yet.
		self.is_new = lambda: self.name is None

	def update(self, fields):
		for key, field_value in fields.items():
			setattr(self, key, field_value)

	def set(self, key, field_value):
		setattr(self, key, field_value)

	def save(self):
		# Frappe names a new User after its e-mail and checks it with validate_email_address.
		if _frappe_validate_email_address(self.email) != self.email:
			raise _ValidationError(f"{self.email} is not a valid Email Address")
		self.name = self.email
		self._site.users[self.name] = self


class FakeSite:
	"""One company site: its users, identity links, cache and site folder."""

	def __init__(self, sites_path: Path):
		self.users = {}
		self.links = []
		self.sites_path = sites_path


def _frappe_stand_in(site: FakeSite) -> types.ModuleType:
	def throw(message, exception=_ValidationError, title=None):
		raise exception(message)

	frappe = _module(
		"frappe",
		ValidationError=_ValidationError,
		PermissionError=_PermissionError,
		AuthenticationError=type("AuthenticationError", (Exception,), {}),
		DoesNotExistError=type("DoesNotExistError", (_ValidationError,), {}),
		_=lambda text, context=None, lang=None: text,
		throw=throw,
		whitelist=lambda **options: lambda function: function,
		session=SimpleNamespace(user=ADMIN),
		get_roles=lambda user=None: ["Tenant Admin"],
		local=SimpleNamespace(site="cc-p278-site", sites_path=str(site.sites_path)),
		conf={},
		cache=FakeCache(),
		flags=SimpleNamespace(),
		parse_json=json.loads,
		new_doc=lambda doctype: FakeUser(site),
		get_doc=lambda doctype, name: site.users[name],
		db=SimpleNamespace(exists=lambda doctype, filters=None: False),
		get_all=lambda *args, **kwargs: [],
	)
	frappe.utils = _module(
		"frappe.utils",
		validate_email_address=_frappe_validate_email_address,
		escape_html=lambda text: text,
		get_datetime=lambda moment: moment,
		get_system_timezone=lambda: "UTC",
		now_datetime=lambda: None,
	)
	return frappe


def _stand_ins(site: FakeSite) -> dict[str, types.ModuleType]:
	frappe = _frappe_stand_in(site)

	def create_link(issuer, subject, user):
		site.links.append((issuer, subject, user))
		return "link-1"

	werkzeug_exceptions = _module("werkzeug.exceptions", NotFound=type("NotFound", (Exception,), {}))
	return {
		"werkzeug": _module("werkzeug", exceptions=werkzeug_exceptions),
		"werkzeug.exceptions": werkzeug_exceptions,
		"frappe": frappe,
		"frappe.utils": frappe.utils,
		"frappe.rate_limiter": _module(
			"frappe.rate_limiter", rate_limit=lambda **options: lambda function: function
		),
		"frappe.installer": _module("frappe.installer", update_site_config=lambda *args, **kwargs: None),
		"frappe.model": _module("frappe.model"),
		"frappe.model.rename_doc": _module("frappe.model.rename_doc", rename_doc=None),
		"requests": _module("requests", RequestException=type("RequestException", (Exception,), {})),
		"platform_core": _package("platform_core", PACKAGE),
		"platform_core.api": _package("platform_core.api", PACKAGE / "api"),
		"platform_core.net": _package("platform_core.net", PACKAGE / "net"),
		"platform_core.identity": _package("platform_core.identity", PACKAGE / "identity"),
		"platform_core.identity.company_status": _module("platform_core.identity.company_status"),
		"platform_core.identity.site_settings": _module(
			"platform_core.identity.site_settings", issuer=lambda: ISSUER
		),
		"platform_core.identity.sign_in": _module(
			"platform_core.identity.sign_in",
			create_link=create_link,
			SignInRefusedError=type("SignInRefusedError", (Exception,), {}),
		),
		"platform_core.identity.anonymization": _module(
			"platform_core.identity.anonymization",
			_with_retry=lambda step, request: step(request),
			refuse_if_deleted=lambda issuer, subject, candidate_user=None: None,
		),
	}


PRODUCT = (
	"platform_core.sdk.idn",
	"platform_core.net.site_routing",
	"platform_core.net.domain_ownership",
	"platform_core.api.domains",
	"platform_core.identity.exceptions",
	"platform_core.identity.provisioning",
	"platform_core.text_direction",
	"platform_core.notification_email",
)


class ProductCase(unittest.TestCase):
	"""Loads the real product modules over a stood-in Frappe. Each test gets a new site."""

	def setUp(self):
		folder = tempfile.TemporaryDirectory(prefix="cc-p278-")
		self.addCleanup(folder.cleanup)
		sites_path = Path(folder.name)
		(sites_path / "cc-p278-site").mkdir()
		(sites_path / "cc-p278-site" / "site_config.json").write_text("{}", encoding="utf-8")
		self.site = FakeSite(sites_path)
		# The stand-ins stay in place during the test: the product imports some modules at call time.
		stand_ins = patch.dict(sys.modules, _stand_ins(self.site))
		stand_ins.start()
		self.addCleanup(stand_ins.stop)
		for name in PRODUCT:
			sys.modules.pop(name, None)
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		self.modules = {name: importlib.import_module(name) for name in PRODUCT}

	def module(self, name: str):
		return self.modules[f"platform_core.{name}"]


class _FakeSmtpHandler(socketserver.StreamRequestHandler):
	"""Speaks enough ESMTP for smtplib. Lines are bytes, so UTF-8 addresses arrive as sent."""

	def handle(self):
		server = self.server
		self.wfile.write(b"220 cc-p278.example.test ESMTP\r\n")
		reading_data = False
		lines = []
		while True:
			line = self.rfile.readline()
			if not line:
				return
			if reading_data:
				if line == b".\r\n":
					server.messages.append(b"".join(lines))
					reading_data = False
					self.wfile.write(b"250 queued\r\n")
				else:
					lines.append(line)
				continue
			command = line.strip()
			server.commands.append(command)
			verb = command.split(b" ", 1)[0].upper()
			if verb == b"EHLO":
				features = [b"250-cc-p278.example.test", b"250-8BITMIME"]
				if server.smtputf8:
					features.append(b"250-SMTPUTF8")
				features.append(b"250 HELP")
				self.wfile.write(b"\r\n".join(features) + b"\r\n")
			elif verb in (b"MAIL", b"RCPT", b"RSET", b"NOOP"):
				self.wfile.write(b"250 ok\r\n")
			elif verb == b"DATA":
				reading_data = True
				lines = []
				self.wfile.write(b"354 go ahead\r\n")
			elif verb == b"QUIT":
				self.wfile.write(b"221 bye\r\n")
				return
			else:
				self.wfile.write(b"502 not implemented\r\n")


class FakeSmtpServer(socketserver.ThreadingTCPServer):
	daemon_threads = True
	allow_reuse_address = True

	def __init__(self, smtputf8: bool):
		super().__init__(("127.0.0.1", 0), _FakeSmtpHandler)
		self.smtputf8 = smtputf8
		self.commands = []
		self.messages = []

	def __enter__(self):
		threading.Thread(target=self.serve_forever, daemon=True).start()
		return self

	def __exit__(self, *exc):
		self.shutdown()
		self.server_close()


class FrappeSmtpServer:
	"""The `session` of frappe.email.smtp.SMTPServer: an smtplib session after EHLO."""

	def __init__(self, port: int):
		import smtplib

		self.session = smtplib.SMTP("127.0.0.1", port, timeout=5)
		self.session.ehlo()

	def close(self):
		self.session.quit()


class DomainNameTest(ProductCase):
	def test_cc_p278_a_turkish_domain_is_stored_in_punycode_and_shown_in_unicode(self):
		idn = self.module("sdk.idn")
		self.assertEqual(idn.to_ascii_domain("şirket.com.tr"), "xn--irket-idb.com.tr")
		self.assertEqual(idn.to_unicode_domain("xn--irket-idb.com.tr"), "şirket.com.tr")

		# The custom domain endpoint stores the Punycode form and shows the Unicode form.
		challenge = self.module("api.domains").request_domain_verification(domain="Şirket.com.tr")
		self.assertEqual(challenge["domain"], "xn--irket-idb.com.tr")
		self.assertEqual(challenge["display_domain"], "şirket.com.tr")
		self.assertEqual(challenge["record_name"], "_corecore-challenge.xn--irket-idb.com.tr")
		cache = self.module("net.domain_ownership").frappe.cache
		self.assertTrue(cache.get_value("platform_core:domain_challenge:xn--irket-idb.com.tr"))

	def test_cc_p278_b_sharp_s_follows_idna2008_not_idna2003(self):
		idn = self.module("sdk.idn")
		self.assertEqual(idn.to_ascii_domain("faß.de"), "xn--fa-hia.de")
		self.assertEqual(idn.to_unicode_domain("xn--fa-hia.de"), "faß.de")
		# Python's built-in codec still uses IDNA2003. It maps the letter ß to "ss".
		self.assertEqual("faß.de".encode("idna"), b"fass.de")

		challenge = self.module("api.domains").request_domain_verification(domain="faß.de")
		self.assertEqual(challenge["domain"], "xn--fa-hia.de")
		self.assertEqual(challenge["display_domain"], "faß.de")

	def test_names_that_idna2008_refuses_are_refused(self):
		domains = self.module("api.domains")
		ownership = self.module("net.domain_ownership")
		for bad in ("xn--.de", "a..de", "-şirket.com.tr", "şirket", "☃.example.test"):
			with self.subTest(bad=bad), self.assertRaises(ownership.DomainNotAllowed):
				domains.request_domain_verification(domain=bad)


class EmailAddressTest(ProductCase):
	def provision(self, email: str) -> dict:
		return self.module("identity.provisioning").provision(
			{
				"issuer": ISSUER,
				"subject": "cc-p278-subject",
				"email": email,
				"email_verified": True,
				"enabled": True,
			}
		)

	def test_cc_p278_c_address_with_unicode_domain_is_accepted_and_stored_in_punycode(self):
		provisioned = self.provision("ali@şirket.com.tr")

		self.assertEqual(provisioned["user"], f"ali@{COMPANY_ASCII}")
		self.assertEqual(self.site.users[f"ali@{COMPANY_ASCII}"].email, f"ali@{COMPANY_ASCII}")
		self.assertEqual(self.site.links, [(ISSUER, "cc-p278-subject", f"ali@{COMPANY_ASCII}")])

		address = self.module("sdk.idn").parse_email("ali@şirket.com.tr")
		self.assertEqual(address.address, f"ali@{COMPANY_ASCII}")
		self.assertEqual(address.display, "ali@şirket.com.tr")
		self.assertFalse(address.smtputf8)

	def test_unicode_local_part_needs_smtputf8(self):
		address = self.module("sdk.idn").parse_email("çağrı@örnek.com.tr")
		self.assertTrue(address.smtputf8)
		self.assertEqual(address.address, f"çağrı@{SAMPLE_ASCII}")
		# A Frappe user account needs an ASCII local part, so provisioning refuses it clearly.
		exceptions = self.module("identity.exceptions")
		with self.assertRaises(exceptions.InvalidInput) as refused:
			self.provision("çağrı@örnek.com.tr")
		self.assertIn("SMTPUTF8", str(refused.exception))
		self.assertEqual(self.site.users, {})

	def test_invalid_addresses_are_refused(self):
		idn = self.module("sdk.idn")
		for bad in (
			"ali",
			"ali@",
			"@şirket.com.tr",
			"a..b@şirket.com.tr",
			"ali@" + "xn--.de",
			"a b@örnek.tr",
		):
			with self.subTest(bad=bad), self.assertRaises(idn.InvalidEmailError):
				idn.parse_email(bad)


class SmtpUtf8SendingTest(ProductCase):
	def channel(self, server, queued):
		notification_email = self.module("notification_email")
		mailer = notification_email.SmtpUtf8Mailer(
			server=server, sender="bildirim@example.test", sent=FakeCache()
		)
		db = SimpleNamespace(exists=lambda doctype, filters=None: False)
		return notification_email.FrappeEmailChannel(
			db, lambda **kwargs: queued.append(kwargs), utf8_mailer=mailer
		)

	def deliver(self, channel, recipient):
		return channel.deliver(
			recipient=recipient,
			delivery_id="cc-p278-delivery@example.test",
			subject="Yeni görev",
			message="<p>Görev atandı.</p>",
			locale="tr-TR",
		)

	def test_sending_stops_with_a_clear_error_when_the_server_lacks_smtputf8(self):
		queued = []
		with FakeSmtpServer(smtputf8=False) as fake:
			server = FrappeSmtpServer(fake.server_address[1])
			self.addCleanup(server.close)
			channel = self.channel(server, queued)
			notification_email = self.module("notification_email")
			with self.assertRaises(notification_email.SmtpUtf8Unsupported) as stopped:
				self.deliver(channel, "çağrı@örnek.com.tr")
		self.assertIn("SMTPUTF8", str(stopped.exception))
		self.assertEqual(fake.messages, [])
		self.assertFalse(any(command.upper().startswith(b"MAIL") for command in fake.commands))
		self.assertEqual(queued, [])

	def test_server_with_smtputf8_receives_the_unicode_address(self):
		queued = []
		with FakeSmtpServer(smtputf8=True) as fake:
			server = FrappeSmtpServer(fake.server_address[1])
			self.addCleanup(server.close)
			channel = self.channel(server, queued)
			self.assertTrue(self.deliver(channel, "çağrı@örnek.com.tr"))
			# The same delivery is sent once.
			self.assertFalse(self.deliver(channel, "çağrı@örnek.com.tr"))
		mail = [command for command in fake.commands if command.upper().startswith(b"MAIL")]
		rcpt = [command for command in fake.commands if command.upper().startswith(b"RCPT")]
		rcpt = [command[len(b"rcpt to:") :] for command in rcpt]
		self.assertEqual(len(mail), 1)
		self.assertIn(b"SMTPUTF8", mail[0].upper())
		self.assertEqual(rcpt, [f"<çağrı@{SAMPLE_ASCII}>".encode()])
		self.assertEqual(len(fake.messages), 1)
		self.assertIn("Görev atandı.".encode(), fake.messages[0])
		self.assertEqual(queued, [])

	def test_ascii_local_part_still_goes_to_the_email_queue_in_punycode(self):
		queued = []
		with FakeSmtpServer(smtputf8=False) as fake:
			server = FrappeSmtpServer(fake.server_address[1])
			self.addCleanup(server.close)
			self.assertTrue(self.deliver(self.channel(server, queued), "ali@şirket.com.tr"))
		self.assertEqual([entry["recipients"] for entry in queued], [[f"ali@{COMPANY_ASCII}"]])
		self.assertEqual(fake.messages, [])


if __name__ == "__main__":
	unittest.main()
