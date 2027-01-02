"""An in-memory ``frappe`` and a fake iyzico server for the iyzico notification tests (AJA-1753).

The tests need no Frappe install and never reach iyzico. Records live in
``{doctype: {name: {field: value}}}``. ``commit`` keeps a copy of the records and ``rollback``
returns to that copy, so a failed transition leaves no half write. Callbacks added with
``frappe.db.after_commit.add`` run only on ``commit``.

``enqueue`` keeps a background job. A job with ``enqueue_after_commit`` joins ``jobs`` only on
``commit``, as in Frappe, so a rolled back transaction queues nothing.

``sendmail`` writes an "Email Queue" record, as Frappe does. ``mails`` lists only the committed
queue records, so a mail queued after the commit is not counted.
"""

import copy
import importlib
import importlib.util
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 30, 14, 0, 0)
# CC-P214: made-up addresses and versions of the texts a payment needs. The texts are not real.
TERMS_CONF = {
	"press_distance_sales_contract_url": "https://texts.example.test/mesafeli-satis/",
	"press_distance_sales_contract_version": "2026-12-01",
	"press_preliminary_information_url": "https://texts.example.test/on-bilgilendirme/",
	"press_preliminary_information_version": "2026-12-02",
	"press_privacy_notice_url": "https://texts.example.test/aydinlatma/",
	"press_privacy_notice_version": "2026-12-03",
}
# Unique indexes the real DocTypes declare. The name is always unique.
UNIQUE_INDEXES = {
	"PTR Iyzico Payment Record": (("team", "idempotency_key"), ("token",)),
	"PTR Iyzico Stored Card": (("card_token",),),
	"PTR Subscription Period": (("payment_record",), ("payment_id",)),
}


def add_months(day, months):
	"""Like ``frappe.utils.add_months``: the same day number, or the last day of a short month."""
	month_index = day.month - 1 + months
	year, month = day.year + month_index // 12, month_index % 12 + 1
	for last in (31, 30, 29, 28):
		try:
			return day.replace(year=year, month=month, day=min(day.day, last))
		except ValueError:
			continue
	raise AssertionError("no valid day")


class Rejected(Exception):
	pass


class FakeValidationError(Exception):
	pass


class FakeDuplicateEntryError(Exception):
	pass


class FakeDoesNotExistError(Exception):
	pass


class Document(SimpleNamespace):
	def __init__(self, store, values):
		super().__init__(**values)
		self._store = store

	def get(self, field, default=None):
		return getattr(self, field, default)

	def _values(self):
		return {key: field for key, field in vars(self).items() if not key.startswith("_")}

	def insert(self, ignore_permissions=False):
		self._store.insert(self)
		return self

	def db_insert(self):
		self._store.insert(self)
		return self

	def save(self, ignore_permissions=False):
		self._store.records[self.doctype][self.name] = self._values()
		return self

	def allocate_credit_amount(self, amount, source, remark=None):
		self._store.allocate_credit(self.name, amount, source, remark)


class FakeRequest:
	def __init__(self, body=b"", headers=None):
		self.body, self.headers = body, dict(headers or {})

	def get_data(self, *args, **kwargs):
		return self.body


class AfterCommit:
	def __init__(self):
		self.callbacks = []

	def add(self, callback):
		self.callbacks.append(callback)


