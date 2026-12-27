"""Static contract of the reseller records and endpoints (G-169, G-170, AJA-833).

Written before the code (D-2). The tests read files only, so they run without Frappe:
`python3 -I -m unittest discover -s apps/platform_core/platform_core/reseller/tests
-t apps/platform_core -p 'test_reseller_contract.py'`
"""

from __future__ import annotations

import ast
import json
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = APP_DIR.parents[2]
DOCTYPE_DIR = APP_DIR / "reseller" / "doctype"
API_FILE = APP_DIR / "api" / "reseller.py"
CONTRACT_FILE = BACKEND_DIR / "contracts" / "platform_core-reseller.openapi.yaml"

LINK = "PLT Reseller Customer Link"
REQUEST = "PLT Reseller Customer Request"
COMMISSION_RATE = "PLT Reseller Commission Rate"
COMMISSION_ENTRY = "PLT Reseller Commission Entry"
ALL_DOCTYPES = (LINK, REQUEST, COMMISSION_RATE, COMMISSION_ENTRY)
OPERATOR = "Platform Operator"
RESELLER_ROLES = ("Reseller Admin", "Reseller Assistant")
PANEL_ROLES = ("Tenant Admin", "Tenant Admin Assistant", *RESELLER_ROLES)
ENDPOINTS = (
	"list_customers",
	"customer_status",
	"request_customer",
	"approve_customer_request",
	"list_commissions",
	"set_commission_rate",
	"record_paid_invoice",
	"record_invoice_refund",
)
# The endpoints a reseller calls. A reseller is a Website User, so they must be allow-listed.
RESELLER_ENDPOINTS = ("list_customers", "customer_status", "request_customer", "list_commissions")
OPERATOR_ENDPOINTS = (
	"approve_customer_request",
	"set_commission_rate",
	"record_paid_invoice",
	"record_invoice_refund",
)
# Customer link and customer request records hold no price, discount or commission fields.
MONEY_WORDS = ("price", "discount", "commission", "rate", "amount", "fee")
SEED_RATE_FILE = APP_DIR / "reseller" / "commission_rates.json"


def doctype(name: str) -> dict:
	folder = name.lower().replace(" ", "_")
	path = DOCTYPE_DIR / folder / f"{folder}.json"
	if not path.exists():
		raise AssertionError(f"{path.relative_to(APP_DIR)} does not exist yet")
	return json.loads(path.read_text(encoding="utf-8"))


def hook_value(name: str):
	tree = ast.parse((APP_DIR / "hooks.py").read_text(encoding="utf-8"))
	value = None
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == name for target in node.targets
		):
			value = ast.literal_eval(node.value)
	return value


def whitelisted_functions() -> dict[str, list[str]]:
	"""Function name -> allowed HTTP methods of every `@frappe.whitelist` function in the API file."""
	if not API_FILE.exists():
		raise AssertionError("platform_core/api/reseller.py does not exist yet")
	found = {}
	for node in ast.parse(API_FILE.read_text(encoding="utf-8")).body:
		if not isinstance(node, ast.FunctionDef):
			continue
		for decorator in node.decorator_list:
			if isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == "frappe.whitelist":
				methods = next((kw.value for kw in decorator.keywords if kw.arg == "methods"), None)
				found[node.name] = ast.literal_eval(methods) if methods is not None else []
	return found


