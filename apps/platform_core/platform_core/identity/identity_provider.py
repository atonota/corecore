# SPDX-License-Identifier: MIT
"""The identity provider behind one interface (CC-198).

idpass or a compatible provider proves who a person is. This app decides the rest: the site
membership comes from the local identity link and the user account (`sign_in.resolve_user`).

The sign-in callback only takes a `VerifiedIdentity` from an `IdentityProvider`. Any other answer,
or a provider error, opens no session. `KeycloakIdentityProvider` is the provider used on the sites.
It exchanges the code with PKCE and verifies the ID token with `oidc_verify`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from frappe import _

from platform_core.identity import jwks, oidc_endpoints
from platform_core.identity.exceptions import IdentityProviderUnavailable

LEEWAY = 30


class IdentityNotVerifiedError(Exception):
	"""The provider did not verify the response. The message is safe to show."""

	def __init__(self, status: int, message: str):
		super().__init__(message)
		self.status = status
		self.message = message


@dataclass(frozen=True)
class VerifiedIdentity:
	"""One identity the provider has verified. It cannot change after it is made.

	`claims` are the verified claims. Their `sub` equals `subject`. `tokens` holds what the
	provider returned for the session, for example `refresh_token`.
	"""

	issuer: str
	subject: str
	claims: Mapping = field(default_factory=dict)
	tokens: Mapping = field(default_factory=dict)

	def __post_init__(self):
		if not isinstance(self.issuer, str) or not self.issuer.strip():
			raise IdentityNotVerifiedError(
				400, _("The identity provider did not send an issuer.", context="platform_core.identity")
			)
		if not isinstance(self.subject, str) or not self.subject.strip():
			raise IdentityNotVerifiedError(
				400, _("The identity provider did not send a subject.", context="platform_core.identity")
			)
		if (
			not isinstance(self.claims, Mapping)
			or self.claims.get("sub") != self.subject
			or self.claims.get("iss", self.issuer) != self.issuer
		):
			raise IdentityNotVerifiedError(
				400,
				_("The identity provider sent an inconsistent identity.", context="platform_core.identity"),
			)
		object.__setattr__(self, "claims", MappingProxyType(dict(self.claims)))
		object.__setattr__(self, "tokens", MappingProxyType(dict(self.tokens or {})))


class IdentityProvider(ABC):
	"""Interface of idpass or a compatible identity provider."""

	@abstractmethod
	def verify(self, code: str, attempt: dict) -> VerifiedIdentity:
		"""Turns the callback `code` of one sign-in attempt into a verified identity.

		`attempt` is the stored attempt with `verifier` (PKCE) and `nonce`. Raises
		`IdentityNotVerifiedError` when the response cannot be verified.
		"""


class KeycloakIdentityProvider(IdentityProvider):
	"""The provider of the sites: idpass by default, or the standard OIDC provider of the settings.

	`exchange` is the code exchange, `(settings, code, verifier, redirect_uri) -> dict`. It raises
	`exchange_error` when the token endpoint gives no token.
	"""

	def __init__(
		self,
		settings,
		exchange: Callable[..., dict],
		exchange_error: type[Exception],
		redirect_uri: str,
	):
		self.settings = settings
		self.exchange = exchange
		self.exchange_error = exchange_error
		self.redirect_uri = redirect_uri

	def verify(self, code: str, attempt: dict) -> VerifiedIdentity:
		try:
			tokens = self.exchange(self.settings, code, attempt["verifier"], self.redirect_uri)
		except self.exchange_error as error:
			raise IdentityNotVerifiedError(
				503, _("The identity provider could not be reached.", context="platform_core.identity")
			) from error
		id_token = tokens.get("id_token") if isinstance(tokens, dict) else None
		if not isinstance(id_token, str) or not id_token:
			raise IdentityNotVerifiedError(
				400,
				_(
					"The identity provider did not return an identity token.",
					context="platform_core.identity",
				),
			)

		from oidc_verify import TokenError, verify_id_token

		try:
			claims = verify_id_token(
				id_token,
				cache=jwks.jwks_cache(oidc_endpoints.jwks_url(self.settings)),
				issuer=self.settings.issuer,
				client_id=self.settings.client_id,
				nonce=attempt["nonce"],
				leeway=LEEWAY,
			)
		except TokenError as error:
			raise IdentityNotVerifiedError(
				400,
				_("The identity token is not valid ({0}).", context="platform_core.identity").format(
					error.code
				),
			) from error
		except Exception as error:
			if not (jwks.is_keys_unavailable(error) or isinstance(error, IdentityProviderUnavailable)):
				raise
			raise IdentityNotVerifiedError(
				503, _("The identity provider keys are not available.", context="platform_core.identity")
			) from error
		subject = claims.get("sub")
		return VerifiedIdentity(
			issuer=self.settings.issuer,
			subject=subject if isinstance(subject, str) else "",
			claims=claims,
			tokens={"refresh_token": tokens.get("refresh_token")},
		)