class FakeFrappe:
	"""Holds the records and builds a ``frappe`` module that reads and writes them."""

	def __init__(self, conf):
		self.records = {
			"Team": {
				"team-a": {"user": "owner@example.test", "billing_address": "address-a", "country": "Türkiye"}
			},
			"Address": {"address-a": {"country": "Türkiye"}},
		}
		self.committed = copy.deepcopy(self.records)
		# CC-P214: a payment needs the contract texts. A test may replace or remove them.
		self.conf = {**TERMS_CONF, **conf}
		self.after_commit = AfterCommit()
		self.errors = []
		# Background jobs as (method, keyword arguments). The test runs them itself.
		self.jobs = []
		self.counter = 0
		# A test sets this to hide one lookup and so simulate a second tab that inserts first.
		self.hide_next_lookup = False
		# The body and headers of the HTTP request that the endpoint reads.
		self.request = FakeRequest()
		# Roles of the signed-in user. ``only_for`` refuses a user without the role.
		self.roles = set()

	@property
	def mails(self):
		return list(self.committed.get("Email Queue", {}).values())

	def _matches(self, name, row, filters):
		for field, expected in (filters or {}).items():
			actual = name if field == "name" else row.get(field)
			if isinstance(expected, (list, tuple)):
				operator, operand = expected
				if operator == "is" and operand == "not set":
					if actual not in (None, ""):
						return False
				elif operator == "is" and operand == "set":
					if actual in (None, ""):
						return False
				elif operator == "in":
					if actual not in operand:
						return False
				elif operator == "<":
					if actual is None or not actual < operand:
						return False
				elif operator == "<=":
					if actual is None or not actual <= operand:
						return False
				elif operator == ">=":
					if actual is None or not actual >= operand:
						return False
				else:
					raise AssertionError(f"filter operator {operator} is not faked")
			elif actual != expected:
				return False
		return True

	def get_all(self, doctype, filters=None, pluck=None, **_kwargs):
		if self.hide_next_lookup:
			self.hide_next_lookup = False
			return []
		rows = self.records.get(doctype, {})
		names = sorted(name for name, row in rows.items() if self._matches(name, row, filters))
		if pluck == "name":
			return names
		if pluck:
			return [rows[name].get(pluck) for name in names]
		return [{"name": name, **rows[name]} for name in names]

	def get_doc(self, doctype_or_values, name=None, for_update=False):
		if isinstance(doctype_or_values, dict):
			return Document(self, dict(doctype_or_values))
		if name not in self.records.get(doctype_or_values, {}):
			raise FakeDoesNotExistError(f"{doctype_or_values} {name}")
		row = copy.deepcopy(self.records[doctype_or_values][name])
		return Document(self, {**row, "doctype": doctype_or_values, "name": name})

	def insert(self, document):
		values = document._values()
		doctype = values["doctype"]
		if not values.get("name"):
			self.counter += 1
			values["name"] = document.name = f"conv-{self.counter:04d}"
		# Frappe stamps a new row with the time of the insert.
		values.setdefault("creation", NOW)
		rows = self.records.setdefault(doctype, {})
		if values["name"] in rows:
			raise FakeDuplicateEntryError(values["name"])
		for fields in UNIQUE_INDEXES.get(doctype, ()):
			key = tuple(values.get(field) for field in fields)
			if None in key:
				continue
			if any(tuple(row.get(field) for field in fields) == key for row in rows.values()):
				raise FakeDuplicateEntryError(fields)
		rows[values["name"]] = values

	def allocate_credit(self, team, amount, source, remark):
		self.counter += 1
		self.records.setdefault("Balance Transaction", {})[f"bt-{self.counter:04d}"] = {
			"team": team,
			"amount": amount,
			"source": source,
			"remark": remark,
		}

	def get_value(self, doctype, filters, field, as_dict=False, for_update=False):
		rows = self.records.get(doctype, {})
		if isinstance(filters, str):
			matched_name = filters if filters in rows else None
			row = rows.get(filters)
		else:
			found = [(name, row) for name, row in rows.items() if self._matches(name, row, filters)]
			matched_name, row = found[0] if found else (None, None)
		if row is None:
			return None
		if isinstance(field, (list, tuple)):
			picked = {key: (matched_name if key == "name" else row.get(key)) for key in field}
			return picked if as_dict else tuple(picked[key] for key in field)
		picked_value = matched_name if field == "name" else row.get(field)
		return {field: picked_value} if as_dict else picked_value

	def count(self, doctype, filters=None):
		rows = self.records.get(doctype, {})
		return sum(1 for name, row in rows.items() if self._matches(name, row, filters))

	def delete_doc(self, doctype, name, ignore_permissions=False, delete_permanently=False):
		rows = self.records.get(doctype, {})
		if name not in rows:
			raise FakeDoesNotExistError(f"{doctype} {name}")
		del rows[name]

	def set_value(self, doctype, name, field, new_value=None, update_modified=True):
		"""Like Frappe: a dict ``name`` is the filter of one UPDATE statement, a dict ``field`` sets
		several fields."""
		values = field if isinstance(field, dict) else {field: new_value}
		rows = self.records.get(doctype, {})
		if isinstance(name, dict):
			names = [key for key, row in rows.items() if self._matches(key, row, name)]
		else:
			names = [name]
		for key in names:
			rows[key].update(values)

	def commit(self):
		self.committed = copy.deepcopy(self.records)
		callbacks, self.after_commit.callbacks = self.after_commit.callbacks, []
		for callback in callbacks:
			callback()

	def rollback(self):
		self.records = copy.deepcopy(self.committed)
		self.after_commit.callbacks = []

	def sendmail(self, recipients=None, subject=None, message=None, **_kwargs):
		self.counter += 1
		self.records.setdefault("Email Queue", {})[f"mail-{self.counter:04d}"] = {
			"recipients": list(recipients or []),
			"subject": subject,
		}

	def enqueue(self, method, enqueue_after_commit=False, **kwargs):
		job = (method, kwargs)
		if enqueue_after_commit:
			self.after_commit.add(lambda: self.jobs.append(job))
		else:
			self.jobs.append(job)

	def log_error(self, title=None, message=None, **fields):
		self.errors.append(title)
		# Frappe keeps the title in "method" and the message in "error".
		rows = self.records.setdefault("Error Log", {})
		rows[f"err-{len(rows) + 1:04d}"] = {"method": title, "error": message, **fields}

	def only_for(self, roles, message=False):
		roles = {roles} if isinstance(roles, str) else set(roles)
		if not roles & self.roles:
			raise PermissionError("not allowed")

	def throw(self, message, exc=None, *args, **kwargs):
		raise (exc or Rejected)(message)

	def module(self):
		frappe = ModuleType("frappe")
		frappe._ = lambda message, *args, **kwargs: message
		frappe.throw = self.throw
		frappe.only_for = self.only_for
		frappe.get_all = self.get_all
		frappe.get_doc = self.get_doc
		frappe.delete_doc = self.delete_doc
		frappe.get_conf = lambda: SimpleNamespace(**self.conf)
		frappe.conf = SimpleNamespace(**self.conf)
		frappe.sendmail = self.sendmail
		frappe.enqueue = self.enqueue
		frappe.log_error = self.log_error
		frappe.whitelist = lambda **_options: lambda function: function
		frappe.request = self.request
		frappe.get_request_header = lambda name, default=None: self.request.headers.get(name, default)
		# CC-P214: Frappe sets the address of every web request. The tests use a documentation address.
		frappe.local = SimpleNamespace(response={}, request_ip="192.0.2.10")
		rate_limiter = ModuleType("frappe.rate_limiter")
		rate_limiter.rate_limit = lambda **_options: lambda function: function
		frappe.rate_limiter = rate_limiter
		frappe.db = SimpleNamespace(
			exists=lambda doctype, name: name in self.records.get(doctype, {}),
			count=self.count,
			get_value=self.get_value,
			set_value=self.set_value,
			commit=self.commit,
			rollback=self.rollback,
			after_commit=self.after_commit,
		)
		frappe.utils = SimpleNamespace(
			now_datetime=lambda: NOW,
			getdate=lambda day=None: day if isinstance(day, date) else NOW.date(),
			add_months=add_months,
			add_days=lambda day, days: day + timedelta(days=days),
		)
		frappe.ValidationError = FakeValidationError
		frappe.PermissionError = PermissionError
		frappe.DuplicateEntryError = FakeDuplicateEntryError
		frappe.DoesNotExistError = FakeDoesNotExistError
		return frappe


