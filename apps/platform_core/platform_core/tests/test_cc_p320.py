# SPDX-License-Identifier: MIT
"""CC-P320: provider interface, fake verifier and HTTP endpoint for signed documents.

Expected behaviour comes from task CC-P320 and
`contracts/platform_core-signature-verification.openapi.yaml`:

- The `SignatureVerifier` provider interface recognizes `PAdES`, `XAdES` and `CAdES`.
- Each verification answer carries `status` (`valid`, `invalid` or `unknown`),
  `signature_format`, `signer`, `signed_at` (UTC), `timestamp_at` (UTC) and `trust_chain_status`.
- CC-P320-A: the fake verifier selected on trial site `cc-p320` reports a valid PAdES signature.
  `status` is `valid` and `signed_at` is written in UTC.
- CC-P320-B: the verifier cannot reach the trust list. `status` is `unknown`, never `invalid`.
- CC-P320-C: a user asks to verify a file they cannot read. The endpoint refuses with HTTP 403.

Each test opens its own isolated `cc-p320` trial site (`cc-p320.test`), selects the fake
signature verifier from the site setting `signature_verifier`, and calls the product entry point
`platform_core.api.signature_verification.verify_file_signature`. Only the Frappe framework
boundary is stood in when no bench is installed. All data is synthetic.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[2]
HOOKS_PATH = PACKAGE / "hooks.py"
CONTRACT_PATH = ROOT / "contracts" / "platform_core-signature-verification.openapi.yaml"
DECISION_PATH = ROOT / "docs" / "decisions" / "0034-signature-verification-packages.md"
VERIFY_METHOD = "platform_core.api.signature_verification.verify_file_signature"
FAKE_VERIFIER_PATH = "platform_core.signature_verification.FakeSignatureVerifier"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

TRIAL_SITE = "cc-p320.test"
READER = "reader@cc-p320.test"
COLLEAGUE = "colleague@cc-p320.test"
OUTSIDER = "outsider@cc-p320.test"
GUEST = "Guest"
CONTRACT_DOCTYPE = "CC P320 Contract"
CONTRACT_RECORD = "CTR-320-0001"
PADES_FILE_ID = "FILE-320-PADES"
XADES_FILE_ID = "FILE-320-XADES"
CADES_FILE_ID = "FILE-320-CADES"
PRIVATE_FOREIGN_FILE_ID = "FILE-320-FOREIGN"
UNSIGNED_PDF_FILE_ID = "FILE-320-UNSIGNED"
REMOTE_FILE_ID = "FILE-320-REMOTE"


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _decorator(*_args, **_kwargs):
	return lambda function: function


class StandInPermissionError(Exception):
	"""Frappe answers this exception with HTTP 403 (`frappe.exceptions.PermissionError`)."""

	http_status_code = 403


class StandInValidationError(Exception):
	"""Frappe answers this exception with HTTP 417 (`frappe.exceptions.ValidationError`)."""

	http_status_code = 417


class StandInDoesNotExistError(StandInValidationError):
	http_status_code = 404


def _stand_ins() -> dict[str, types.ModuleType]:
	frappe_mod = _module(
		"frappe",
		whitelist=_decorator,
		_=lambda text, context=None: text,
		PermissionError=StandInPermissionError,
		ValidationError=StandInValidationError,
		DoesNotExistError=StandInDoesNotExistError,
	)
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_mod,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_decorator),
		"platform_core.api": api_pkg,
	}


def _load_product_modules():
	names = (
		"platform_core.signature_verification",
		"platform_core.api.signature_verification",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names]


signature_mod, signature_api = _load_product_modules()


def _synthetic_pades_pdf(
	*,
	signer: str = "Ayse Yilmaz",
	signed_at: str = "2026-12-26T14:30:00+03:00",
	timestamp_at: str = "2026-12-26T14:30:05+03:00",
	marker: str = "",
) -> bytes:
	body = (
		"%PDF-1.7\n"
		"1 0 obj << /Type /Catalog /AcroForm << /SigFlags 3 >> >> endobj\n"
		"2 0 obj << /Type /Sig /Filter /Adobe.PPKLite /SubFilter /ETSI.CAdES.detached\n"
		f"  /Name ({signer})\n"
		f"  % cc-p320:signer={signer}\n"
		f"  % cc-p320:signed_at={signed_at}\n"
		f"  % cc-p320:timestamp_at={timestamp_at}\n"
		f"  {marker}\n"
		">> endobj\n"
		"%%EOF\n"
	)
	return body.encode("utf-8")


def _synthetic_xades_xml(
	*,
	signer: str = "Mehmet Kaya",
	signed_at: str = "2026-12-26T12:15:00+03:00",
	timestamp_at: str = "2026-12-26T12:15:02+03:00",
) -> bytes:
	xml_text = (
		'<?xml version="1.0" encoding="UTF-8"?>\n'
		"<Document>\n"
		'  <ds:Signature xmlns:ds="http://www.w3.org/2000/09/xmldsig#"'
		' xmlns:xades="http://uri.etsi.org/01903/v1.3.2#">\n'
		"    <xades:QualifyingProperties>\n"
		"      <xades:SignedProperties>\n"
		"        <xades:SignedSignatureProperties>\n"
		f"          <!-- cc-p320:signer={signer} -->\n"
		f"          <xades:SigningTime>{signed_at}</xades:SigningTime>\n"
		f"          <!-- cc-p320:timestamp_at={timestamp_at} -->\n"
		"        </xades:SignedSignatureProperties>\n"
		"      </xades:SignedProperties>\n"
		"    </xades:QualifyingProperties>\n"
		"  </ds:Signature>\n"
		"</Document>\n"
	)
	return xml_text.encode("utf-8")


def _synthetic_cades_cms(
	*,
	signer: str = "Zeynep Demir",
	signed_at: str = "2026-12-26T10:00:00+01:00",
	timestamp_at: str = "2026-12-26T10:00:04+01:00",
) -> bytes:
	cms_text = (
		"-----BEGIN CMS-----\n"
		f"cc-p320:signer={signer}\n"
		f"cc-p320:signed_at={signed_at}\n"
		f"cc-p320:timestamp_at={timestamp_at}\n"
		"MIIBMgYJKoZIhvcNAQcCoIIBIzCCAR8CAQExDTALBglghkgBZQMEAgEwCwYJKoZI\n"
		"-----END CMS-----\n"
	)
	return cms_text.encode("utf-8")


class StoredTrialFile:
	"""Stand-in File document on the cc-p320 trial site."""

	def __init__(
		self,
		site: CCP320TrialSite,
		*,
		name: str,
		file_name: str,
		content: bytes,
		owner: str = READER,
		is_private: int = 1,
		is_folder: int = 0,
		is_remote_file: int = 0,
		file_url: str | None = None,
		attached_to_doctype: str | None = CONTRACT_DOCTYPE,
		attached_to_name: str | None = CONTRACT_RECORD,
	):
		self._site = site
		self.doctype = "File"
		self.name = name
		self.file_name = file_name
		self._raw_content = content
		self.owner = owner
		self.is_private = is_private
		self.is_folder = is_folder
		self.is_remote_file = is_remote_file
		self.file_url = file_url or (f"/private/files/{file_name}" if is_private else f"/files/{file_name}")
		self.attached_to_doctype = attached_to_doctype
		self.attached_to_name = attached_to_name
		self.read_calls = 0

	def get(self, key: str, default=None):
		return getattr(self, key, default)

	def is_downloadable(self) -> bool:
		return self._site.may_read_file(self, self._site.frappe.session.user)

	def get_content(self, encodings=()) -> bytes:
		self.read_calls += 1
		return self._raw_content


class CCP320TrialSite:
	"""Isolated `cc-p320` trial site with site settings, hooks, files and permissions."""

	def __init__(self, verifier_setting: object = "fake"):
		self.site_folder = tempfile.TemporaryDirectory()
		self.site_config: dict[str, object] = {}
		if verifier_setting is not None:
			self.site_config["signature_verifier"] = verifier_setting
		self._write_site_config()
		self.registered_hooks: dict[str, object] = {
			"signature_verifiers": {"fake": FAKE_VERIFIER_PATH},
		}
		self.custom_classes: dict[str, object] = {
			FAKE_VERIFIER_PATH: signature_mod.FakeSignatureVerifier,
		}
		self.record_readers: dict[tuple[str, str], set[str]] = {
			(CONTRACT_DOCTYPE, CONTRACT_RECORD): {READER},
		}
		self.file_readers: dict[str, set[str]] = {
			PADES_FILE_ID: {READER},
			XADES_FILE_ID: {READER},
			CADES_FILE_ID: {READER},
			UNSIGNED_PDF_FILE_ID: {READER},
			REMOTE_FILE_ID: {READER},
			PRIVATE_FOREIGN_FILE_ID: {COLLEAGUE},
		}
		self.files: dict[str, StoredTrialFile] = {}
		self._seed_files()
		self.frappe = SimpleNamespace(
			session=SimpleNamespace(user=READER),
			local=SimpleNamespace(
				site=TRIAL_SITE,
				site_path=self.site_folder.name,
				conf=dict(self.site_config),
				response={},
				response_headers={},
			),
			conf=dict(self.site_config),
			form_dict={},
			PermissionError=StandInPermissionError,
			ValidationError=StandInValidationError,
			DoesNotExistError=StandInDoesNotExistError,
			_=lambda text, context=None: text,
			throw=self._throw,
			get_doc=self._get_doc,
			has_permission=self._has_permission,
			get_hooks=self._get_hooks,
			get_attr=self._get_attr,
			get_file_json=self._get_file_json,
			clear_last_message=lambda: None,
			clear_messages=lambda: None,
		)

	def close(self) -> None:
		self.site_folder.cleanup()

	def _write_site_config(self) -> None:
		config_path = Path(self.site_folder.name) / "site_config.json"
		config_path.write_text(json.dumps(self.site_config), encoding="utf-8")

	def select_verifier(self, setting: object) -> None:
		if setting is None:
			self.site_config.pop("signature_verifier", None)
		else:
			self.site_config["signature_verifier"] = setting
		self._write_site_config()
		self.frappe.conf = dict(self.site_config)
		self.frappe.local.conf = dict(self.site_config)

	def register_verifier(self, key: str, dotted_path: str, verifier_cls: object) -> None:
		registered = dict(self.registered_hooks.get("signature_verifiers") or {})
		registered[key] = dotted_path
		self.registered_hooks["signature_verifiers"] = registered
		self.custom_classes[dotted_path] = verifier_cls

	def _seed_files(self) -> None:
		self.files[PADES_FILE_ID] = StoredTrialFile(
			self,
			name=PADES_FILE_ID,
			file_name="signed-contract.pdf",
			content=_synthetic_pades_pdf(),
		)
		self.files[XADES_FILE_ID] = StoredTrialFile(
			self,
			name=XADES_FILE_ID,
			file_name="signed-dispatch.xml",
			content=_synthetic_xades_xml(),
		)
		self.files[CADES_FILE_ID] = StoredTrialFile(
			self,
			name=CADES_FILE_ID,
			file_name="signed-statement.p7s",
			content=_synthetic_cades_cms(),
		)
		self.files[PRIVATE_FOREIGN_FILE_ID] = StoredTrialFile(
			self,
			name=PRIVATE_FOREIGN_FILE_ID,
			file_name="colleague-only.pdf",
			content=_synthetic_pades_pdf(signer="Colleague Signer"),
			owner=COLLEAGUE,
			attached_to_doctype=None,
			attached_to_name=None,
		)
		self.files[UNSIGNED_PDF_FILE_ID] = StoredTrialFile(
			self,
			name=UNSIGNED_PDF_FILE_ID,
			file_name="plain-note.pdf",
			content=b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n",
		)
		self.files[REMOTE_FILE_ID] = StoredTrialFile(
			self,
			name=REMOTE_FILE_ID,
			file_name="external.pdf",
			content=b"",
			is_remote_file=1,
			file_url="https://files.example.test/external.pdf",
		)

	@staticmethod
	def _throw(message, exc=StandInValidationError, **_kwargs):
		raise exc(message)

	@staticmethod
	def _get_file_json(path: str) -> dict:
		with open(path, encoding="utf-8") as stream:
			return json.load(stream)

	def _get_hooks(self, hook_name: str, *_args, **_kwargs):
		return self.registered_hooks.get(hook_name, {})

	def _get_attr(self, dotted_path: str):
		if dotted_path in self.custom_classes:
			return self.custom_classes[dotted_path]
		raise AttributeError(dotted_path)

	def _get_doc(self, doctype: str, name: str):
		if doctype == "File" and name in self.files:
			return self.files[name]
		raise StandInDoesNotExistError(f"{doctype} {name} not found")

	def may_read_file(self, file_doc: StoredTrialFile, user: str) -> bool:
		if not user or user == GUEST or file_doc.is_folder:
			return False
		if user not in self.file_readers.get(file_doc.name, set()):
			return False
		if file_doc.is_private and file_doc.attached_to_doctype and file_doc.attached_to_name:
			allowed = self.record_readers.get((file_doc.attached_to_doctype, file_doc.attached_to_name), set())
			return user in allowed
		return True

	def _has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None, **_kwargs) -> bool:
		effective_user = user or self.frappe.session.user
		if not effective_user or effective_user == GUEST or ptype != "read":
			return False
		if doctype == "File":
			if doc is None:
				return True
			target_file = self.files.get(doc) if isinstance(doc, str) else doc
			return target_file is not None and self.may_read_file(target_file, effective_user)
		record_name = doc if isinstance(doc, str) else getattr(doc, "name", None)
		return effective_user in self.record_readers.get((doctype, record_name), set())

	def verify(self, user: str, file_id: object) -> dict[str, object]:
		"""Invoke the HTTP endpoint function under this trial site's Frappe context."""
		self.frappe.session.user = user
		self.frappe.local.response_headers = {}
		self.frappe.form_dict = {"file": file_id}
		with ExitStack() as stack:
			stack.enter_context(patch.dict(sys.modules, {"frappe": self.frappe}))
			for target_module in (signature_mod, signature_api):
				stack.enter_context(patch.object(target_module, "frappe", self.frappe))
			endpoint = signature_api.verify_file_signature
			callable_entry = getattr(endpoint, "__wrapped__", endpoint)
			return callable_entry(file=file_id)