class TestResellerDoctypes(unittest.TestCase):
	def test_link_has_the_two_tenant_fields(self):
		fields = {row["fieldname"]: row for row in doctype(LINK)["fields"]}
		for name in ("reseller_tenant", "customer_tenant", "site_status"):
			self.assertIn(name, fields)
			self.assertEqual(fields[name].get("reqd"), 1, name)
		# One customer tenant belongs to one reseller only.
		self.assertEqual(fields["customer_tenant"].get("unique"), 1)

	def test_request_has_the_contact_fields_and_a_status(self):
		fields = {row["fieldname"]: row for row in doctype(REQUEST)["fields"]}
		for name in ("reseller_tenant", "customer_name", "contact_email", "status"):
			self.assertIn(name, fields)
		self.assertEqual(fields["status"]["options"].split("\n"), ["Pending", "Approved"])
		self.assertEqual(fields["status"].get("default"), "Pending")

	def test_only_the_platform_operator_writes_the_records(self):
		for name in ALL_DOCTYPES:
			permissions = doctype(name)["permissions"]
			roles = {row["role"] for row in permissions}
			self.assertIn(OPERATOR, roles, name)
			# Panel roles get no document permission. They use the endpoints only.
			self.assertFalse(roles & set(PANEL_ROLES), name)
			for row in permissions:
				self.assertIn(row["role"], (OPERATOR, "System Manager"), name)

	def test_every_field_has_a_description(self):
		for name in ALL_DOCTYPES:
			data = doctype(name)
			self.assertTrue(data.get("description"), name)
			self.assertEqual(data.get("module"), "Reseller")
			for field in data["fields"]:
				self.assertTrue(field.get("description"), (name, field["fieldname"]))

	def test_commission_rate_and_entry_doctypes_and_initial_seed_exist(self):
		rate_fields = {row["fieldname"]: row for row in doctype(COMMISSION_RATE)["fields"]}
		for name in ("effective_from", "commission_rate"):
			self.assertIn(name, rate_fields)
			self.assertEqual(rate_fields[name].get("reqd"), 1, name)
		entry_fields = {row["fieldname"]: row for row in doctype(COMMISSION_ENTRY)["fields"]}
		for name in (
			"entry_key",
			"reseller_tenant",
			"customer_tenant",
			"invoice_number",
			"entry_type",
			"currency",
			"net_amount",
			"commission_rate",
			"commission_amount",
			"occurred_on",
		):
			self.assertIn(name, entry_fields)
			self.assertEqual(entry_fields[name].get("read_only"), 1, name)
		self.assertTrue(SEED_RATE_FILE.is_file(), "reseller/commission_rates.json does not exist yet")
		seeds = json.loads(SEED_RATE_FILE.read_text(encoding="utf-8"))
		self.assertEqual(len(seeds), 1)
		self.assertEqual(seeds[0].get("effective_from"), "2026-12-26")
		self.assertEqual(seeds[0].get("commission_rate"), "20.00")

	def test_no_money_field(self):
		for name in (LINK, REQUEST):
			for field in doctype(name)["fields"]:
				for word in MONEY_WORDS:
					self.assertNotIn(word, field["fieldname"], (name, field["fieldname"]))

	def test_the_module_is_registered(self):
		modules = (APP_DIR / "modules.txt").read_text(encoding="utf-8").split()
		self.assertIn("Reseller", modules)


class TestResellerEndpoints(unittest.TestCase):
	def test_the_four_endpoints_exist_with_their_methods(self):
		functions = whitelisted_functions()
		self.assertEqual(set(functions), set(ENDPOINTS))
		self.assertEqual(functions["list_customers"], ["GET"])
		self.assertEqual(functions["customer_status"], ["GET"])
		self.assertEqual(functions["request_customer"], ["POST"])
		self.assertEqual(functions["approve_customer_request"], ["POST"])
		self.assertEqual(functions["list_commissions"], ["GET"])
		self.assertEqual(functions["set_commission_rate"], ["POST"])
		self.assertEqual(functions["record_paid_invoice"], ["POST"])
		self.assertEqual(functions["record_invoice_refund"], ["POST"])

	def test_reseller_endpoints_are_on_the_website_user_list(self):
		allowed = hook_value("website_user_allowed_methods")
		for name in RESELLER_ENDPOINTS:
			self.assertIn(f"platform_core.api.reseller.{name}", allowed)
		# The operator works in Desk. Operator endpoints stay off the Website User list.
		for name in OPERATOR_ENDPOINTS:
			self.assertNotIn(f"platform_core.api.reseller.{name}", allowed)

	def test_platform_operator_is_a_desk_role_of_the_setup_step(self):
		# AJA-899: the role is not a fixture. The setup step opens it only when it is missing.
		roles = json.loads((APP_DIR / "setup" / "role.json").read_text(encoding="utf-8"))
		record = next((row for row in roles if row.get("name") == OPERATOR), None)
		self.assertIsNotNone(record, "setup/role.json has no Platform Operator role")
		self.assertEqual(record.get("desk_access"), 1)
		for entry in hook_value("fixtures"):
			if isinstance(entry, dict) and entry.get("dt") == "Role":
				self.assertNotIn(OPERATOR, json.dumps(entry.get("filters")))
		fixture = APP_DIR / "fixtures" / "role.json"
		if fixture.exists():
			names = {row.get("name") for row in json.loads(fixture.read_text(encoding="utf-8"))}
			self.assertNotIn(OPERATOR, names)
		# No panel profile holds the operator role.
		profiles = json.loads((APP_DIR / "setup" / "role_profile.json").read_text(encoding="utf-8"))
		for profile in profiles:
			self.assertNotIn(OPERATOR, {row.get("role") for row in profile.get("roles", [])})

	def test_the_contract_names_every_endpoint(self):
		self.assertTrue(CONTRACT_FILE.exists(), "the reseller OpenAPI contract does not exist yet")
		text = CONTRACT_FILE.read_text(encoding="utf-8")
		for name in ENDPOINTS:
			self.assertIn(f"/platform_core.api.reseller.{name}:", text)


if __name__ == "__main__":
	unittest.main()
