# SPDX-License-Identifier: MIT
"""Browser web push subscriptions and provider-backed push delivery (CC-P362).

Web push is disabled by default for every member. When a signed-in member turns web push on,
`WebPushService.subscribe` validates and stores the browser's W3C Push API subscription in
`PLT Web Push Subscription`. When the member turns web push off, `WebPushService.unsubscribe`
removes the stored subscription so no push notification is sent.

Outbound push delivery runs exclusively through the `WebPushProvider` protocol. Tests use
`FakeWebPushProvider` (`web_push_provider = "fake"` or constructor injection) without making any
external network call.

CC-P432: `web_push_provider = "standard"` selects `StandardWebPushProvider`. It encrypts every
message with aes128gcm (RFC 8291) and signs the request with VAPID (RFC 8292). The signing key is
`web_push_vapid_private_key` (base64url P-256 private scalar) and the contact is
`web_push_vapid_subject` (`mailto:` or `https:`) in the site config. Without both, push stays off.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import html
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from ipaddress import IPv6Address, ip_address, ip_network
from typing import Protocol
from urllib.parse import urlsplit

import frappe

DOCTYPE = "PLT Web Push Subscription"
MEMBERSHIP_DOCTYPE = "PLT Organization Membership"
TRANSLATION_CONTEXT = "platform_core.notification"
MAX_SUBSCRIPTIONS_PER_USER = 10
MAX_ENDPOINT_LENGTH = 2000
P256DH_PATTERN = re.compile(r"^[A-Za-z0-9+/=_-]{16,255}\Z")
AUTH_PATTERN = re.compile(r"^[A-Za-z0-9+/=_-]{12,128}\Z")
UNSAFE_URL_CHARACTERS = re.compile(r"[\x00-\x20\x7f\\]")
GLOBAL_IPV6_NETWORK = ip_network("2000::/3")
FORBIDDEN_HOST_SUFFIXES = (".localhost", ".local", ".internal")
STANDARD_PROVIDER = "standard"
PUSH_TTL_SECONDS = 86400
PUSH_TIMEOUT_SECONDS = 10
VAPID_LIFETIME_SECONDS = 12 * 3600
RECORD_SIZE = 4096
MAX_PAYLOAD_BYTES = 3993

SIGN_IN_REQUIRED = "Sign in to manage push notifications."
OWN_PUSH_ONLY = "You can manage only your own push notifications."
MEMBERSHIP_REQUIRED = "You have no active membership on this site."
INVALID_ENDPOINT = "The push endpoint must be a public HTTPS address."
INVALID_KEYS = "The push subscription keys are invalid."
INVALID_EXPIRATION = "The push expiration time must be a whole number."
UNKNOWN_FIELD = "Unknown push subscription field: {0}."
SUBSCRIPTION_LIMIT_REACHED = "You have reached the maximum number of push subscriptions."

SUBSCRIPTION_FIELDS = (
	"name",
	"user",
	"endpoint",
	"p256dh_key",
	"auth_key",
	"expiration_time",
	"enabled",
	"last_delivery_id",
	"creation",
)


class InvalidPushSubscriptionError(frappe.ValidationError):
	"""Invalid or disallowed browser push subscription payload (HTTP 400)."""

	http_status_code = 400


@dataclass(frozen=True, slots=True)
class StoredPushSubscription:
	"""One stored browser push subscription belonging to a site member."""

	name: str
	user: str
	endpoint: str
	p256dh: str
	auth: str
	expiration_time: int | None = None
	enabled: bool = True
	last_delivery_id: str | None = None
	creation: str | None = None


@dataclass(frozen=True, slots=True)
class PushMessage:
	"""Localized notification payload prepared for one recipient."""

	delivery_id: str
	recipient: str
	title: str
	body: str
	locale: str
	tag: str | None = None
	record_type: str | None = None
	record_name: str | None = None


@dataclass(frozen=True, slots=True)
class PushSendResult:
	"""Outcome returned by a `WebPushProvider` for one subscription delivery."""

	delivered: bool
	status_code: int = 201
	expired: bool = False


class WebPushProvider(Protocol):
	"""Boundary behind which browser push notifications are transmitted."""

	def send(self, subscription: StoredPushSubscription, message: PushMessage) -> PushSendResult:
		"""Deliver `message` to `subscription` and return the transport outcome."""
		...


class DisabledWebPushProvider:
	"""Default provider when `web_push_provider` is not configured on the site."""

	def send(self, subscription: StoredPushSubscription, message: PushMessage) -> PushSendResult:
		return PushSendResult(delivered=False, status_code=0, expired=False)


class FakeWebPushProvider:
	"""In-memory web push provider for tests and isolated trial sites."""

	def __init__(self) -> None:
		self.deliveries: list[tuple[StoredPushSubscription, PushMessage]] = []
		self._expired_endpoints: set[str] = set()

	def mark_expired(self, endpoint: str) -> None:
		"""Configure `endpoint` to answer 410 Gone on the next delivery attempt."""
		self._expired_endpoints.add(endpoint)

	def clear(self) -> None:
		"""Clear recorded deliveries and simulated expired endpoints."""
		self.deliveries.clear()
		self._expired_endpoints.clear()

	def send(self, subscription: StoredPushSubscription, message: PushMessage) -> PushSendResult:
		if subscription.endpoint in self._expired_endpoints:
			return PushSendResult(delivered=False, status_code=410, expired=True)
		self.deliveries.append((subscription, message))
		return PushSendResult(delivered=True, status_code=201, expired=False)


def _b64url(raw: bytes) -> str:
	return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _safe_push_post(url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> int:
	"""POST one encrypted message through the guarded egress client and return the HTTP status."""
	from platform_core.net import safe_fetch

	try:
		response = safe_fetch.request(
			"POST", url, timeout=timeout, max_bytes=65536, headers=dict(headers), body=body
		)
	except safe_fetch.FetchError:
		return 0
	return int(response.status_code)


# Transport used by `StandardWebPushProvider`; tests point it at a local fake push server.
PUSH_HTTP_POST: Callable[[str, Mapping[str, str], bytes, float], int] = _safe_push_post


def read_vapid_private_key(raw_key: object) -> bytes | None:
	"""Return the 32-byte VAPID private scalar from site config, or None when it is unusable."""
	if not isinstance(raw_key, str) or not raw_key.strip():
		return None
	decoded = _decode_base64_token(raw_key.strip())
	return decoded if len(decoded) == 32 else None


def vapid_public_key_for(private_scalar: bytes) -> str:
	"""Return the base64url uncompressed P-256 public key of a VAPID private scalar."""
	from cryptography.hazmat.primitives import serialization
	from cryptography.hazmat.primitives.asymmetric import ec

	key = ec.derive_private_key(int.from_bytes(private_scalar, "big"), ec.SECP256R1())
	return _b64url(
		key.public_key().public_bytes(
			serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
		)
	)


def push_payload(message: PushMessage) -> bytes:
	"""Serialize `message` as the JSON payload the service worker shows, within the size limit."""
	body_text = message.body
	while True:
		encoded = json.dumps(
			{
				"title": message.title,
				"body": body_text,
				"tag": message.tag,
				"lang": message.locale,
				"data": {
					"delivery_id": message.delivery_id,
					"record_type": message.record_type,
					"record_name": message.record_name,
				},
			},
			ensure_ascii=False,
			separators=(",", ":"),
		).encode("utf-8")
		if len(encoded) <= MAX_PAYLOAD_BYTES or not body_text:
			return encoded
		body_text = body_text[: max(0, len(body_text) - (len(encoded) - MAX_PAYLOAD_BYTES) - 1)]


class StandardWebPushProvider:
	"""Sign messages with VAPID, encrypt them with aes128gcm and send them to the push service (CC-P432)."""

	def __init__(self, private_scalar: bytes, subject: str, transport=None) -> None:
		self._private_scalar = private_scalar
		self._subject = subject
		self._transport = transport

	def _vapid_header(self, endpoint: str) -> str:
		from cryptography.hazmat.primitives import hashes
		from cryptography.hazmat.primitives.asymmetric import ec
		from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

		key = ec.derive_private_key(int.from_bytes(self._private_scalar, "big"), ec.SECP256R1())
		parts = urlsplit(endpoint)
		claims = {
			"aud": f"{parts.scheme}://{parts.netloc}",
			"exp": int(time.time()) + VAPID_LIFETIME_SECONDS,
			"sub": self._subject,
		}
		signing_input = ".".join(
			_b64url(json.dumps(part, separators=(",", ":")).encode("utf-8"))
			for part in ({"typ": "JWT", "alg": "ES256"}, claims)
		)
		r_value, s_value = decode_dss_signature(
			key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
		)
		token = f"{signing_input}.{_b64url(r_value.to_bytes(32, 'big') + s_value.to_bytes(32, 'big'))}"
		return f"vapid t={token}, k={vapid_public_key_for(self._private_scalar)}"

	@staticmethod
	def encrypt(subscription: StoredPushSubscription, payload: bytes) -> bytes:
		"""Encrypt `payload` for `subscription` as one aes128gcm record (RFC 8188 and RFC 8291)."""
		from cryptography.hazmat.primitives import hashes, serialization
		from cryptography.hazmat.primitives.asymmetric import ec
		from cryptography.hazmat.primitives.ciphers.aead import AESGCM
		from cryptography.hazmat.primitives.kdf.hkdf import HKDF

		ua_public = _decode_base64_token(subscription.p256dh)
		auth_secret = _decode_base64_token(subscription.auth)
		ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
		sender_key = ec.generate_private_key(ec.SECP256R1())
		sender_public = sender_key.public_key().public_bytes(
			serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
		)
		shared = sender_key.exchange(ec.ECDH(), ua_key)
		key_info = b"WebPush: info\x00" + ua_public + sender_public
		ikm = HKDF(hashes.SHA256(), 32, auth_secret, key_info).derive(shared)
		salt = os.urandom(16)
		cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
		nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
		ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
		header = salt + RECORD_SIZE.to_bytes(4, "big") + bytes([len(sender_public)]) + sender_public
		return header + ciphertext

	def send(self, subscription: StoredPushSubscription, message: PushMessage) -> PushSendResult:
		try:
			body = self.encrypt(subscription, push_payload(message))
		except ValueError:
			# A browser key that is not a P-256 point cannot receive an encrypted message.
			return PushSendResult(delivered=False, status_code=0, expired=False)
		headers = {
			"Authorization": self._vapid_header(subscription.endpoint),
			"Content-Encoding": "aes128gcm",
			"Content-Type": "application/octet-stream",
			"TTL": str(PUSH_TTL_SECONDS),
			"Urgency": "normal",
		}
		transport = self._transport or PUSH_HTTP_POST
		status_code = transport(subscription.endpoint, headers, body, PUSH_TIMEOUT_SECONDS)
		return PushSendResult(
			delivered=200 <= status_code < 300,
			status_code=status_code,
			expired=status_code in (404, 410),
		)


def standard_provider_from_conf(conf: Mapping[str, object]) -> WebPushProvider:
	"""Build `StandardWebPushProvider` from site config, or keep push off without a signing key."""
	private_scalar = read_vapid_private_key(conf.get("web_push_vapid_private_key"))
	raw_subject = conf.get("web_push_vapid_subject")
	subject = raw_subject.strip() if isinstance(raw_subject, str) else ""
	if private_scalar is None or not subject.startswith(("mailto:", "https://")):
		return DisabledWebPushProvider()
	return StandardWebPushProvider(private_scalar, subject)


_FAKE_PROVIDERS_BY_SITE: dict[str, FakeWebPushProvider] = {}


def _current_site_name() -> str:
	local_ctx = getattr(frappe, "local", None)
	return str(getattr(local_ctx, "site", "") or "default")


def fake_provider(site_name: str | None = None) -> FakeWebPushProvider:
	"""Return the in-memory `FakeWebPushProvider` of `site_name` (or the active site)."""
	target_site = site_name or _current_site_name()
	existing = _FAKE_PROVIDERS_BY_SITE.get(target_site)
	if existing is None:
		existing = FakeWebPushProvider()
		_FAKE_PROVIDERS_BY_SITE[target_site] = existing
	return existing


def reset_fake_provider(site_name: str | None = None) -> None:
	"""Reset the `FakeWebPushProvider` state of `site_name` (or the active site)."""
	target_site = site_name or _current_site_name()
	provider_instance = _FAKE_PROVIDERS_BY_SITE.get(target_site)
	if provider_instance is not None:
		provider_instance.clear()


def resolve_web_push_provider(
	conf_reader: Callable[[], Mapping[str, object]] | None = None,
	site_reader: Callable[[], str] | None = None,
) -> WebPushProvider:
	"""Resolve the site's configured `WebPushProvider` without making network calls."""
	conf = (conf_reader() if conf_reader is not None else getattr(frappe, "conf", None)) or {}
	raw_setting = conf.get("web_push_provider")
	if not isinstance(raw_setting, str) or not raw_setting.strip():
		return DisabledWebPushProvider()
	provider_path = raw_setting.strip()
	if provider_path == STANDARD_PROVIDER:
		return standard_provider_from_conf(conf)
	if provider_path == "fake":
		chosen_site = site_reader() if site_reader is not None else _current_site_name()
		return fake_provider(chosen_site)
	factory = frappe.get_attr(provider_path)
	return factory()


