# SPDX-License-Identifier: MIT
"""Bench-free framework and library stand-ins for CC-P301 localized gateway tests."""

from __future__ import annotations

import importlib.util
import sys
import types
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = PACKAGE_ROOT.parent
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
FIXED_NOW = datetime(2026, 12, 26, 12, 0, 0)


def _stand_in_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	vars(created).update(attributes)
	return created


class _PermissionError(Exception):
	http_status_code = 403


class _DoesNotExistError(Exception):
	pass


class _ValidationError(Exception):
	pass


class _RedisError(Exception):
	pass


class _LockError(_RedisError):
	pass


class _CastColumn:
	def __init__(self, field_name: str):
		self.field_name = field_name

	def as_(self, alias: str) -> str:
		return alias or self.field_name


class _TableRef:
	def __init__(self, doctype_name: str):
		self.doctype_name = doctype_name
		self.name = "name"

	def __getitem__(self, field_name: str) -> str:
		return field_name


class _StandInDocument:
	def __init__(self, fields: dict | None = None):
		if fields:
			for field_name, field_value in fields.items():
				setattr(self, field_name, field_value)

	def get_doc_before_save(self):
		return getattr(self, "_before_save", None)


def _install_stand_ins_if_needed() -> None:
	if REAL_FRAPPE:
		return

	whitelisted_functions: list = []

	def translate(message: str, context: str | None = None, **kwargs) -> str:
		del context, kwargs
		return message

	def throw(message: str, exc=_ValidationError, **kwargs):
		del kwargs
		if isinstance(exc, type) and issubclass(exc, BaseException):
			raise exc(message)
		raise _ValidationError(message)

	def whitelist(methods=None, **kwargs):
		del methods, kwargs

		def decorator(function):
			whitelisted_functions.append(function)
			return function

		return decorator

	local_state = SimpleNamespace(
		site="cc-p301.test",
		site_path="sites/cc-p301.test",
		conf={},
		request=None,
		response=SimpleNamespace(http_status_code=200),
		flags=SimpleNamespace(mute_messages=False),
	)
	frappe_module = _stand_in_module(
		"frappe",
		_=translate,
		throw=throw,
		whitelist=whitelist,
		whitelisted=whitelisted_functions,
		only_for=lambda roles: None,
		has_permission=lambda *args, **kwargs: True,
		PermissionError=_PermissionError,
		DoesNotExistError=_DoesNotExistError,
		ValidationError=_ValidationError,
		local=local_state,
		conf={},
		session=SimpleNamespace(user="Guest", sid="Guest"),
		db=SimpleNamespace(),
		cache=SimpleNamespace(),
		qb=SimpleNamespace(DocType=_TableRef),
		get_roles=lambda user=None: [],
		get_request_header=lambda header_name, default=None: default,
		get_doc=lambda *args, **kwargs: None,
		get_all=lambda *args, **kwargs: [],
		_dict=lambda *args, **kwargs: SimpleNamespace(**dict(*args, **kwargs)),
	)
	frappe_utils = _stand_in_module(
		"frappe.utils",
		cint=lambda raw=0: int(raw or 0),
		now_datetime=lambda: FIXED_NOW,
		now=lambda: FIXED_NOW.isoformat(),
		add_to_date=lambda moment, **kwargs: moment,
		add_days=lambda moment, days: moment,
		get_url=lambda path="": f"https://cc-p301.test{path}",
	)
	frappe_password = _stand_in_module(
		"frappe.utils.password",
		get_decrypted_password=lambda *args, **kwargs: "",
		set_encrypted_password=lambda *args, **kwargs: None,
		remove_encrypted_password=lambda *args, **kwargs: None,
	)
	frappe_model = _stand_in_module(
		"frappe.model",
		get_permitted_fields=lambda *args, **kwargs: [],
	)
	frappe_document = _stand_in_module("frappe.model.document", Document=_StandInDocument)
	frappe_doctype = _stand_in_module("frappe.core.doctype")
	frappe_rate_limiter = _stand_in_module(
		"frappe.rate_limiter",
		rate_limit=lambda *args, **kwargs: lambda function: function,
	)
	frappe_module.utils = frappe_utils
	frappe_module.model = frappe_model
	frappe_module.__path__ = []
	frappe_utils.__path__ = []
	frappe_model.__path__ = []

	api_pkg = _stand_in_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE_ROOT / "api")]

	sys.modules.setdefault("platform_core.api", api_pkg)
	sys.modules.setdefault("frappe", frappe_module)
	sys.modules.setdefault("frappe.rate_limiter", frappe_rate_limiter)
	sys.modules.setdefault("frappe.utils", frappe_utils)
	sys.modules.setdefault("frappe.utils.password", frappe_password)
	sys.modules.setdefault("frappe.model", frappe_model)
	sys.modules.setdefault("frappe.model.document", frappe_document)
	sys.modules.setdefault("frappe.core", _stand_in_module("frappe.core", doctype=frappe_doctype))
	sys.modules.setdefault("frappe.core.doctype", frappe_doctype)

	if "werkzeug" not in sys.modules and importlib.util.find_spec("werkzeug") is None:
		werkzeug_wrappers = _stand_in_module("werkzeug.wrappers", Response=object)
		werkzeug_root = _stand_in_module("werkzeug", wrappers=werkzeug_wrappers)
		werkzeug_root.__path__ = []
		sys.modules["werkzeug"] = werkzeug_root
		sys.modules["werkzeug.wrappers"] = werkzeug_wrappers

	if "redis" not in sys.modules and importlib.util.find_spec("redis") is None:
		redis_exceptions = _stand_in_module(
			"redis.exceptions",
			RedisError=_RedisError,
			LockError=_LockError,
			ConnectionError=_RedisError,
			ReadOnlyError=_RedisError,
		)
		sys.modules["redis"] = _stand_in_module("redis", exceptions=redis_exceptions)
		sys.modules["redis.exceptions"] = redis_exceptions

	if "pypika" not in sys.modules and importlib.util.find_spec("pypika") is None:
		pypika_functions = _stand_in_module(
			"pypika.functions",
			Cast=lambda column, target_type: _CastColumn(str(column)),
		)
		sys.modules["pypika"] = _stand_in_module("pypika", functions=pypika_functions)
		sys.modules["pypika.functions"] = pypika_functions

	if "pypdf" not in sys.modules and importlib.util.find_spec("pypdf") is None:
		sys.modules["pypdf"] = _stand_in_module("pypdf", PdfReader=object, PdfWriter=object)

	if "urllib3" not in sys.modules and importlib.util.find_spec("urllib3") is None:
		urllib3_connection = _stand_in_module(
			"urllib3.connection",
			HTTPConnection=object,
			HTTPSConnection=object,
		)
		urllib3_pool = _stand_in_module(
			"urllib3.connectionpool",
			HTTPConnectionPool=object,
			HTTPSConnectionPool=object,
		)
		urllib3_exceptions = _stand_in_module(
			"urllib3.exceptions",
			HTTPError=OSError,
			ConnectTimeoutError=TimeoutError,
			MaxRetryError=OSError,
			NewConnectionError=OSError,
			ReadTimeoutError=TimeoutError,
		)
		urllib3_root = _stand_in_module(
			"urllib3",
			connection=urllib3_connection,
			connectionpool=urllib3_pool,
			exceptions=urllib3_exceptions,
		)
		urllib3_root.__path__ = []
		sys.modules["urllib3"] = urllib3_root
		sys.modules["urllib3.connection"] = urllib3_connection
		sys.modules["urllib3.connectionpool"] = urllib3_pool
		sys.modules["urllib3.exceptions"] = urllib3_exceptions

	if "requests" not in sys.modules and importlib.util.find_spec("requests") is None:
		requests_adapters = _stand_in_module("requests.adapters", HTTPAdapter=object)
		requests_exceptions = _stand_in_module(
			"requests.exceptions",
			InvalidURL=ValueError,
			InvalidHeader=ValueError,
			RequestException=OSError,
		)

		class _StandInRequestsSession:
			def __init__(self):
				self.headers = {}

			def __enter__(self):
				return self

			def __exit__(self, *exc):
				return False

			def request(self, *args, **kwargs):
				return None

			def post(self, *args, **kwargs):
				return None

			def mount(self, *args, **kwargs):
				return None

		requests_root = _stand_in_module(
			"requests",
			Session=_StandInRequestsSession,
			adapters=requests_adapters,
			exceptions=requests_exceptions,
			RequestException=OSError,
			ConnectionError=ConnectionError,
			ConnectTimeout=TimeoutError,
			ReadTimeout=TimeoutError,
			Timeout=TimeoutError,
		)
		requests_root.__path__ = []
		sys.modules["requests"] = requests_root
		sys.modules["requests.adapters"] = requests_adapters
		sys.modules["requests.exceptions"] = requests_exceptions


_install_stand_ins_if_needed()
