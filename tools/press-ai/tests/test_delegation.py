# SPDX-License-Identifier: MIT
"""G-28: the agent acts in Press on the user's behalf with a Press-issued OAuth2 grant.

Three identity modes exist (docs/handoff/ai-identity.md):
- `own_user`: the user's own Press API key (the default, unchanged behaviour).
- `service_account`: a separate Press account. Only the operator (operations) tools may use it.
- `delegated`: a short-lived Press OAuth2 access token bound to one user and one Press host. It lives in memory
  only; refresh tokens are never accepted. A Keycloak login or Keycloak token never stands in for it.

All Press traffic goes to the local fake Press. No live Press call is made.
"""

import base64
import datetime as dt
import json
import unittest

import support
from press_ai.config import Config
from press_ai.delegation import DelegatedGrant
from press_ai.errors import ApprovalError, ConfigError
from press_ai.tools import Context, Toolbox
from support import Clock, PressCase, approve

# Synthetic grant values, assembled at run time like the fake keys in fake_press.py.
USER_GRANT = "pressoauth" + "Access0123456789abcd"
OTHER_GRANT = "pressoauth" + "Access9876543210wxyz"
REFRESH_VALUE = "r-" + "synthetic-value"
USER = "operator@example.test"


def _b64(jwt_part):
    return base64.urlsafe_b64encode(json.dumps(jwt_part).encode()).rstrip(b"=").decode()


# A Keycloak access token is a signed JWT. The value is assembled at run time and carries a fake signature.
KEYCLOAK_TOKEN = ".".join(
    [
        _b64({"alg": "RS256", "typ": "JWT"}),
        _b64({"iss": "https://id.example.test/realms/platform", "sub": USER, "aud": "press"}),
        "c2lnbmF0dXJl",
    ]
)


def delegated_settings(home, url, identity="delegated", principal="team", team="team-alpha", mutations=()):
    press = {
        "base_url": url,
        "principal": principal,
        "identity": identity,
        "timeout_seconds": 5,
        "enabled_mutations": list(mutations),
        "allow_insecure_loopback": True,
    }
    if identity == "delegated":
        press["credentials"] = {"source": "delegated_grant"}
    else:
        press["credentials"] = {"source": "file", "path": home.credentials()}
    if team:
        press["team"] = team
    return {"approval": {"state_dir": home.path("state")}, "press": press}


class DelegatedCase(PressCase):
    MUTATIONS = ("site.backup",)

    def setUp(self):
        super().setUp()
        self.fake.oauth_tokens = {USER_GRANT: USER, OTHER_GRANT: "other@example.test"}
        self.config = Config(delegated_settings(self.home, self.server.url, mutations=self.MUTATIONS))
        self.ctx = Context(self.config, clock=self.clock)
        self.tools = Toolbox(self.ctx)

    def grant(self, token=USER_GRANT, user=USER, target=None, issuer=None, minutes=10):
        target = target or self.server.url
        return DelegatedGrant(
            access_token=token,
            user=user,
            target=target,
            issuer=issuer or target,
            expires_at=self.clock() + dt.timedelta(minutes=minutes),
        )


