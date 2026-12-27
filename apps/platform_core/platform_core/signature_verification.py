# SPDX-License-Identifier: MIT
"""CC-P320: provider interface and fake verifier for PAdES, XAdES and CAdES document signatures.

Uploaded files are checked for their real file type on upload (`platform_core.upload_guard`),
while electronic signature verification runs through a site-selected `SignatureVerifier`
provider registered in the `signature_verifiers` hook. Each site chooses its provider in its
own `site_config.json` under `signature_verifier` (for example `"fake"` on a trial site).

- Recognized signature formats: `PAdES`, `XAdES` and `CAdES`.
- Outcomes: `valid`, `invalid` and `unknown`.
- When a verifier cannot reach the trust list, the outcome is `unknown` with
  `trust_chain_status="unavailable"`, never `invalid`.
- Signing and timestamp instants are normalized to UTC.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import frappe

from platform_core.time_values import parse_instant
from platform_core.upload_guard import is_active_markup, is_pdf

TRANSLATION_CONTEXT = "platform_core.signature_verification"
FILE_DOCTYPE = "File"
MAX_FILE_ID_LENGTH = 140

PADES = "PAdES"
XADES = "XAdES"
CADES = "CAdES"
SIGNATURE_FORMATS: tuple[str, ...] = (PADES, XADES, CADES)
_FORMATS_BY_LOWER = {fmt.lower(): fmt for fmt in SIGNATURE_FORMATS}

VALID = "valid"
INVALID = "invalid"
UNKNOWN = "unknown"
VERIFICATION_STATUSES: tuple[str, ...] = (VALID, INVALID, UNKNOWN)

TRUST_CHAIN_TRUSTED = "trusted"
TRUST_CHAIN_UNTRUSTED = "untrusted"
TRUST_CHAIN_UNAVAILABLE = "unavailable"
TRUST_CHAIN_UNKNOWN = "unknown"
TRUST_CHAIN_STATUSES: tuple[str, ...] = (
	TRUST_CHAIN_TRUSTED,
	TRUST_CHAIN_UNTRUSTED,
	TRUST_CHAIN_UNAVAILABLE,
	TRUST_CHAIN_UNKNOWN,
)

VERIFIER_SETTING = "signature_verifier"
VERIFIER_HOOK = "signature_verifiers"
FAKE_PROVIDER = "fake"

# ASN.1 DER object identifier for PKCS#7 / CMS signedData (1.2.840.113549.1.7.2).
_PKCS7_SIGNED_DATA_OID = b"\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x07\x02"
_CADES_EXTENSIONS = frozenset(("p7s", "p7m", "cms", "sig"))
_SYNTHETIC_MARKER = re.compile(r"cc-p320:([a-z_]+)=([^\r\n<>]+?)(?:\s*--(?=>)|$)", re.MULTILINE)
_PDF_SIGNER_NAME = re.compile(r"/Name\s*\(([^()\r\n]{1,200})\)")
_XADES_SIGNING_TIME = re.compile(r"<(?:[A-Za-z0-9_]+:)?SigningTime>\s*([^<\s]+)\s*</")
_DEFAULT_FAKE_SIGNED_AT = datetime(2026, 12, 26, 9, 0, 0, tzinfo=UTC)
_DEFAULT_FAKE_TIMESTAMP_AT = datetime(2026, 12, 26, 9, 0, 5, tzinfo=UTC)


class SignatureVerificationError(ValueError):
	"""Base error raised when signature verification cannot proceed due to input or setup."""


class UnsupportedSignatureFormatError(SignatureVerificationError):
	"""Raised when a signature format outside PAdES, XAdES and CAdES is requested."""


class SignatureVerifierConfigurationError(SignatureVerificationError):
	"""Raised when the active site has no registered or valid `signature_verifier` setting."""


class TrustListUnavailableError(Exception):
	"""Raised by a verifier when the trust list or revocation source cannot be reached."""

	def __init__(
		self,
		reason: str,
		*,
		signature_format: str | None = None,
		signer: str | None = None,
		signed_at: datetime | str | None = None,
		timestamp_at: datetime | str | None = None,
	):
		super().__init__(reason)
		self.reason = reason
		self.signature_format = _normalize_optional_format(signature_format)
		self.signer = _clean_optional_text(signer)
		self.signed_at = _normalize_utc_instant(signed_at)
		self.timestamp_at = _normalize_utc_instant(timestamp_at)


def _clean_optional_text(raw_text: object) -> str | None:
	if raw_text is None:
		return None
	if not isinstance(raw_text, str):
		raise TypeError("Expected text or None.")
	trimmed = raw_text.strip()
	return trimmed or None


def _normalize_optional_format(raw_format: object) -> str | None:
	if raw_format is None:
		return None
	if not isinstance(raw_format, str) or not raw_format.strip():
		raise UnsupportedSignatureFormatError("Signature format must be PAdES, XAdES or CAdES.")
	canonical = _FORMATS_BY_LOWER.get(raw_format.strip().lower())
	if canonical is None:
		raise UnsupportedSignatureFormatError(f"Unsupported signature format: {raw_format!r}")
	return canonical


def _normalize_utc_instant(moment: datetime | str | None) -> datetime | None:
	if moment is None:
		return None
	if isinstance(moment, str):
		return parse_instant(moment.strip())
	if not isinstance(moment, datetime) or moment.utcoffset() is None:
		raise ValueError("Signature instant must be an aware datetime with a time zone offset.")
	return moment.astimezone(UTC)


def _format_utc_instant(moment: datetime | None) -> str | None:
	if moment is None:
		return None
	return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class SignedDocument:
	"""Immutable byte payload and optional format passed to a `SignatureVerifier`."""

	file_name: str
	content: bytes
	signature_format: str | None = None

	def __post_init__(self) -> None:
		if not isinstance(self.file_name, str):
			raise TypeError("file_name must be text.")
		if not isinstance(self.content, (bytes, bytearray, memoryview)):
			raise TypeError("content must be raw bytes.")
		object.__setattr__(self, "content", bytes(self.content))
		object.__setattr__(self, "signature_format", _normalize_optional_format(self.signature_format))


@dataclass(frozen=True, slots=True)
class SignatureVerification:
	"""Canonical electronic signature verification outcome normalized to UTC."""

	status: str
	signature_format: str | None
	signer: str | None
	signed_at: datetime | None
	timestamp_at: datetime | None
	trust_chain_status: str

	def __post_init__(self) -> None:
		if self.status not in VERIFICATION_STATUSES:
			raise ValueError(f"status must be one of {VERIFICATION_STATUSES}: {self.status!r}")
		if self.trust_chain_status not in TRUST_CHAIN_STATUSES:
			raise ValueError(
				f"trust_chain_status must be one of {TRUST_CHAIN_STATUSES}: {self.trust_chain_status!r}"
			)
		normalized_format = _normalize_optional_format(self.signature_format)
		cleaned_signer = _clean_optional_text(self.signer)
		utc_signed = _normalize_utc_instant(self.signed_at)
		utc_timestamp = _normalize_utc_instant(self.timestamp_at)
		if self.trust_chain_status == TRUST_CHAIN_UNAVAILABLE and self.status != UNKNOWN:
			raise ValueError("An unavailable trust chain requires status='unknown', never 'invalid' or 'valid'.")
		if self.status == VALID:
			if normalized_format is None or cleaned_signer is None:
				raise ValueError("A valid signature requires a recognized format and signer.")
			if self.trust_chain_status != TRUST_CHAIN_TRUSTED:
				raise ValueError("A valid signature requires trust_chain_status='trusted'.")
		object.__setattr__(self, "signature_format", normalized_format)
		object.__setattr__(self, "signer", cleaned_signer)
		object.__setattr__(self, "signed_at", utc_signed)
		object.__setattr__(self, "timestamp_at", utc_timestamp)

	def to_dict(self) -> dict[str, object]:
		return {
			"status": self.status,
			"signature_format": self.signature_format,
			"signer": self.signer,
			"signed_at": _format_utc_instant(self.signed_at),
			"timestamp_at": _format_utc_instant(self.timestamp_at),
			"trust_chain_status": self.trust_chain_status,
		}


@dataclass(frozen=True, slots=True)
class VerifiedFileSignature:
	"""Verification report bound to one stored File record."""

	file_id: str
	file_name: str
	verification: SignatureVerification

	def to_dict(self) -> dict[str, object]:
		return {
			"file": self.file_id,
			"file_name": self.file_name,
			**self.verification.to_dict(),
		}


@dataclass(frozen=True, slots=True)
class ReadableStoredFile:
	"""Authorized File metadata and raw stored bytes read on the active site."""

	file_id: str
	file_name: str
	content: bytes


class SignatureFormatDetector:
	"""Detects PAdES, XAdES or CAdES containers from raw file bytes and file name."""

	def detect(self, file_name: str, content: bytes) -> str | None:
		if not content:
			return None
		if is_pdf(content):
			return PADES
		head = content[:4096]
		if b"-----BEGIN CMS-----" in head or b"-----BEGIN PKCS7-----" in head:
			return CADES
		if content[0] == 0x30 and _PKCS7_SIGNED_DATA_OID in head:
			return CADES
		trimmed = head.lstrip()
		if trimmed.startswith(b"\xef\xbb\xbf"):
			trimmed = trimmed[3:].lstrip()
		if not is_active_markup(content) and (
			trimmed.startswith(b"<?xml")
			or (len(trimmed) >= 2 and trimmed[0:1] == b"<" and chr(trimmed[1]).isalpha())
		):
			return XADES
		extension = os.path.splitext(file_name or "")[1].lstrip(".").lower()
		if extension in _CADES_EXTENSIONS and not is_active_markup(content):
			return CADES
		return None


class SignatureVerifier:
	"""Provider contract implemented by real and fake electronic signature verifiers."""

	supported_formats: tuple[str, ...] = SIGNATURE_FORMATS

	def __init__(self, settings: Mapping[str, object] | None = None):
		self.settings: dict[str, object] = dict(settings or {})

	def supports(self, signature_format: str) -> bool:
		canonical = _normalize_optional_format(signature_format)
		return canonical in self.supported_formats

	def verify(self, document: SignedDocument) -> SignatureVerification:
		"""Verify `document` and return `SignatureVerification` or raise `TrustListUnavailableError`."""
		raise NotImplementedError


class FakeSignatureVerifier(SignatureVerifier):
	"""Deterministic offline verifier for trial sites (`cc-p320`) and automated tests."""

	def __init__(
		self,
		settings: Mapping[str, object] | None = None,
		*,
		detector: SignatureFormatDetector | None = None,
		trust_list_available: bool | None = None,
		entries: Mapping[str, SignatureVerification | TrustListUnavailableError] | None = None,
	):
		super().__init__(settings)
		self._detector = detector or SignatureFormatDetector()
		configured_availability = self.settings.get("trust_list_available", True)
		self._trust_list_available = (
			bool(configured_availability) if trust_list_available is None else bool(trust_list_available)
		)
		self._entries: dict[str, SignatureVerification | TrustListUnavailableError] = dict(entries or {})

	def verify(self, document: SignedDocument) -> SignatureVerification:
		preset = self._entries.get(document.file_name)
		if isinstance(preset, TrustListUnavailableError):
			raise preset
		if isinstance(preset, SignatureVerification):
			return preset

		detected_format = document.signature_format or self._detector.detect(
			document.file_name, document.content
		)
		if detected_format is None or not self._carries_signature(detected_format, document.content):
			return SignatureVerification(
				status=INVALID,
				signature_format=detected_format,
				signer=None,
				signed_at=None,
				timestamp_at=None,
				trust_chain_status=TRUST_CHAIN_UNTRUSTED,
			)

		markers = self._extract_markers(document.content)
		signer = markers.get("signer") or self._extract_signer(detected_format, document.content)
		signed_at = self._extract_signed_at(markers, document.content)
		timestamp_at = self._extract_timestamp_at(markers)

		if not self._trust_list_available or markers.get("trust_list") == "unavailable":
			raise TrustListUnavailableError(
				"The trust list could not be reached.",
				signature_format=detected_format,
				signer=signer,
				signed_at=signed_at,
				timestamp_at=timestamp_at,
			)
		if markers.get("status") == INVALID or markers.get("tampered") == "true":
			return SignatureVerification(
				status=INVALID,
				signature_format=detected_format,
				signer=signer,
				signed_at=signed_at,
				timestamp_at=timestamp_at,
				trust_chain_status=TRUST_CHAIN_UNTRUSTED,
			)
		return SignatureVerification(
			status=VALID,
			signature_format=detected_format,
			signer=signer,
			signed_at=signed_at,
			timestamp_at=timestamp_at,
			trust_chain_status=TRUST_CHAIN_TRUSTED,
		)

	@staticmethod
	def _carries_signature(signature_format: str, content: bytes) -> bool:
		if b"cc-p320:" in content:
			return True
		if signature_format == PADES:
			return any(token in content for token in (b"/Type /Sig", b"/ETSI.CAdES", b"/adbe.pkcs7"))
		if signature_format == XADES:
			return any(token in content for token in (b":Signature", b"<Signature", b"QualifyingProperties"))
		if signature_format == CADES:
			return (
				b"-----BEGIN CMS-----" in content
				or b"-----BEGIN PKCS7-----" in content
				or _PKCS7_SIGNED_DATA_OID in content
			)
		return False

	@staticmethod
	def _extract_markers(content: bytes) -> dict[str, str]:
		decoded = content[:16384].decode("utf-8", errors="ignore")
		return {match.group(1): match.group(2).strip() for match in _SYNTHETIC_MARKER.finditer(decoded)}

	@staticmethod
	def _extract_signer(signature_format: str, content: bytes) -> str:
		decoded = content[:16384].decode("utf-8", errors="ignore")
		if signature_format == PADES:
			found = _PDF_SIGNER_NAME.search(decoded)
			if found and found.group(1).strip():
				return found.group(1).strip()
		return "Sample Qualified Signer"

	@staticmethod
	def _extract_signed_at(markers: Mapping[str, str], content: bytes) -> datetime:
		if "signed_at" in markers:
			return _normalize_utc_instant(markers["signed_at"]) or _DEFAULT_FAKE_SIGNED_AT
		decoded = content[:16384].decode("utf-8", errors="ignore")
		found = _XADES_SIGNING_TIME.search(decoded)
		if found:
			return _normalize_utc_instant(found.group(1)) or _DEFAULT_FAKE_SIGNED_AT
		return _DEFAULT_FAKE_SIGNED_AT

	@staticmethod
	def _extract_timestamp_at(markers: Mapping[str, str]) -> datetime | None:
		raw_timestamp = markers.get("timestamp_at")
		if raw_timestamp is None:
			return _DEFAULT_FAKE_TIMESTAMP_AT
		if raw_timestamp.lower() == "none":
			return None
		return _normalize_utc_instant(raw_timestamp)


class VerifierResolver(Protocol):
	"""Port resolving the active site's configured `SignatureVerifier`."""

	def resolve(self) -> SignatureVerifier: ...


