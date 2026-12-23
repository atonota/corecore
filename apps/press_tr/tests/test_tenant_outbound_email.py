"""Exercise the tenant sender gate and Press plan projection without network services."""

import importlib
import json
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_outbound_email_hooks import FakeAccount, fake_frappe

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps/platform_core"))


class TenantOutboundTest(unittest.TestCase):
	def test_tenant_hook_refuses_unapproved_sender_and_enforces_projected_quota(self):
		hook_file = ROOT / "apps/platform_core/platform_core/hooks.py"
		self.assertEqual(hook_file.read_text().count("\noverride_email_send ="), 1)
		hook = runpy.run_path(str(hook_file))["override_email_send"]
		module, function = hook.rsplit(".", 1)
		press_hooks = runpy.run_path(str(ROOT / "apps/press_tr/press_tr/hooks.py"))
		self.assertIn(
			"press_tr.outbound_email.site_policy.SiteEmailPolicy",
			press_hooks["extend_doctype_class"]["Site"],
		)
		account = FakeAccount()
		site = fake_frappe()
		site.db = Mock(get_value=Mock(return_value=1))
		policy = {"enabled": True, "verified_senders": []}
		site.conf["outbound_email_policy"] = policy
		queue = Mock(get_email_account=Mock(return_value=account))
		message = f"From: {account.email_id}\r\n\r\nTest message".encode()
		with patch.dict(sys.modules, {"frappe": site}):
			projection = importlib.import_module("press_tr.outbound_email.site_policy")
			self.addCleanup(sys.modules.pop, projection.__name__, None)
			base = type("NativeSite", (), {"get_plan_config": lambda self, plan: {"rate_limit": {}}})
			managed = type("ManagedSite", (projection.SiteEmailPolicy, base), {})
			record = managed()
			record.get_plan_name = lambda plan: plan
			record.configuration = [
				SimpleNamespace(key="outbound_email_policy", value=json.dumps(policy)),
			]
			config = record.get_plan_config("example-plan")
			self.assertEqual(config["rate_limit"], {})
			site.db.get_value.assert_called_once_with("Site Plan", "example-plan", "ptr_outbound_email_daily")
			site.conf.update(config)
			sys.modules.pop(module, None)
			send = getattr(importlib.import_module(module), function)
			delivery = importlib.import_module("outbound_mail.delivery")
			with patch.object(delivery.smtplib, "SMTP") as smtp:
				with self.assertRaisesRegex(delivery.DeliveryDenied, "sender domain is not verified"):
					send(queue, account.email_id, "reader@example.test", message)
				smtp.assert_not_called()
				self.assertEqual(site.cache.values, {})
				site.conf["outbound_email_policy"]["verified_senders"].append(
					{
						"email": account.email_id,
						"smtp_server": account.smtp_server,
						**dict.fromkeys(delivery.DNS_CHECKS, True),
					}
				)
				smtp.return_value.__enter__.return_value.sendmail.return_value = {}
				send(queue, account.email_id, "reader@example.test", message)
				with self.assertRaisesRegex(delivery.DeliveryDenied, "quota is used up"):
					send(queue, account.email_id, "reader@example.test", message)
				smtp.assert_called_once()

				record.configuration[0].value = json.dumps(site.conf["outbound_email_policy"])
				site.conf.update(record.get_plan_config("new-plan"))
				with self.assertRaisesRegex(delivery.DeliveryDenied, "quota is used up"):
					send(queue, account.email_id, "reader@example.test", message)
				smtp.assert_called_once()

				site.db.get_value.return_value = None
				site.conf.update(record.get_plan_config("zero-plan"))
				self.assertEqual(site.conf["outbound_email_policy"]["quota"]["limit"], 0)
				with self.assertRaises(delivery.DeliveryDenied):
					send(queue, account.email_id, "reader@example.test", message)
				smtp.assert_called_once()