class DelegatedAccess(DelegatedCase):
    def test_agent_calls_press_with_the_users_grant(self):
        self.ctx.delegate(self.grant())
        context = self.call("press_read", operation="team.context")
        self.assertEqual(context["result"]["untrusted_data"]["user"], USER)
        self.assertTrue(self.fake.requests)
        for _, _, headers in self.fake.requests:
            self.assertEqual(headers.get("Authorization"), "Bearer " + USER_GRANT)
            self.assertEqual(headers.get("X-Press-Team"), "team-alpha")
        # Press confirms the user before the tool runs.
        self.assertEqual(self.methods()[0], "frappe.auth.get_logged_user")

    def test_user_is_checked_on_every_tool_call(self):
        self.ctx.delegate(self.grant())
        self.call("press_read", operation="release_group.get", params={"release_group": "bench-0042"})
        self.call("press_read", operation="release_group.get", params={"release_group": "bench-0042"})
        self.assertEqual(self.methods().count("frappe.auth.get_logged_user"), 2)

    def test_grant_for_another_user_is_refused(self):
        self.ctx.delegate(self.grant(token=OTHER_GRANT, user=USER))
        with self.assertRaises(ConfigError) as caught:
            self.call("press_read", operation="release_group.get", params={"release_group": "bench-0042"})
        self.assertEqual(caught.exception.code, "delegated_user_mismatch")
        self.assertEqual(self.methods(), ["frappe.auth.get_logged_user"])

    def test_expired_grant_is_refused_before_any_request(self):
        self.ctx.delegate(self.grant(minutes=1))
        self.clock.advance(minutes=2)
        with self.assertRaises(ConfigError) as caught:
            self.call("press_read", operation="team.context")
        self.assertEqual(caught.exception.code, "delegated_grant_expired")
        self.assertEqual(self.fake.requests, [])

    def test_grant_for_another_press_host_is_refused(self):
        with self.assertRaises(ConfigError) as caught:
            self.ctx.delegate(self.grant(target="https://press.other.example.test"))
        self.assertEqual(caught.exception.code, "delegated_wrong_target")
        with self.assertRaises(ConfigError):
            self.call("press_read", operation="team.context")
        self.assertEqual(self.fake.requests, [])

    def test_refresh_token_is_never_accepted(self):
        with self.assertRaises(ConfigError) as caught:
            DelegatedGrant(
                access_token=USER_GRANT,
                user=USER,
                target=self.server.url,
                issuer=self.server.url,
                expires_at=self.clock() + dt.timedelta(minutes=5),
                refresh_token=REFRESH_VALUE,
            )
        self.assertEqual(caught.exception.code, "delegated_grant_invalid")

    def test_grant_needs_an_aware_expiry(self):
        with self.assertRaises(ConfigError):
            DelegatedGrant(
                access_token=USER_GRANT,
                user=USER,
                target=self.server.url,
                issuer=self.server.url,
                expires_at=dt.datetime(2026, 10, 8, 12, 10),
            )

    def test_token_stays_out_of_outputs_status_and_state(self):
        grant = self.grant()
        self.assertNotIn(USER_GRANT, repr(grant))
        self.ctx.delegate(grant)
        status = self.call("kit_status")
        self.assertEqual(status["press"]["identity"], "delegated")
        self.assertNotIn(USER_GRANT, json.dumps(status))
        proposal = self.call("press_propose", operation="site.backup", params={"site": "school.example.test"})
        self.assertNotIn(USER_GRANT, json.dumps(proposal))
        self.assertNotIn(USER_GRANT, self.state_text())

    def test_proposal_of_one_user_cannot_run_under_another_users_grant(self):
        self.ctx.delegate(self.grant())
        proposal = self.call("press_propose", operation="site.backup", params={"site": "school.example.test"})
        approve(self.ctx, proposal["proposal_id"])
        other_ctx = Context(self.config, clock=self.clock)
        other_ctx.delegate(self.grant(token=OTHER_GRANT, user="other@example.test"))
        with self.assertRaises(ApprovalError) as caught:
            Toolbox(other_ctx).call("press_execute", {"proposal_id": proposal["proposal_id"]})
        self.assertEqual(caught.exception.code, "authority_changed")
        self.assertNotIn("press.api.site.backup", self.methods())