class FakeTimeout(Exception):
	pass


class FakeResponse:
	def __init__(self, payload, status_code=200):
		self.payload, self.status_code = payload, status_code

	def json(self):
		return self.payload


class FakeIyzico:
	"""A fake iyzico API. It serves ``requests.post`` and keeps its own payment state.

	``lose_next_initialize`` makes iyzico create the form and then lose the answer, the way a
	timeout after the server accepted the request looks to the caller.
	"""

	RequestException = FakeTimeout
	INITIALIZE = "/payment/iyzipos/checkoutform/initialize/auth/ecom"
	RETRIEVE = "/payment/iyzipos/checkoutform/auth/ecom/detail"
	CARD_STORAGE = "/cardstorage/card"
	# CC-P207: a payment from a stored card, without a form.
	CHARGE = "/payment/auth"

	def __init__(self, base_url):
		self.base_url = base_url
		self.forms = {}
		self.stored_cards = {}
		self.calls = []
		self.delete_calls = []
		self.lose_next_initialize = False
		self.retrieve_down = False
		self.delete_down = False
		self.save_card = True
		self.payment_status = "SUCCESS"
		# paymentId per form token. A form without an entry is paid as "pay-1".
		self.payment_ids = {}
		self.counter = 0
		# A test sets this to run code while iyzico works on a form request, like a second tab.
		self.during_initialize = None
		# CC-P207: True makes the bank decline the next stored card charges.
		self.decline_charge = False
		self.charges = []

	def post(self, url, headers=None, **options):
		path = url.removeprefix(self.base_url)
		body = json.loads(options["data"])
		self.calls.append((path, body, headers or {}))
		if path == self.INITIALIZE:
			if self.during_initialize is not None:
				during, self.during_initialize = self.during_initialize, None
				during()
			self.counter += 1
			token = f"token-{self.counter}"
			register_card = body.get("registerCard") == 1
			card_user_key = body.get("cardUserKey") or f"card-user-{self.counter}"
			card_token = f"card-token-{self.counter}"
			self.forms[token] = {
				"conversationId": body["conversationId"],
				"paymentId": f"pay-{self.counter}",
				"basketId": body["basketId"],
				"paidPrice": body["paidPrice"],
				"currency": body["currency"],
				"itemIds": [line["id"] for line in body.get("basketItems", ())],
				"registerCard": register_card,
				"cardUserKey": card_user_key,
				"cardToken": card_token,
			}
			if self.lose_next_initialize:
				self.lose_next_initialize = False
				raise FakeTimeout("read timed out")
			return FakeResponse(
				{
					"status": "success",
					"conversationId": body["conversationId"],
					"token": token,
					"paymentPageUrl": f"https://sandbox-cpp.iyzipay.com?token={token}",
				}
			)
		if path == self.RETRIEVE:
			if self.retrieve_down:
				raise FakeTimeout("connect timed out")
			form = self.forms[body["token"]]
			card_fields = {}
			if self.payment_status == "SUCCESS" and form["registerCard"] and self.save_card:
				self.stored_cards[(form["cardUserKey"], form["cardToken"])] = True
				card_fields = {
					"cardUserKey": form["cardUserKey"],
					"cardToken": form["cardToken"],
				}
			return FakeResponse(
				{
					"status": "success",
					"paymentStatus": self.payment_status,
					"token": body["token"],
					"conversationId": form["conversationId"],
					"paymentId": self.payment_ids.get(body["token"], form["paymentId"]),
					"price": form["paidPrice"],
					"paidPrice": form["paidPrice"],
					"currency": form["currency"],
					"basketId": form["basketId"],
					"itemTransactions": [{"itemId": item_id} for item_id in form["itemIds"]],
					"iyziCommissionRateAmount": "2.50",
					"iyziCommissionFee": "0.25",
					**card_fields,
				}
			)
		if path == self.CHARGE:
			return self.charge(body)
		return FakeResponse({"status": "failure", "errorMessage": "unknown path"}, 404)

	def charge(self, body):
		card = body.get("paymentCard") or {}
		if (card.get("cardUserKey"), card.get("cardToken")) not in self.stored_cards:
			return FakeResponse({"status": "failure", "errorCode": "10012", "errorMessage": "card not found"})
		if self.decline_charge:
			return FakeResponse({"status": "failure", "errorCode": "10051", "errorMessage": "Insufficient funds"})
		self.counter += 1
		self.charges.append(body)
		return FakeResponse(
			{
				"status": "success",
				"conversationId": body["conversationId"],
				"paymentId": f"pay-{self.counter}",
				"price": body["price"],
				"paidPrice": body["paidPrice"],
				"currency": body["currency"],
				"basketId": body["basketId"],
				"iyziCommissionRateAmount": "2.50",
				"iyziCommissionFee": "0.25",
			}
		)

	def delete(self, url, headers=None, **options):
		path = url.removeprefix(self.base_url)
		body = json.loads(options["data"])
		self.calls.append((path, body, headers or {}))
		self.delete_calls.append((path, body, headers or {}))
		if path == self.CARD_STORAGE:
			if self.delete_down:
				raise FakeTimeout("connect timed out")
			card_pair = (body.get("cardUserKey"), body.get("cardToken"))
			if card_pair not in self.stored_cards:
				return FakeResponse({"status": "failure", "errorMessage": "card not found"})
			del self.stored_cards[card_pair]
			return FakeResponse(
				{
					"status": "success",
					"locale": body.get("locale", "en"),
					"conversationId": body.get("conversationId"),
				}
			)
		return FakeResponse({"status": "failure", "errorMessage": "unknown path"}, 404)

	def count(self, path):
		return sum(1 for called, _body, _headers in self.calls if called == path)


