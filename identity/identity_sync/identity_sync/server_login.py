# SPDX-License-Identifier: MIT
"""`atonota_login` reads and the tenant checks behind them (AJA-459, AJA-473).

Platform_core sites call these endpoints with their service token. The tenant always comes from the
token's `azp`, never from the body. `identity_sync.server` mixes this class into its endpoint logic.
"""

from __future__ import annotations

import logging

from identity_sync import login_reads
from identity_sync.events import RESOURCE_ID
from identity_sync.httpjson import HttpError, TransportError
from identity_sync.mapping import Tenant, service_client_id
from identity_sync.server_requests import Reply, _BadRequest, _Forbidden, _json_object, _text

_LOG = logging.getLogger("identity_sync")


class _LoginApi:
    """Sign-in platform reads and unlinking for tenant sites. Needs `_app`, `_settings` and `_platforms`."""


    def get_login_providers(self, body: bytes, azp: str) -> Reply:
        """The sign-in platforms the calling tenant may show. The request names no person.

        The tenant comes from the token's `azp`. General platforms and the platforms of the
        tenant's own organization are listed. A platform of another tenant is never named.
        """
        if body:
            raise _BadRequest
        tenant = self._login_tenant("list_login_providers", azp)
        try:
            platforms = login_reads.visible_to(self._platforms.get(), tenant.organization)
        except (HttpError, TransportError):
            _LOG.warning("read operation=list_login_providers azp=%s outcome=upstream_failed", azp)
            raise
        _LOG.info("read operation=list_login_providers azp=%s outcome=executed", azp)
        return 200, login_reads.provider_list(platforms)

    def post_linked_accounts(self, body: bytes, azp: str) -> Reply:
        """The tenant's platforms with a `linked` flag for one member, and the count of local sign-in ways.

        The person must be a member of the calling tenant's organization. An unknown person and
        a member of another tenant get the same 403. The reply is never kept.
        """
        payload = _json_object(body)
        if set(payload) != {"subject"}:
            raise _BadRequest
        subject = _text(payload, "subject", required=True, max_length=128)
        if not RESOURCE_ID.fullmatch(subject):
            raise _BadRequest
        tenant = self._login_tenant("list_linked_accounts", azp)
        keycloak = self._app.keycloak
        try:
            if not self._is_member(subject, tenant.organization):
                _LOG.warning("read operation=list_linked_accounts azp=%s outcome=forbidden", azp)
                raise _Forbidden
            platforms = login_reads.visible_to(self._platforms.get(), tenant.organization)
            reply = login_reads.linked_accounts(
                platforms, keycloak.list_federated_identities(subject), keycloak.list_credentials(subject)
            )
        except (HttpError, TransportError):
            _LOG.warning("read operation=list_linked_accounts azp=%s outcome=upstream_failed", azp)
            raise
        # The log names the endpoint, the caller and the result, never the person.
        _LOG.info("read operation=list_linked_accounts azp=%s outcome=executed", azp)
        return 200, reply

    def post_unlink_account(self, body: bytes, azp: str) -> Reply:
        """Remove one platform link of a member (AJA-473). The reply is the new linked-account list.

        The person must be a member of the calling tenant's organization. The platform must be in the
        tenant's list; another tenant's platform and an unknown one get the same 400. A platform that
        is not linked changes nothing. The last way to sign in is kept and the reply is 409.
        """
        payload = _json_object(body)
        if set(payload) != {"subject", "provider"}:
            raise _BadRequest
        subject = _text(payload, "subject", required=True, max_length=128)
        provider = payload.get("provider")
        if not RESOURCE_ID.fullmatch(subject) or not isinstance(provider, str) or not login_reads.ALIAS.fullmatch(provider):
            raise _BadRequest
        operation = "unlink_account"
        tenant = self._login_tenant(operation, azp)
        keycloak = self._app.keycloak
        try:
            if not self._is_member(subject, tenant.organization):
                _LOG.warning("write operation=%s azp=%s outcome=forbidden", operation, azp)
                raise _Forbidden
            platforms = login_reads.visible_to(self._platforms.get(), tenant.organization)
            if provider not in {platform.alias for platform in platforms}:
                _LOG.warning("write operation=%s azp=%s outcome=unknown_platform", operation, azp)
                raise _BadRequest
            federated = keycloak.list_federated_identities(subject)
            credentials = keycloak.list_credentials(subject)
            if any(row.get("identityProvider") == provider for row in federated):
                if login_reads.remaining_ways_in(platforms, federated, credentials, provider) == 0:
                    _LOG.warning("write operation=%s azp=%s outcome=last_sign_in_method", operation, azp)
                    return 409, {"error": "last_sign_in_method"}
                keycloak.delete_federated_identity(subject, provider)
                federated = keycloak.list_federated_identities(subject)
                outcome = "executed"
            else:
                outcome = "not_linked"
            reply = login_reads.linked_accounts(platforms, federated, credentials)
        except (HttpError, TransportError):
            _LOG.warning("write operation=%s azp=%s outcome=upstream_failed", operation, azp)
            raise
        # The log names the endpoint, the caller and the result, never the person or the platform.
        _LOG.info("write operation=%s azp=%s outcome=%s", operation, azp, outcome)
        return 200, reply

    def _login_tenant(self, operation: str, azp: str) -> Tenant:
        tenant = self._tenant_of(azp)
        if tenant is None:
            _LOG.warning("read operation=%s azp=%s outcome=forbidden", operation, azp)
            raise _Forbidden
        return tenant

    def _load_platforms(self) -> tuple[login_reads.Platform, ...]:
        keycloak = self._app.keycloak
        aliases: dict[str, str | None] = {}

        def organization_alias(organization_id: str) -> str | None:
            if organization_id not in aliases:
                organization = keycloak.get_organization(organization_id)
                aliases[organization_id] = organization.alias if organization is not None else None
            return aliases[organization_id]

        return login_reads.catalog(keycloak.list_identity_providers(), organization_alias)

    def _tenant_of(self, azp: str) -> Tenant | None:
        """The tenant whose service client is calling. The tenant comes from the token, never from the body.

        Only `site-<tenant>-service` maps to a tenant. The browser client `site-<tenant>` does not.
        """
        return next((tenant for tenant in self._settings.tenants if service_client_id(tenant.name) == azp), None)

    def _require_own_organization(self, azp: str, organization_id: str) -> None:
        """A tenant site may only invite into its own organization.

        The execute list holds the tenant site clients. Without this check the site of one
        tenant could add users to the organization of another tenant. A caller that is not
        a tenant site (a preview client) is not bound to a tenant.
        """
        tenant = self._tenant_of(azp)
        if tenant is None:
            if azp in self._settings.execute_azp:
                # Listed to execute but bound to no tenant: nobody's organization is its own.
                _LOG.warning("execute operation=invite_user azp=%s outcome=forbidden", azp)
                raise _Forbidden
            return  # a preview client reads for the whole platform
        organization = self._app.keycloak.get_organization(organization_id)
        if organization is None or organization.alias != tenant.organization:
            _LOG.warning("execute operation=invite_user azp=%s outcome=forbidden", azp)
            raise _Forbidden

    def _is_member(self, subject: str, organization_alias: str) -> bool:
        keycloak = self._app.keycloak
        if keycloak.get_user(subject) is None:
            return False
        return any(org.alias == organization_alias for org in keycloak.list_user_organizations(subject))