class KeycloakIsNotAPressGrant(DelegatedCase):
    def test_keycloak_login_alone_gives_no_press_access(self):
        # The API key file exists on disk, yet delegated mode never falls back to it.
        with self.assertRaises(ConfigError) as caught:
            self.call("press_read", operation="team.context")
        self.assertEqual(caught.exception.code, "delegated_grant_required")
        self.assertEqual(self.fake.requests, [])

    def test_keycloak_token_is_refused_before_any_request(self):
        with self.assertRaises(ConfigError) as caught:
            self.ctx.delegate(self.grant(token=KEYCLOAK_TOKEN))
        self.assertEqual(caught.exception.code, "delegated_not_press_grant")
        self.assertEqual(self.fake.requests, [])

    def test_grant_issued_by_keycloak_is_refused(self):
        with self.assertRaises(ConfigError) as caught:
            self.ctx.delegate(self.grant(issuer="https://id.example.test/realms/platform"))
        self.assertEqual(caught.exception.code, "delegated_not_press_grant")

    def test_press_rejects_a_keycloak_token_too(self):
        # Defence in depth: the fake Press, like Frappe, only knows its own OAuth tokens.
        self.fake.oauth_tokens = {}
        self.ctx.delegate(self.grant())
        with self.assertRaises(Exception) as caught:
            self.call("press_read", operation="team.context")
        self.assertEqual(getattr(caught.exception, "code", None), "press_authentication")


class ServiceAccountScope(unittest.TestCase):
    def setUp(self):
        self.home = support.TempHome()
        self.addCleanup(self.home.cleanup)
        self.url = "http://127.0.0.1:9"

    def test_service_account_is_refused_for_user_tools(self):
        with self.assertRaises(ConfigError) as caught:
            Config(delegated_settings(self.home, self.url, identity="service_account", principal="team"))
        self.assertEqual(caught.exception.code, "service_account_operations_only")

    def test_service_account_runs_operations_tools(self):
        config = Config(delegated_settings(self.home, self.url, identity="service_account", principal="operator"))
        self.assertEqual(config.press.identity, "service_account")
        self.assertEqual(config.press.summary()["identity"], "service_account")

    def test_service_account_cannot_take_a_delegated_grant(self):
        config = Config(delegated_settings(self.home, self.url, identity="service_account", principal="operator"))
        ctx = Context(config, clock=Clock())
        with self.assertRaises(ConfigError) as caught:
            ctx.delegate(
                DelegatedGrant(
                    access_token=USER_GRANT,
                    user=USER,
                    target=self.url,
                    issuer=self.url,
                    expires_at=ctx.clock() + dt.timedelta(minutes=5),
                )
            )
        self.assertEqual(caught.exception.code, "delegated_mode_off")

    def test_delegated_grant_is_for_user_tools_only(self):
        with self.assertRaises(ConfigError) as caught:
            Config(delegated_settings(self.home, self.url, identity="delegated", principal="operator"))
        self.assertEqual(caught.exception.code, "delegated_user_tools_only")

    def test_identity_and_credentials_must_agree(self):
        settings = delegated_settings(self.home, self.url, identity="own_user")
        settings["press"]["credentials"] = {"source": "delegated_grant"}
        with self.assertRaises(ConfigError):
            Config(settings)
        settings = delegated_settings(self.home, self.url, identity="delegated")
        settings["press"]["credentials"] = {"source": "file", "path": self.home.credentials()}
        with self.assertRaises(ConfigError):
            Config(settings)

    def test_default_identity_is_own_user(self):
        settings = delegated_settings(self.home, self.url, identity="own_user")
        del settings["press"]["identity"]
        self.assertEqual(Config(settings).press.identity, "own_user")


class OwnUserUnchanged(PressCase):
    def test_own_user_keeps_api_key_and_takes_no_grant(self):
        self.call("press_read", operation="team.context")
        self.assertTrue(all(h["Authorization"].startswith("token ") for _, _, h in self.fake.requests))
        with self.assertRaises(ConfigError) as caught:
            self.ctx.delegate(
                DelegatedGrant(
                    access_token=USER_GRANT,
                    user=USER,
                    target=self.server.url,
                    issuer=self.server.url,
                    expires_at=self.clock() + dt.timedelta(minutes=5),
                )
            )
        self.assertEqual(caught.exception.code, "delegated_mode_off")


if __name__ == "__main__":
    unittest.main()