def load(test, fake, iyzico, *modules):
	"""Import press_tr modules against the fake ``frappe`` and the fake iyzico server."""
	frappe = fake.module()
	requests = ModuleType("requests")
	requests.post = iyzico.post
	requests.delete = iyzico.delete
	requests.RequestException = FakeTimeout
	for patcher in (
		patch.object(sys, "path", [str(APP_ROOT), *sys.path]),
		patch.dict(sys.modules, {"frappe": frappe, "frappe.rate_limiter": frappe.rate_limiter, "requests": requests}),
	):
		patcher.start()
		test.addCleanup(patcher.stop)
	# The package also holds module attributes. Keep each payment test on its own fake database.
	for name in ("press_tr", "press_tr.iyzico", "press_tr.entitlement", "press_tr.billing_address"):
		sys.modules.pop(name, None)
	# press_tr.api/__init__.py needs a real Frappe. The endpoint module does not use it.
	api = ModuleType("press_tr.api")
	api.__path__ = [str(APP_ROOT / "press_tr/api")]
	api.rate_limit_namespace = lambda _command: lambda function: function
	patcher = patch.dict(sys.modules, {"press_tr.api": api})
	patcher.start()
	test.addCleanup(patcher.stop)
	# CC-P214, CC-P290: press_tr.iyzico and payment_providers import press_tr.terms. A copy from another test holds another frappe.
	for name in (
		"press_tr.terms",
		"press_tr.iyzico",
		"press_tr.payment_providers",
		"press_tr.fake_payment_provider",
		*modules,
	):
		sys.modules.pop(name, None)
		# `from press_tr import terms` reads the package attribute first. A stale one wins.
		parent, _dot, child = name.rpartition(".")
		if parent in sys.modules and child in vars(sys.modules[parent]):
			delattr(sys.modules[parent], child)
	return [importlib.import_module(name) for name in modules]


def load_file(relative_path):
	"""Import one file of the app by path, without its package."""
	path = APP_ROOT / relative_path
	spec = importlib.util.spec_from_file_location(path.stem, path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module
