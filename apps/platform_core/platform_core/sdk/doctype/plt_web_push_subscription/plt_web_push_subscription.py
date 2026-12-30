# SPDX-License-Identifier: MIT
"""Document controller for `PLT Web Push Subscription` (CC-P362)."""

from frappe.model.document import Document

from platform_core import web_push


class PLTWebPushSubscription(Document):
	"""Stored browser web push subscription of one signed-in member."""

	def validate(self) -> None:
		self.endpoint = web_push.check_push_endpoint(self.endpoint)
		self.p256dh_key = web_push.check_p256dh_key(self.p256dh_key)
		self.auth_key = web_push.check_auth_key(self.auth_key)
		self.subscription_key = web_push.subscription_key_for(self.endpoint)