def _is_public_ip_literal(address_text: str) -> bool:
	try:
		parsed_ip = ip_address(address_text)
	except ValueError:
		return False
	if isinstance(parsed_ip, IPv6Address) and (
		parsed_ip not in GLOBAL_IPV6_NETWORK
		or parsed_ip.scope_id
		or parsed_ip.sixtofour is not None
		or parsed_ip.teredo is not None
	):
		return False
	return parsed_ip.is_global and not (
		parsed_ip.is_multicast or parsed_ip.is_link_local or parsed_ip.is_unspecified
	)


def check_push_endpoint(raw_endpoint: object) -> str:
	"""Validate that `raw_endpoint` is a public HTTPS URL suitable for Web Push."""
	if not isinstance(raw_endpoint, str):
		frappe.throw(
			frappe._(INVALID_ENDPOINT, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	trimmed = raw_endpoint.strip()
	if not trimmed or len(trimmed) > MAX_ENDPOINT_LENGTH or UNSAFE_URL_CHARACTERS.search(trimmed):
		frappe.throw(
			frappe._(INVALID_ENDPOINT, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	try:
		parsed = urlsplit(trimmed)
		raw_hostname = parsed.hostname
		_port = parsed.port
	except ValueError:
		frappe.throw(
			frappe._(INVALID_ENDPOINT, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	if (
		parsed.scheme != "https"
		or not raw_hostname
		or parsed.username is not None
		or parsed.password is not None
		or "@" in parsed.netloc
		or parsed.fragment
		or trimmed.endswith("#")
		or _port == 0
	):
		frappe.throw(
			frappe._(INVALID_ENDPOINT, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	hostname = raw_hostname.lower().rstrip(".")
	try:
		ip_address(hostname)
	except ValueError:
		is_ip_literal = False
	else:
		is_ip_literal = True
	if is_ip_literal:
		if not _is_public_ip_literal(hostname):
			frappe.throw(
				frappe._(INVALID_ENDPOINT, context=TRANSLATION_CONTEXT),
				InvalidPushSubscriptionError,
			)
		return trimmed
	if (
		not hostname
		or hostname == "localhost"
		or hostname.endswith(FORBIDDEN_HOST_SUFFIXES)
		or "." not in hostname
	):
		frappe.throw(
			frappe._(INVALID_ENDPOINT, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	return trimmed


def _decode_base64_token(token: str) -> bytes:
	normalized = token.replace("-", "+").replace("_", "/")
	padding = "=" * ((4 - len(normalized) % 4) % 4)
	try:
		return base64.b64decode(normalized + padding, validate=True)
	except (binascii.Error, ValueError):
		return b""


def check_p256dh_key(raw_key: object) -> str:
	"""Validate the browser's base64url or base64 ECDH P-256 public key."""
	if not isinstance(raw_key, str) or not P256DH_PATTERN.fullmatch(raw_key.strip()):
		frappe.throw(
			frappe._(INVALID_KEYS, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	cleaned = raw_key.strip()
	decoded = _decode_base64_token(cleaned)
	if len(decoded) < 12:
		frappe.throw(
			frappe._(INVALID_KEYS, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	return cleaned


def check_auth_key(raw_key: object) -> str:
	"""Validate the browser's base64url or base64 authentication key."""
	if not isinstance(raw_key, str) or not AUTH_PATTERN.fullmatch(raw_key.strip()):
		frappe.throw(
			frappe._(INVALID_KEYS, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	cleaned = raw_key.strip()
	decoded = _decode_base64_token(cleaned)
	if len(decoded) < 8:
		frappe.throw(
			frappe._(INVALID_KEYS, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	return cleaned


def check_expiration_time(raw_expiration: object) -> int | None:
	"""Validate optional subscription expiration timestamp in Unix milliseconds."""
	if raw_expiration in (None, ""):
		return None
	if isinstance(raw_expiration, bool):
		frappe.throw(
			frappe._(INVALID_EXPIRATION, context=TRANSLATION_CONTEXT),
			InvalidPushSubscriptionError,
		)
	if isinstance(raw_expiration, int):
		if raw_expiration < 0:
			frappe.throw(
				frappe._(INVALID_EXPIRATION, context=TRANSLATION_CONTEXT),
				InvalidPushSubscriptionError,
			)
		return raw_expiration
	if isinstance(raw_expiration, str) and raw_expiration.strip().isdigit():
		return int(raw_expiration.strip())
	frappe.throw(
		frappe._(INVALID_EXPIRATION, context=TRANSLATION_CONTEXT),
		InvalidPushSubscriptionError,
	)
	return None


def subscription_key_for(endpoint: str) -> str:
	"""Return the deterministic SHA-256 key of a normalized push endpoint URL."""
	return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def _to_stored_subscription(row: Mapping[str, object]) -> StoredPushSubscription:
	raw_exp = row.get("expiration_time")
	parsed_exp = int(str(raw_exp)) if raw_exp not in (None, "") and str(raw_exp).isdigit() else None
	raw_creation = row.get("creation")
	return StoredPushSubscription(
		name=str(row.get("name") or ""),
		user=str(row.get("user") or ""),
		endpoint=str(row.get("endpoint") or ""),
		p256dh=str(row.get("p256dh_key") or ""),
		auth=str(row.get("auth_key") or ""),
		expiration_time=parsed_exp,
		enabled=bool(int(row.get("enabled") or 0)),
		last_delivery_id=str(row["last_delivery_id"]) if row.get("last_delivery_id") else None,
		creation=str(raw_creation) if raw_creation else None,
	)


class FrappeWebPushStore:
	"""Persistence adapter for `PLT Web Push Subscription` records."""

	def __init__(self, db, new_doc, get_all=None) -> None:
		self._db = db
		self._new_doc = new_doc
		self._get_all = get_all or getattr(db, "get_all", None) or frappe.get_all

	def find_by_key(self, subscription_key: str) -> StoredPushSubscription | None:
		row = self._db.get_value(DOCTYPE, subscription_key, list(SUBSCRIPTION_FIELDS), as_dict=True)
		if not row:
			return None
		if not row.get("name"):
			row = dict(row)
			row["name"] = subscription_key
		return _to_stored_subscription(row)

	def list_for_user(self, user: str) -> list[StoredPushSubscription]:
		rows = self._get_all(
			DOCTYPE,
			filters={"user": user, "enabled": 1},
			fields=list(SUBSCRIPTION_FIELDS),
			order_by="creation asc",
			limit=MAX_SUBSCRIPTIONS_PER_USER,
		)
		return [_to_stored_subscription(row) for row in rows]

	def has_active(self, user: str) -> bool:
		return bool(self._db.count(DOCTYPE, {"user": user, "enabled": 1}) > 0)

	def upsert(
		self,
		user: str,
		*,
		subscription_key: str,
		endpoint: str,
		p256dh: str,
		auth: str,
		expiration_time: int | None,
	) -> StoredPushSubscription:
		existing = self.find_by_key(subscription_key)
		if existing is not None:
			if existing.user != user:
				frappe.throw(
					frappe._(OWN_PUSH_ONLY, context=TRANSLATION_CONTEXT),
					frappe.PermissionError,
				)
			self._db.set_value(
				DOCTYPE,
				subscription_key,
				{
					"endpoint": endpoint,
					"p256dh_key": p256dh,
					"auth_key": auth,
					"expiration_time": str(expiration_time) if expiration_time is not None else "",
					"enabled": 1,
				},
			)
			updated = self.find_by_key(subscription_key)
			if updated is not None:
				return updated
		if self._db.count(DOCTYPE, {"user": user}) >= MAX_SUBSCRIPTIONS_PER_USER:
			frappe.throw(
				frappe._(SUBSCRIPTION_LIMIT_REACHED, context=TRANSLATION_CONTEXT),
				InvalidPushSubscriptionError,
			)
		doc = self._new_doc(DOCTYPE)
		doc.subscription_key = subscription_key
		doc.user = user
		doc.endpoint = endpoint
		doc.p256dh_key = p256dh
		doc.auth_key = auth
		doc.expiration_time = str(expiration_time) if expiration_time is not None else ""
		doc.enabled = 1
		doc.last_delivery_id = ""
		record_name = subscription_key
		try:
			# ignore-permissions: session user and site company membership are verified first; the DocType grants no direct create permission.
			doc.insert(  # nosemgrep: frappe-ignore-permissions
				set_name=record_name,
				ignore_permissions=True,
			)
		except frappe.DuplicateEntryError:
			raced = self.find_by_key(subscription_key)
			if raced is None or raced.user != user:
				frappe.throw(
					frappe._(OWN_PUSH_ONLY, context=TRANSLATION_CONTEXT),
					frappe.PermissionError,
				)
			return self.upsert(
				user,
				subscription_key=subscription_key,
				endpoint=endpoint,
				p256dh=p256dh,
				auth=auth,
				expiration_time=expiration_time,
			)
		stored = self.find_by_key(subscription_key)
		if stored is not None:
			return stored
		return StoredPushSubscription(
			name=subscription_key,
			user=user,
			endpoint=endpoint,
			p256dh=p256dh,
			auth=auth,
			expiration_time=expiration_time,
			enabled=True,
		)

	def remember_delivery(self, subscription_key: str, delivery_id: str) -> None:
		self._db.set_value(
			DOCTYPE,
			subscription_key,
			"last_delivery_id",
			delivery_id,
			update_modified=False,
		)

	def delete_one(self, user: str, subscription_key: str) -> int:
		existing = self.find_by_key(subscription_key)
		if existing is None:
			return 0
		if existing.user != user:
			frappe.throw(
				frappe._(OWN_PUSH_ONLY, context=TRANSLATION_CONTEXT),
				frappe.PermissionError,
			)
		self._db.delete(DOCTYPE, {"name": subscription_key})
		return 1

	def delete_all_for_user(self, user: str) -> int:
		existing_count = int(self._db.count(DOCTYPE, {"user": user}))
		if existing_count > 0:
			self._db.delete(DOCTYPE, {"user": user})
		return existing_count

	def prune_expired(self, subscription_key: str) -> None:
		self._db.delete(DOCTYPE, {"name": subscription_key})


class WebPushService:
	"""Manage per-member browser web push subscriptions and deliver messages via a provider."""

	def __init__(
		self,
		*,
		store: FrappeWebPushStore,
		provider_factory: Callable[[], WebPushProvider],
		conf_reader: Callable[[], Mapping[str, object]] | None = None,
		membership_checker: Callable[[str], bool] | None = None,
	) -> None:
		self._store = store
		self._provider_factory = provider_factory
		self._conf_reader = conf_reader or (lambda: getattr(frappe, "conf", None) or {})
		self._membership_checker = membership_checker

	def _is_active_site_member(self, user: str) -> bool:
		if self._membership_checker is not None:
			return bool(self._membership_checker(user))
		if user == "Administrator":
			return True
		conf = self._conf_reader() or {}
		raw_org = conf.get("keycloak_organization_id")
		organization = raw_org.strip() if isinstance(raw_org, str) else ""
		if not organization:
			return True
		return bool(
			frappe.db.exists(
				MEMBERSHIP_DOCTYPE,
				{"user": user, "organization": organization, "status": "active"},
			)
		)

	def require_member(self, user: str) -> str:
		if not isinstance(user, str) or not user.strip() or user == "Guest":
			frappe.throw(
				frappe._(SIGN_IN_REQUIRED, context=TRANSLATION_CONTEXT),
				frappe.PermissionError,
			)
		clean_user = user.strip()
		if not self._is_active_site_member(clean_user):
			frappe.throw(
				frappe._(MEMBERSHIP_REQUIRED, context=TRANSLATION_CONTEXT),
				frappe.PermissionError,
			)
		return clean_user

	def _vapid_public_key(self) -> str | None:
		conf = self._conf_reader() or {}
		private_scalar = read_vapid_private_key(conf.get("web_push_vapid_private_key"))
		if private_scalar is not None:
			# The browser must subscribe with the public half of the key that signs each push.
			return vapid_public_key_for(private_scalar)
		raw_vapid = conf.get("web_push_vapid_public_key")
		if isinstance(raw_vapid, str) and raw_vapid.strip():
			return raw_vapid.strip()
		return None

	def is_enabled(self, user: str) -> bool:
		if not isinstance(user, str) or not user.strip() or user == "Guest":
			return False
		if isinstance(self._provider_factory(), DisabledWebPushProvider):
			return False
		return self._store.has_active(user.strip())

	def status(self, user: str) -> dict:
		member = self.require_member(user)
		subscriptions = self._store.list_for_user(member)
		active = bool(subscriptions)
		return {
			"enabled": active,
			"subscribed": active,
			"subscriptions": [{"endpoint": sub.endpoint, "creation": sub.creation} for sub in subscriptions],
			"vapid_public_key": self._vapid_public_key(),
		}

	def subscribe(
		self,
		user: str,
		*,
		endpoint: object,
		p256dh: object,
		auth: object,
		expiration_time: object = None,
	) -> dict:
		member = self.require_member(user)
		checked_endpoint = check_push_endpoint(endpoint)
		checked_p256dh = check_p256dh_key(p256dh)
		checked_auth = check_auth_key(auth)
		checked_expiration = check_expiration_time(expiration_time)
		sub_key = subscription_key_for(checked_endpoint)
		self._store.upsert(
			member,
			subscription_key=sub_key,
			endpoint=checked_endpoint,
			p256dh=checked_p256dh,
			auth=checked_auth,
			expiration_time=checked_expiration,
		)
		return {
			"enabled": True,
			"subscribed": True,
			"endpoint": checked_endpoint,
		}

	def unsubscribe(self, user: str, *, endpoint: object = None) -> dict:
		if not isinstance(user, str) or not user.strip() or user == "Guest":
			frappe.throw(
				frappe._(SIGN_IN_REQUIRED, context=TRANSLATION_CONTEXT),
				frappe.PermissionError,
			)
		member = user.strip()
		if endpoint in (None, ""):
			deleted_count = self._store.delete_all_for_user(member)
		else:
			if (
				not isinstance(endpoint, str)
				or not endpoint.strip()
				or len(endpoint.strip()) > MAX_ENDPOINT_LENGTH
			):
				frappe.throw(
					frappe._(INVALID_ENDPOINT, context=TRANSLATION_CONTEXT),
					InvalidPushSubscriptionError,
				)
			sub_key = subscription_key_for(endpoint.strip())
			deleted_count = self._store.delete_one(member, sub_key)
		remaining = self._store.list_for_user(member)
		active = bool(remaining)
		return {
			"enabled": active,
			"subscribed": active,
			"deleted": deleted_count,
		}

	def deliver_to_user(self, message: PushMessage) -> int:
		subscriptions = self._store.list_for_user(message.recipient)
		if not subscriptions:
			return 0
		push_provider = self._provider_factory()
		delivered_count = 0
		for subscription in subscriptions:
			if subscription.last_delivery_id == message.delivery_id:
				continue
			send_outcome = push_provider.send(subscription, message)
			if send_outcome.expired or send_outcome.status_code in (404, 410):
				self._store.prune_expired(subscription.name)
				continue
			if send_outcome.delivered:
				self._store.remember_delivery(subscription.name, message.delivery_id)
				delivered_count += 1
		return delivered_count


class WebPushChannel:
	"""Notification channel adapter that delivers localized notifications via `WebPushService`."""

	def __init__(self, service: WebPushService) -> None:
		self._service = service

	def deliver(
		self,
		*,
		recipient: str,
		delivery_id: str,
		subject: str,
		message: str,
		locale: str,
		record: tuple[str, str] | None = None,
	) -> bool:
		record_type = record[0].strip() if record is not None else None
		record_name = record[1].strip() if record is not None else None
		push_message = PushMessage(
			delivery_id=delivery_id,
			recipient=recipient,
			title=subject,
			body=html.unescape(message),
			locale=locale,
			tag=delivery_id,
			record_type=record_type,
			record_name=record_name,
		)
		return self._service.deliver_to_user(push_message) > 0


def default_web_push_service() -> WebPushService:
	"""Construct the default `WebPushService` wired to Frappe storage and site configuration."""
	store = FrappeWebPushStore(frappe.db, frappe.new_doc)
	return WebPushService(
		store=store,
		provider_factory=resolve_web_push_provider,
	)


def delete_user_subscriptions(user_doc, method=None) -> None:
	"""Remove all stored web push subscriptions of a deleted `User` record."""
	if method is not None and not isinstance(method, str):
		return
	frappe.db.delete(DOCTYPE, {"user": user_doc.name})