class ReadableFileStore(Protocol):
	"""Port loading a stored `File` record after checking caller authorization."""

	def may_read(self, file_id: str, *, user: str) -> bool: ...

	def read_authorized(self, file_id: str, *, user: str) -> ReadableStoredFile: ...


class StaticSignatureVerifierResolver:
	"""Constructor-injected resolver holding one fixed `SignatureVerifier` instance."""

	def __init__(self, verifier: SignatureVerifier):
		if not callable(getattr(verifier, "verify", None)):
			raise TypeError("verifier must provide a verify(document) method.")
		self._verifier = verifier

	def resolve(self) -> SignatureVerifier:
		return self._verifier


class SiteSignatureVerifierResolver:
	"""Resolves the site's `signature_verifier` setting against the `signature_verifiers` hook."""

	def resolve(self) -> SignatureVerifier:
		configured = self._read_site_setting()
		if configured in (None, "", {}):
			raise SignatureVerifierConfigurationError(
				frappe._("The site has no signature verifier.", context=TRANSLATION_CONTEXT)
			)
		provider_key, provider_settings = self._parse_setting(configured)
		registered = self._registered_verifiers()
		dotted_path = registered.get(provider_key)
		if not dotted_path:
			raise SignatureVerifierConfigurationError(
				frappe._(
					"The signature verifier of this site is not set up correctly.",
					context=TRANSLATION_CONTEXT,
				)
			)
		verifier_class = frappe.get_attr(dotted_path)
		if not (isinstance(verifier_class, type) and issubclass(verifier_class, SignatureVerifier)):
			raise SignatureVerifierConfigurationError(
				frappe._(
					"The signature verifier of this site is not set up correctly.",
					context=TRANSLATION_CONTEXT,
				)
			)
		return verifier_class(settings=provider_settings)

	@staticmethod
	def _read_site_setting() -> object:
		local_ctx = getattr(frappe, "local", None)
		site_path = getattr(local_ctx, "site_path", None)
		if isinstance(site_path, str) and site_path:
			site_config_path = os.path.join(site_path, "site_config.json")
			if os.path.isfile(site_config_path):
				site_json = frappe.get_file_json(site_config_path) or {}
				if VERIFIER_SETTING in site_json:
					return site_json.get(VERIFIER_SETTING)
				common_path = os.path.join(os.path.dirname(site_path), "common_site_config.json")
				if os.path.isfile(common_path) and VERIFIER_SETTING in (
					frappe.get_file_json(common_path) or {}
				):
					return None
		conf = getattr(local_ctx, "conf", None) or getattr(frappe, "conf", None) or {}
		return conf.get(VERIFIER_SETTING) if hasattr(conf, "get") else None

	@staticmethod
	def _parse_setting(configured: object) -> tuple[str, dict[str, object]]:
		if isinstance(configured, str) and configured.strip():
			return configured.strip(), {}
		if isinstance(configured, Mapping):
			provider_name = configured.get("provider")
			if isinstance(provider_name, str) and provider_name.strip():
				return provider_name.strip(), dict(configured)
		raise SignatureVerifierConfigurationError(
			frappe._(
				"The signature verifier of this site is not set up correctly.",
				context=TRANSLATION_CONTEXT,
			)
		)

	@staticmethod
	def _registered_verifiers() -> dict[str, str]:
		hooks = frappe.get_hooks(VERIFIER_HOOK) or {}
		registered: dict[str, str] = {}
		if isinstance(hooks, Mapping):
			for key, paths in hooks.items():
				chosen = paths[-1] if isinstance(paths, (list, tuple)) and paths else paths
				if isinstance(key, str) and isinstance(chosen, str) and chosen.strip():
					registered[key] = chosen.strip()
					registered[chosen.strip()] = chosen.strip()
		elif isinstance(hooks, (list, tuple)):
			for entry in hooks:
				if isinstance(entry, str) and entry.strip():
					registered[entry.strip()] = entry.strip()
		return registered


