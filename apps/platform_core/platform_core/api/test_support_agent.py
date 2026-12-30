# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `platform_core.api.support_agent` (CC-P387).

The `cc-p387` trial site of `platform_core.tests.test_cc_p387` stands for a site with ERPNext and
Helpdesk. A guest and an agent asking for a ticket outside their access are refused with 403.
The answer names no amount and the site's records do not change.
"""

from __future__ import annotations

from platform_core.tests.test_cc_p387 import (
	AGENT,
	OTHER_TICKET,
	TICKET,
	SupportAgentTrialCase,
	SupportTrialSite,
)


class TestSupportAgentEndpointAccess(SupportAgentTrialCase):
	"""Verify guest denial and foreign data denial for `get_agent_ticket`."""

	def test_get_agent_ticket_guest_denied(self):
		site = SupportTrialSite()
		site.user = "Guest"
		self.assert_refused_without_amount(site, lambda: self.open_ticket(site, TICKET))

	def test_get_agent_ticket_foreign_data_denied(self):
		site = SupportTrialSite()
		site.user = AGENT
		# The ticket belongs to another team. The agent has no read access to it.
		self.assert_refused_without_amount(site, lambda: self.open_ticket(site, OTHER_TICKET))
		self.assertEqual(site.response_headers, {})
