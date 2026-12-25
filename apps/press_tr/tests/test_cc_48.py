# SPDX-License-Identifier: AGPL-3.0
"""CC-48: the team invitation goes to the invited address by e-mail.

Acceptance criteria:
- CC-48-A: an admin enters the target address. The local mailbox of that address holds one
  message with the right company name and link.
- CC-48-B: an ordinary member tries the same. The request is refused and no message is made.

The tests call `press_tr.api.team.invite`, the whitelisted endpoint. `frappe.sendmail` is the local
mailbox here: it records each message. No real e-mail leaves and no membership is opened.
"""

import hashlib
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import frappe
from test_trial_and_invite import CONTRACT, INVITE_ROUTE, _facade, _press_modules, translate
from werkzeug.exceptions import ServiceUnavailable

ADMIN = "admin@company-a.example.test"
MEMBER = "member@company-a.example.test"
TARGET = "new.person@example.test"
COMPANY = "Example Company A"
PANEL = "https://panel.example.test"


class LocalMailbox:
	"""Stand-in for `frappe.sendmail`. Each call puts one message in the box of each recipient."""

	def __init__(self):
		self.messages = []

	def __call__(self, **message):
		self.messages.append(message)

	def inbox(self, address):
		return [message for message in self.messages if address in message.get("recipients", [])]


class CompanyInvitationEmailTest(unittest.TestCase):
	def setUp(self):
		from press_tr.api import team
		from press_tr.press_identity import customer, invitation_email, invitations

		self.team = team
		self.customer = customer
		self.invitations = invitations
		self.invitation_email = invitation_email

	def invite(self, *, user, owner=False, admin=False, panel_url=PANEL, mailbox=None, post=None):
		facade = _facade({"email": TARGET}, user=user)
		facade.conf.platform_panel_url = panel_url
		facade.local.team.return_value = SimpleNamespace(
			name="team-a", team_title=COMPANY, custom_ptr_keycloak_org_id="org-1"
		)
		mailbox = mailbox if mailbox is not None else LocalMailbox()
		facade.sendmail.side_effect = mailbox
		response = Mock(status_code=200)
		response.json.return_value = {
			"subject": None,
			"previews": [{"operation": "keycloak.create_user"}],
			"preview_digest": "d" * 64,
		}
		post = post or Mock(return_value=response)
		modules, _utils, _trial = _press_modules(owner=owner, admin=admin)
		with (
			patch.dict(sys.modules, modules),
			patch.object(self.team, "frappe", facade),
			patch.object(self.customer, "frappe", facade),
			patch.object(self.invitations, "frappe", facade),
			patch.object(self.invitation_email, "frappe", facade),
			patch.object(self.team, "_", side_effect=translate),
			patch.object(self.customer, "_", side_effect=translate),
			patch.object(self.invitations, "_", side_effect=translate),
			patch.object(self.invitation_email, "_", side_effect=translate),
			patch.object(self.customer, "human_identity", return_value=SimpleNamespace(name="link-1")),
			patch.object(self.invitations, "service_token", Mock(return_value="service-token")),
			patch.object(self.invitations.requests, "post", post),
			patch("press_tr.press_identity.disposable_email.frappe", facade),
			patch("press_tr.press_identity.disposable_email._", side_effect=translate),
		):
			answer = self.team.invite(email=TARGET)
		return answer, mailbox, facade

	def test_cc_48_a_admin_invitation_reaches_only_the_target_mailbox(self):
		answer, mailbox, facade = self.invite(user=ADMIN, admin=True)

		self.assertEqual(answer, {"preview_digest": "d" * 64})
		inbox = mailbox.inbox(TARGET)
		self.assertEqual(len(inbox), 1)
		self.assertEqual(len(mailbox.messages), 1)
		message = inbox[0]
		# Only the invited address gets the message.
		self.assertEqual(message["recipients"], [TARGET])
		for copy_field in ("cc", "bcc"):
			self.assertFalse(message.get(copy_field))
		self.assertEqual(message["template"], "invite_team_member")
		self.assertEqual(message["args"]["invited_by"], COMPANY)

		# The link is a temporary panel link. It carries a random token, not the address or team.
		link = message["args"]["link"]
		parts = urlsplit(link)
		self.assertEqual(f"{parts.scheme}://{parts.netloc}", PANEL)
		token = parse_qs(parts.query)["token"][0]
		self.assertGreaterEqual(len(token), 32)
		self.assertNotIn(TARGET, link)
		self.assertNotIn("team-a", link)

		# The token is saved only as a hash and only for a limited time.
		key = f"ptr:team-invite-link:{hashlib.sha256(token.encode()).hexdigest()}"
		self.assertEqual(facade.cache.lifetimes[key], self.invitation_email.LINK_LIFETIME_SECONDS)
		self.assertEqual(
			json.loads(facade.cache.values[key]),
			{"team": "team-a", "email": TARGET, "preview_digest": "d" * 64},
		)
		self.assertNotIn(token, json.dumps(facade.cache.values))

	def test_cc_48_b_ordinary_member_is_refused_and_no_message_is_made(self):
		mailbox, post = LocalMailbox(), Mock()
		with self.assertRaises(frappe.PermissionError):
			self.invite(user=MEMBER, owner=False, admin=False, mailbox=mailbox, post=post)
		self.assertEqual(mailbox.messages, [])
		self.assertEqual(mailbox.inbox(TARGET), [])
		post.assert_not_called()

	def test_missing_panel_address_stops_before_any_preview_or_message(self):
		for panel_url in (None, "", "http://panel.example.test"):
			mailbox, post = LocalMailbox(), Mock()
			with self.subTest(panel_url=panel_url), self.assertRaises(ServiceUnavailable):
				self.invite(user=ADMIN, admin=True, panel_url=panel_url, mailbox=mailbox, post=post)
			self.assertEqual(mailbox.messages, [])
			post.assert_not_called()

	def test_each_invitation_gets_its_own_link(self):
		first = self.invite(user=ADMIN, owner=True)[1].messages[0]["args"]["link"]
		second = self.invite(user=ADMIN, owner=True)[1].messages[0]["args"]["link"]
		self.assertNotEqual(first, second)

	def test_contract_documents_the_email_and_the_link_lifetime(self):
		text = CONTRACT.read_text(encoding="utf-8")
		invite = text.split(f"  {INVITE_ROUTE}:\n", 1)[1].split("\n  /api/method/", 1)[0]
		self.assertIn("CC-48", invite)
		self.assertIn(f"expires after {self.invitation_email.LINK_LIFETIME_SECONDS} seconds", invite)


if __name__ == "__main__":
	unittest.main()