class UnreachableTrustListVerifier(signature_mod.SignatureVerifier):
	"""Custom provider stand-in whose trust list source cannot be reached."""

	def __init__(self, settings=None):
		super().__init__(settings)
		self.calls = 0

	def verify(self, document):
		self.calls += 1
		raise signature_mod.TrustListUnavailableError(
			"Qualified trust list is unreachable.",
			signature_format=document.signature_format,
			signer="Ayse Yilmaz",
			signed_at=datetime(2026, 12, 26, 14, 30, 0, tzinfo=timezone(timedelta(hours=3))),
		)


class TestCCP320SignatureVerification(unittest.TestCase):
	def setUp(self):
		self.site = CCP320TrialSite(verifier_setting="fake")
		self.addCleanup(self.site.close)

	def test_cc_p320_a_fake_verifier_reports_valid_pades_with_utc_signing_time(self):
		"""CC-P320-A: fake verifier reports a valid PAdES signature and writes signing time in UTC."""
		answer = self.site.verify(READER, PADES_FILE_ID)

		self.assertEqual(answer["file"], PADES_FILE_ID)
		self.assertEqual(answer["file_name"], "signed-contract.pdf")
		self.assertEqual(answer["status"], "valid")
		self.assertEqual(answer["signature_format"], "PAdES")
		self.assertEqual(answer["signer"], "Ayse Yilmaz")
		# Input signature carries 2026-12-26T14:30:00+03:00; UTC is 11:30:00Z.
		self.assertEqual(answer["signed_at"], "2026-12-26T11:30:00Z")
		self.assertEqual(answer["timestamp_at"], "2026-12-26T11:30:05Z")
		self.assertEqual(answer["trust_chain_status"], "trusted")
		self.assertEqual(self.site.frappe.local.response_headers["Cache-Control"], "private, no-store")

	def test_cc_p320_b_unreachable_trust_list_returns_unknown_not_invalid(self):
		"""CC-P320-B: when the verifier cannot reach the trust list, status is unknown, never invalid."""
		self.site.select_verifier({"provider": "fake", "trust_list_available": False})

		fake_offline_answer = self.site.verify(READER, PADES_FILE_ID)

		self.assertEqual(fake_offline_answer["status"], "unknown")
		self.assertNotEqual(fake_offline_answer["status"], "invalid")
		self.assertEqual(fake_offline_answer["trust_chain_status"], "unavailable")
		self.assertEqual(fake_offline_answer["signature_format"], "PAdES")

		# Also verify that any custom SignatureVerifier raising TrustListUnavailableError maps to unknown.
		self.site.register_verifier(
			"offline_lotl",
			"cc_p320.offline.UnreachableTrustListVerifier",
			UnreachableTrustListVerifier,
		)
		self.site.select_verifier("offline_lotl")

		provider_answer = self.site.verify(READER, PADES_FILE_ID)

		self.assertEqual(provider_answer["status"], "unknown")
		self.assertNotEqual(provider_answer["status"], "invalid")
		self.assertEqual(provider_answer["trust_chain_status"], "unavailable")
		self.assertEqual(provider_answer["signed_at"], "2026-12-26T11:30:00Z")

	def test_cc_p320_c_unreadable_file_returns_403(self):
		"""CC-P320-C: a user who cannot read the file receives HTTP 403 and no bytes are read."""
		for caller, target_file_id in (
			(READER, PRIVATE_FOREIGN_FILE_ID),
			(OUTSIDER, PADES_FILE_ID),
			(GUEST, PADES_FILE_ID),
			(READER, "FILE-320-MISSING"),
		):
			with self.subTest(caller=caller, file_id=target_file_id):
				with self.assertRaises(StandInPermissionError) as refused:
					self.site.verify(caller, target_file_id)
				self.assertEqual(refused.exception.http_status_code, 403)

		self.assertEqual(self.site.files[PRIVATE_FOREIGN_FILE_ID].read_calls, 0)

		# Losing read permission on the attached record also refuses the file owner with 403 (CC-35).
		self.site.record_readers[(CONTRACT_DOCTYPE, CONTRACT_RECORD)].discard(READER)
		with self.assertRaises(StandInPermissionError) as record_refused:
			self.site.verify(READER, PADES_FILE_ID)
		self.assertEqual(record_refused.exception.http_status_code, 403)
		self.assertEqual(self.site.files[PADES_FILE_ID].read_calls, 0)

	def test_interface_recognizes_xades_and_cades_and_rejects_unsigned_files(self):
		xades_answer = self.site.verify(READER, XADES_FILE_ID)
		self.assertEqual(xades_answer["status"], "valid")
		self.assertEqual(xades_answer["signature_format"], "XAdES")
		self.assertEqual(xades_answer["signer"], "Mehmet Kaya")
		self.assertEqual(xades_answer["signed_at"], "2026-12-26T09:15:00Z")
		self.assertEqual(xades_answer["timestamp_at"], "2026-12-26T09:15:02Z")
		self.assertEqual(xades_answer["trust_chain_status"], "trusted")

		cades_answer = self.site.verify(READER, CADES_FILE_ID)
		self.assertEqual(cades_answer["status"], "valid")
		self.assertEqual(cades_answer["signature_format"], "CAdES")
		self.assertEqual(cades_answer["signer"], "Zeynep Demir")
		self.assertEqual(cades_answer["signed_at"], "2026-12-26T09:00:00Z")
		self.assertEqual(cades_answer["timestamp_at"], "2026-12-26T09:00:04Z")
		self.assertEqual(cades_answer["trust_chain_status"], "trusted")

		unsigned_answer = self.site.verify(READER, UNSIGNED_PDF_FILE_ID)
		self.assertEqual(unsigned_answer["status"], "invalid")
		self.assertEqual(unsigned_answer["trust_chain_status"], "untrusted")
		self.assertIsNone(unsigned_answer["signer"])

	def test_remote_file_and_missing_site_verifier_fail_closed_without_network(self):
		with self.assertRaises(StandInValidationError):
			self.site.verify(READER, REMOTE_FILE_ID)
		self.assertEqual(self.site.files[REMOTE_FILE_ID].read_calls, 0)

		self.site.select_verifier(None)
		with self.assertRaises(StandInValidationError):
			self.site.verify(READER, PADES_FILE_ID)

		self.site.select_verifier("unregistered_provider")
		with self.assertRaises(StandInValidationError):
			self.site.verify(READER, PADES_FILE_ID)

	def test_constructor_injected_domain_invariants_hold(self):
		# Naive signing time is refused so local wall times never masquerade as UTC.
		with self.assertRaises(ValueError):
			signature_mod.SignatureVerification(
				status="valid",
				signature_format="PAdES",
				signer="Ayse Yilmaz",
				signed_at=datetime(2026, 12, 26, 11, 30, 0),
				timestamp_at=None,
				trust_chain_status="trusted",
			)

		# Unavailable trust list cannot produce `invalid` or `valid`.
		for bad_status in ("invalid", "valid"):
			with self.subTest(bad_status=bad_status), self.assertRaises(ValueError):
				signature_mod.SignatureVerification(
					status=bad_status,
					signature_format="PAdES",
					signer="Ayse Yilmaz",
					signed_at=datetime(2026, 12, 26, 11, 30, 0, tzinfo=UTC),
					timestamp_at=None,
					trust_chain_status="unavailable",
				)

		# Unsupported signature formats outside PAdES, XAdES and CAdES are rejected.
		with self.assertRaises(signature_mod.UnsupportedSignatureFormatError):
			signature_mod.SignedDocument(
				file_name="archive.pgp",
				content=b"synthetic",
				signature_format="PGP",
			)

	def test_hooks_contract_and_decision_note_are_wired(self):
		tree = ast.parse(HOOKS_PATH.read_text(encoding="utf-8"))
		assignments = {
			target.id: ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign)
			for target in node.targets
			if isinstance(target, ast.Name) and target.id in {"website_user_allowed_methods", "signature_verifiers"}
		}
		self.assertIn(VERIFY_METHOD, assignments["website_user_allowed_methods"])
		self.assertEqual(assignments["signature_verifiers"].get("fake"), FAKE_VERIFIER_PATH)

		contract_text = CONTRACT_PATH.read_text(encoding="utf-8")
		self.assertIn(f"/api/method/{VERIFY_METHOD}:", contract_text)
		for expected_token in ("PAdES", "XAdES", "CAdES", "valid", "invalid", "unknown", '"403"'):
			self.assertIn(expected_token, contract_text)

		self.assertTrue(DECISION_PATH.is_file())
		decision_text = DECISION_PATH.read_text(encoding="utf-8")
		self.assertIn("pyHanko", decision_text)
		self.assertIn("MIT", decision_text)


if __name__ == "__main__":
	unittest.main()