class FrappeReadableFileStore:
	"""Loads a stored File record only when the signed-in caller may read it and its record."""

	def _load_authorized_doc(self, file_id: str, *, user: str):
		if not user or user == "Guest":
			self._deny()
		try:
			file_doc = frappe.get_doc(FILE_DOCTYPE, file_id)
		except frappe.DoesNotExistError:
			clear = getattr(frappe, "clear_last_message", None)
			if callable(clear):
				clear()
			self._deny()
		if bool(getattr(file_doc, "is_folder", 0)):
			self._deny()
		if not frappe.has_permission(FILE_DOCTYPE, "read", doc=file_doc, user=user):
			self._deny()
		download_check = getattr(file_doc, "is_downloadable", None)
		if callable(download_check) and not download_check():
			self._deny()
		if bool(getattr(file_doc, "is_private", 0)) and user != "Administrator":
			attached_doctype = getattr(file_doc, "attached_to_doctype", None)
			attached_name = getattr(file_doc, "attached_to_name", None)
			if attached_doctype and attached_name:
				if not frappe.has_permission(attached_doctype, "read", doc=attached_name, user=user):
					self._deny()
		return file_doc

	def may_read(self, file_id: str, *, user: str) -> bool:
		try:
			self._load_authorized_doc(file_id, user=user)
		except frappe.PermissionError:
			return False
		return True

	def read_authorized(self, file_id: str, *, user: str) -> ReadableStoredFile:
		file_doc = self._load_authorized_doc(file_id, user=user)
		file_url = str(getattr(file_doc, "file_url", "") or "")
		if bool(getattr(file_doc, "is_remote_file", 0)) or file_url.startswith(("http://", "https://")):
			frappe.throw(
				frappe._("Only files stored on this site can be verified.", context=TRANSLATION_CONTEXT),
				frappe.ValidationError,
			)
		raw_bytes = self._read_raw_bytes(file_doc)
		recorded_name = str(getattr(file_doc, "file_name", "") or getattr(file_doc, "name", file_id))
		return ReadableStoredFile(
			file_id=str(getattr(file_doc, "name", file_id)),
			file_name=recorded_name,
			content=raw_bytes,
		)

	@staticmethod
	def _read_raw_bytes(file_doc) -> bytes:
		full_path_getter = getattr(file_doc, "get_full_path", None)
		if callable(full_path_getter):
			full_path = full_path_getter()
			if isinstance(full_path, str) and os.path.isfile(full_path):
				with open(full_path, "rb") as stream:
					return stream.read()
		content_getter = getattr(file_doc, "get_content", None)
		if callable(content_getter):
			try:
				loaded = content_getter(encodings=())
			except TypeError:
				loaded = content_getter()
			except OSError:
				frappe.throw(
					frappe._("The stored file could not be read.", context=TRANSLATION_CONTEXT),
					frappe.ValidationError,
				)
			return loaded.encode("utf-8") if isinstance(loaded, str) else bytes(loaded)
		frappe.throw(
			frappe._("The stored file could not be read.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)

	@staticmethod
	def _deny() -> None:
		frappe.throw(
			frappe._("No permission to verify this file.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)


class SignatureVerificationService:
	"""Coordinates authorization, verifier selection and trust-list fallback via injected ports."""

	def __init__(
		self,
		verifier_resolver: VerifierResolver,
		file_store: ReadableFileStore,
		detector: SignatureFormatDetector | None = None,
	):
		if not callable(getattr(verifier_resolver, "resolve", None)):
			raise TypeError("verifier_resolver must provide a resolve() method.")
		if not callable(getattr(file_store, "read_authorized", None)):
			raise TypeError("file_store must provide a read_authorized(file_id, user=...) method.")
		self._verifier_resolver = verifier_resolver
		self._file_store = file_store
		self._detector = detector or SignatureFormatDetector()

	def verify_document(self, document: SignedDocument) -> SignatureVerification:
		verifier = self._verifier_resolver.resolve()
		detected_format = document.signature_format or self._detector.detect(
			document.file_name, document.content
		)
		prepared = SignedDocument(
			file_name=document.file_name,
			content=document.content,
			signature_format=detected_format,
		)
		if detected_format is not None and not verifier.supports(detected_format):
			raise UnsupportedSignatureFormatError(f"Verifier does not support {detected_format}.")
		try:
			return verifier.verify(prepared)
		except TrustListUnavailableError as unavailable_error:
			return SignatureVerification(
				status=UNKNOWN,
				signature_format=unavailable_error.signature_format or detected_format,
				signer=unavailable_error.signer,
				signed_at=unavailable_error.signed_at,
				timestamp_at=unavailable_error.timestamp_at,
				trust_chain_status=TRUST_CHAIN_UNAVAILABLE,
			)

	def verify_file(self, file_id: str, *, user: str) -> VerifiedFileSignature:
		stored = self._file_store.read_authorized(file_id, user=user)
		verification = self.verify_document(
			SignedDocument(file_name=stored.file_name, content=stored.content)
		)
		if not self._file_store.may_read(stored.file_id, user=user):
			frappe.throw(
				frappe._("No permission to verify this file.", context=TRANSLATION_CONTEXT),
				frappe.PermissionError,
			)
		return VerifiedFileSignature(
			file_id=stored.file_id,
			file_name=stored.file_name,
			verification=verification,
		)


def default_signature_verification_service() -> SignatureVerificationService:
	"""Build the production verification service with its site resolver and Frappe file store."""
	return SignatureVerificationService(
		SiteSignatureVerifierResolver(),
		FrappeReadableFileStore(),
		SignatureFormatDetector(),
	)
