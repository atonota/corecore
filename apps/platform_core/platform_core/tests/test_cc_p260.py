# SPDX-License-Identifier: MIT
"""CC-P260: future wall times are recalculated when a time zone rule changes.

Expected behaviour comes from task CC-P260 (GILT list, time zone engine and TZDB reconciliation):

- CC-P260-A: a weekly Monday 09:00 Europe/London meeting crosses a daylight saving change. The wall
  time stays 09:00 and the UTC instant moves by one hour.
- CC-P260-B: a stand-in TZDB changes the rule of one time zone. The recalculation runs in preview
  mode. The changed events are listed and no record is written.
- CC-P260-C: the recalculation runs in apply mode. Only the UTC instant of the changed events is
  updated.
- CC-P260-D: the bootstrap is read. The response carries the TZDB version of the server.

Each test builds its own `CCP260Sandbox`: one cc-p260 trial site with its own synthetic events and
users. The events go through the product entry points: the HTTP endpoints `platform_core.api.wall_clock`
and `platform_core.api.shell`, the bench command and the SDK model.
Only the Frappe framework boundary and the TZDB source are stood in. All data is synthetic.
"""

import importlib
import importlib.util
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
EVENT_DOCTYPE = "PLT Wall Clock Event"
# Fixed "now" of the trial site. Events before it are in the past.
SITE_NOW = datetime(2027, 6, 1, 12, 0, tzinfo=UTC)


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _decorator(*_args, **_kwargs):
	return lambda function: function


class StandInValidationError(Exception):
	pass


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in only the framework boundary when no Frappe bench is installed."""
	frappe_utils = _module("frappe.utils", cint=int, get_system_timezone=lambda: "UTC")
	frappe_mod = _module(
		"frappe",
		whitelist=_decorator,
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=StandInValidationError,
		utils=frappe_utils,
	)
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_mod,
		"frappe.utils": frappe_utils,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_decorator),
		"frappe.desk": _module("frappe.desk"),
		"frappe.desk.desktop": _module("frappe.desk.desktop", get_workspaces=None),
		"frappe.desk.doctype": _module("frappe.desk.doctype"),
		"frappe.desk.doctype.sidebar": _module("frappe.desk.doctype.sidebar"),
		"frappe.desk.doctype.sidebar.sidebar": _module(
			"frappe.desk.doctype.sidebar.sidebar",
			SidebarContext=object,
			get_navigable_modules=None,
			resolve_sidebar=None,
		),
		"frappe.desk.utils": _module("frappe.desk.utils", is_item_allowed=None),
		"frappe.locale": _module(
			"frappe.locale",
			get_date_format=None,
			get_first_day_of_the_week=None,
			get_time_format=None,
		),
		"frappe.translate": _module("frappe.translate", get_all_languages=None),
		"werkzeug": _module("werkzeug"),
		"werkzeug.wrappers": _module("werkzeug.wrappers", Response=object),
		"redis": _module("redis"),
		"redis.exceptions": _module("redis.exceptions", ConnectionError=OSError, TimeoutError=TimeoutError),
		"pydantic": _module(
			"pydantic", BaseModel=object, ConfigDict=dict, Field=_decorator, ValidationError=ValueError
		),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _module(
			"platform_core.shell.http", conditional_response=None, require_session=None
		),
		"platform_core.shell.request_policy": _module(
			"platform_core.shell.request_policy", BootstrapQuery=object, validate_query=None
		),
		"platform_core.shell.cache": _module(
			"platform_core.shell.cache",
			BOOTSTRAP_KEY_PREFIX="bootstrap:",
			bootstrap_generation=None,
			initialize_bootstrap_generation=None,
			permission_version=None,
		),
		"platform_core.shell.branding": _module("platform_core.shell.branding", site_branding=None),
	}


NAMES = (
	"platform_core.api.shell",
	"platform_core.shell.bootstrap",
	"platform_core.shell.session_locale",
	"platform_core.market_gate",
	"platform_core.api.wall_clock",
	"platform_core.wall_clock_events",
	"platform_core.sdk.wall_clock",
	"platform_core.time_values",
	"platform_core.tests.test_shell_contract",
)


def _load():
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in NAMES]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in NAMES]


(
	shell_api,
	bootstrap,
	session_locale,
	market_gate,
	wall_clock_api,
	wall_clock_events,
	wall_clock,
	time_values,
	shell_contract,
) = _load()
WallClockEvent = wall_clock.WallClockEvent


class StandInTzdb:
	"""A TZDB release whose rules differ from the system copy for some time zones."""

	def __init__(self, release: str, changed_rules: dict | None = None):
		self.release = release
		self.changed_rules = changed_rules or {}

	def version(self):
		return self.release

	def zone(self, name):
		return self.changed_rules.get(name) or ZoneInfo(name)


# The stand-in release moves Europe/Istanbul from +03:00 to +04:00. London keeps its rules.
CHANGED_TZDB = StandInTzdb("2099z", {"Europe/Istanbul": timezone(timedelta(hours=4))})


class Settings(dict):
	def __getattr__(self, key):
		return self.get(key)


class SiteCache:
	def __init__(self):
		self.values = {}

	def get_value(self, key, user=None, expires=False):
		return self.values.get((user, key))

	def set_value(self, key, cached_payload, user=None, expires_in_sec=None):
		self.values[(user, key)] = cached_payload

	def delete_value(self, key, user=None):
		self.values.pop((user, key), None)


class SiteDatabase:
	"""Rows of `PLT Wall Clock Event` and the User rows of one synthetic site."""

	def __init__(self, user: str, events: dict[str, dict]):
		self.users = {user: {"language": "en-GB", "time_zone": "UTC"}}
		self.events = {name: {"name": name, **row} for name, row in events.items()}
		self.writes = []
		self.locks = []
		# Runs just before a row is locked. A test uses it to stand in for a user's edit.
		self.before_lock = lambda _name: None

	def get_default(self, key, parent="__default"):
		return None

	def get_value(self, doctype, name, field, as_dict=False, for_update=False):
		if doctype == "User":
			return self.users.get(name, {}).get(field)
		if doctype == EVENT_DOCTYPE and as_dict and for_update:
			self.before_lock(name)
			self.locks.append(name)
			row = self.events.get(name)
			return None if row is None else {key: row.get(key) for key in field}
		return None

	def get_single_value(self, doctype, field):
		return None

	def set_value(self, doctype, name, field, stored_text, update_modified=True):
		if doctype != EVENT_DOCTYPE or name not in self.events:
			raise AssertionError((doctype, name))
		self.writes.append((name, field, stored_text))
		self.events[name][field] = stored_text

	def get_all(self, doctype, filters=None, fields=None, order_by=None, limit_page_length=None):
		if doctype != EVENT_DOCTYPE:
			raise AssertionError(doctype)
		rows = list(self.events.values())
		for field, (operator, bound) in (filters or {}).items():
			if operator != ">=":
				raise AssertionError(operator)
			rows = [row for row in rows if row[field] >= bound]
		rows.sort(key=lambda row: (row["at_utc"], row["name"]))
		return [{key: row.get(key) for key in fields} for row in rows]


def _row(wall_time, time_zone, at_utc, repeat="", fold=""):
	"""A stored row as Frappe returns it: both times are text fields."""
	return {
		"wall_time": wall_time.isoformat(),
		"time_zone": time_zone,
		"at_utc": at_utc.replace(tzinfo=UTC).isoformat(),
		"repeat": repeat,
		"fold": fold,
	}


def _istanbul_and_london_site(site, user, roles=("System Manager",)):
	"""Two future events and one past event, stored under today's system TZDB rules."""
	return CCP260Sandbox(
		site,
		user,
		{
			# 10:00 in Istanbul is 07:00 UTC under today's +03:00 rule.
			"WCE-ISTANBUL-FUTURE": _row(
				datetime(2027, 9, 6, 10, 0), "Europe/Istanbul", datetime(2027, 9, 6, 7, 0), "Weekly"
			),
			# 09:00 in London in summer is 08:00 UTC.
			"WCE-LONDON-FUTURE": _row(
				datetime(2027, 9, 6, 9, 0), "Europe/London", datetime(2027, 9, 6, 8, 0), "Weekly"
			),
			# Before the site's now: it is not a future event.
			"WCE-ISTANBUL-PAST": _row(
				datetime(2027, 1, 4, 10, 0), "Europe/Istanbul", datetime(2027, 1, 4, 7, 0)
			),
		},
		roles=roles,
	)


class CCP260Sandbox:
	"""One isolated cc-p260 trial site with one synthetic user."""

	def __init__(self, site: str, user: str, events: dict[str, dict], roles=("System Manager",)):
		self.site = site
		self.user = user
		self.roles = list(roles)
		self.db = SiteDatabase(user, events)
		self.frappe = SimpleNamespace(
			session=SimpleNamespace(user=user),
			local=SimpleNamespace(lang="en", site=site, response={}),
			conf=Settings(developer_mode=0),
			db=self.db,
			cache=SiteCache(),
			form_dict={},
			PermissionError=PermissionError,
			ValidationError=StandInValidationError,
			_=lambda text, context=None: text,
			throw=self._throw,
			only_for=self._only_for,
			has_permission=lambda doctype, ptype="read", **_options: (
				doctype == EVENT_DOCTYPE and "System Manager" in self.roles
			),
			get_all=self.db.get_all,
			get_roles=lambda _user=None: list(self.roles),
			get_cached_value=lambda _doctype, _name, _field: None,
			get_cached_doc=lambda _doctype, name: SimpleNamespace(full_name="CC P260 Trial User"),
			get_installed_apps=lambda: ["frappe", "platform_core"],
			get_system_settings=lambda _key: None,
		)

	@staticmethod
	def _throw(message, error=StandInValidationError):
		raise error(message)

	def _only_for(self, roles, message=False):
		wanted = {roles} if isinstance(roles, str) else set(roles)
		if not wanted & set(self.roles):
			raise PermissionError("Not permitted")

	def _framework(self, stack: ExitStack, tzdb):
		framework_utils = _module("frappe.utils", cint=int, get_system_timezone=lambda: "UTC")
		stack.enter_context(patch.dict(sys.modules, {"frappe": self.frappe, "frappe.utils": framework_utils}))
		for module in (shell_api, bootstrap, session_locale, market_gate, wall_clock_events, wall_clock_api):
			stack.enter_context(patch.object(module, "frappe", self.frappe))
		for api in (shell_api, wall_clock_api):
			stack.enter_context(patch.object(api, "require_session", lambda: self.frappe.session.user))
		stack.enter_context(patch.object(wall_clock_events, "default_tzdb", lambda: tzdb))
		stack.enter_context(patch.object(wall_clock_events, "utc_now", lambda: SITE_NOW))
		stack.enter_context(patch.object(bootstrap, "default_tzdb", lambda: tzdb))

	def recalculate(self, apply, tzdb=CHANGED_TZDB) -> dict:
		"""Call the HTTP endpoint the way an administrator or an AI tool does."""
		with ExitStack() as stack:
			self._framework(stack, tzdb)
			entry = getattr(
				wall_clock_api.recalculate_wall_clock_events,
				"__wrapped__",
				wall_clock_api.recalculate_wall_clock_events,
			)
			return entry(apply=apply)

	def open_panel(self, tzdb) -> dict:
		"""Call the bootstrap endpoint the way the panel does when it opens."""
		context = SimpleNamespace(perm_ctx=SimpleNamespace(), workspaces={}, private_rows={}, bases=[])
		with ExitStack() as stack:
			self._framework(stack, tzdb)
			for name, stand_in in {
				"validate_query": lambda _query: None,
				"conditional_response": lambda payload, _user, _compact: payload,
			}.items():
				stack.enter_context(patch.object(shell_api, name, stand_in))
			for name, stand_in in {
				"bootstrap_generation": lambda _user: "generation-1",
				"initialize_bootstrap_generation": lambda _user: "generation-1",
				"permission_version": lambda: "permission-1",
				"get_workspaces": lambda: {"pages": []},
				"get_navigable_modules": lambda: [],
				"SidebarContext": SimpleNamespace(for_modules=lambda _modules, _user: context),
				"resolve_sidebar": lambda *_args: None,
				"get_all_languages": lambda with_language_name=False: [],
				"get_date_format": lambda _language: "dd-mm-yyyy",
				"get_time_format": lambda _language: "HH:mm:ss",
				"get_first_day_of_the_week": lambda _language: "Monday",
				"get_system_timezone": lambda: "UTC",
				"cint": int,
				"site_branding": lambda: {},
			}.items():
				stack.enter_context(patch.object(bootstrap, name, stand_in))
			entry = getattr(shell_api.get_bootstrap, "__wrapped__", shell_api.get_bootstrap)
			return entry()


class TestCCP260WeeklyMeetingKeepsItsWallTime(unittest.TestCase):
	def test_cc_p260_a_weekly_london_meeting_keeps_0900_across_daylight_saving_end(self):
		# Monday 25 October 2027 is in summer time. Summer time ends on Sunday 31 October 2027.
		meeting = WallClockEvent.schedule(datetime(2027, 10, 25, 9, 0), "Europe/London", repeat="weekly")
		following = meeting.next_occurrence()

		self.assertEqual(meeting.at, datetime(2027, 10, 25, 8, 0, tzinfo=UTC))
		self.assertEqual(following.wall_time, datetime(2027, 11, 1, 9, 0))
		self.assertEqual(following.time_zone, "Europe/London")
		self.assertEqual(following.at, datetime(2027, 11, 1, 9, 0, tzinfo=UTC))
		self.assertEqual(following.at - meeting.at, timedelta(days=7, hours=1))

	def test_weekly_london_meeting_keeps_0900_across_daylight_saving_start(self):
		# Summer time starts on Sunday 28 March 2027.
		meeting = WallClockEvent.schedule(datetime(2027, 3, 22, 9, 0), "Europe/London", repeat="weekly")
		following = meeting.next_occurrence()

		self.assertEqual(meeting.at, datetime(2027, 3, 22, 9, 0, tzinfo=UTC))
		self.assertEqual(following.wall_time, datetime(2027, 3, 29, 9, 0))
		self.assertEqual(following.at, datetime(2027, 3, 29, 8, 0, tzinfo=UTC))

	def test_each_occurrence_is_calculated_from_the_wall_time(self):
		meeting = WallClockEvent.schedule(datetime(2027, 10, 18, 9, 0), "Europe/London", repeat="weekly")
		shown = [event.to_api() for event in meeting.occurrences(3)]

		self.assertEqual(
			[(row["wall_time"], row["at"]) for row in shown],
			[
				("2027-10-18T09:00:00", "2027-10-18T08:00:00+00:00"),
				("2027-10-25T09:00:00", "2027-10-25T08:00:00+00:00"),
				("2027-11-01T09:00:00", "2027-11-01T09:00:00+00:00"),
			],
		)
		self.assertEqual(shown[0]["time_zone"], "Europe/London")
		self.assertEqual(shown[0]["repeat"], "weekly")

	def test_a_one_off_event_has_no_next_occurrence(self):
		event = WallClockEvent.schedule(datetime(2027, 10, 25, 9, 0), "Europe/London")
		with self.assertRaises(ValueError):
			event.next_occurrence()

	def test_a_skipped_wall_time_is_rejected_and_a_repeated_one_needs_fold(self):
		with self.assertRaises(time_values.NonexistentLocalTimeError):
			WallClockEvent.schedule(datetime(2027, 3, 28, 1, 30), "Europe/London")
		with self.assertRaises(time_values.AmbiguousLocalTimeError):
			WallClockEvent.schedule(datetime(2027, 10, 31, 1, 30), "Europe/London")
		late = WallClockEvent.schedule(datetime(2027, 10, 31, 1, 30), "Europe/London", fold=1)
		self.assertEqual(late.at, datetime(2027, 10, 31, 1, 30, tzinfo=UTC))

	def test_weekly_occurrence_in_the_skipped_hour_moves_forward(self):
		# 01:30 does not happen on 28 March 2027. The occurrence uses the offset before the change.
		weekly = WallClockEvent.schedule(datetime(2027, 3, 21, 1, 30), "Europe/London", repeat="weekly")
		self.assertEqual(weekly.next_occurrence().at, datetime(2027, 3, 28, 1, 30, tzinfo=UTC))

	def test_the_model_rejects_an_unknown_zone_and_a_naive_instant(self):
		with self.assertRaises(ValueError):
			WallClockEvent.schedule(datetime(2027, 1, 4, 9, 0), "Mars/Olympus")
		with self.assertRaises(ValueError):
			WallClockEvent(datetime(2027, 1, 4, 9, 0), "Europe/London", datetime(2027, 1, 4, 9, 0))
		with self.assertRaises(ValueError):
			WallClockEvent.schedule(datetime(2027, 1, 4, 9, 0, tzinfo=UTC), "Europe/London")
		with self.assertRaises(ValueError):
			# A real legacy zone name that the contract pattern does not allow.
			WallClockEvent.schedule(datetime(2027, 1, 4, 9, 0), "EST5EDT")


class TestCCP260PreviewWritesNothing(unittest.TestCase):
	def test_cc_p260_b_preview_lists_changed_events_and_writes_nothing(self):
		sandbox = _istanbul_and_london_site("cc-p260-b.test", "admin@cc-p260-b.test")
		before = {name: dict(row) for name, row in sandbox.db.events.items()}

		report = sandbox.recalculate(apply=0)

		self.assertEqual(report["mode"], "preview")
		self.assertEqual(report["tzdb_version"], "2099z")
		self.assertEqual(
			report["changes"],
			[
				{
					"event": "WCE-ISTANBUL-FUTURE",
					"time_zone": "Europe/Istanbul",
					"wall_time": "2027-09-06T10:00:00",
					"previous_at": "2027-09-06T07:00:00+00:00",
					"at": "2027-09-06T06:00:00+00:00",
				}
			],
		)
		self.assertEqual(report["written"], 0)
		self.assertEqual(sandbox.db.writes, [])
		self.assertEqual(sandbox.db.events, before)

	def test_preview_is_the_default_mode(self):
		sandbox = _istanbul_and_london_site("cc-p260-b2.test", "admin@cc-p260-b2.test")
		with ExitStack() as stack:
			sandbox._framework(stack, CHANGED_TZDB)
			report = wall_clock_api.recalculate_wall_clock_events()
		self.assertEqual(report["mode"], "preview")
		self.assertEqual(sandbox.db.writes, [])

	def test_unchanged_rules_list_nothing(self):
		sandbox = _istanbul_and_london_site("cc-p260-b3.test", "admin@cc-p260-b3.test")
		report = sandbox.recalculate(apply=1, tzdb=StandInTzdb("2026f"))
		self.assertEqual(report["changes"], [])
		self.assertEqual(sandbox.db.writes, [])

	def test_user_without_system_manager_is_refused(self):
		sandbox = _istanbul_and_london_site(
			"cc-p260-b4.test", "reader@cc-p260-b4.test", roles=("Website User",)
		)
		for apply in (0, 1):
			with self.subTest(apply=apply), self.assertRaises(PermissionError):
				sandbox.recalculate(apply=apply)
		self.assertEqual(sandbox.db.writes, [])

	def test_unclear_mode_is_refused(self):
		sandbox = _istanbul_and_london_site("cc-p260-b5.test", "admin@cc-p260-b5.test")
		for apply in ("yes please", 2, None):
			with self.subTest(apply=apply), self.assertRaises(StandInValidationError):
				sandbox.recalculate(apply=apply)
		self.assertEqual(sandbox.db.writes, [])


class TestCCP260ApplyUpdatesOnlyChangedEvents(unittest.TestCase):
	def test_cc_p260_c_apply_updates_only_the_changed_utc_instant(self):
		sandbox = _istanbul_and_london_site("cc-p260-c.test", "admin@cc-p260-c.test")
		before = {name: dict(row) for name, row in sandbox.db.events.items()}

		report = sandbox.recalculate(apply="1")

		self.assertEqual(report["mode"], "apply")
		self.assertEqual([change["event"] for change in report["changes"]], ["WCE-ISTANBUL-FUTURE"])
		self.assertEqual(report["written"], 1)
		self.assertEqual(sandbox.db.writes, [("WCE-ISTANBUL-FUTURE", "at_utc", "2027-09-06T06:00:00+00:00")])
		changed = sandbox.db.events["WCE-ISTANBUL-FUTURE"]
		self.assertEqual(changed["at_utc"], "2027-09-06T06:00:00+00:00")
		# The wall time and the zone name stay as the user wrote them.
		self.assertEqual(changed["wall_time"], before["WCE-ISTANBUL-FUTURE"]["wall_time"])
		self.assertEqual(changed["time_zone"], "Europe/Istanbul")
		self.assertEqual(sandbox.db.events["WCE-LONDON-FUTURE"], before["WCE-LONDON-FUTURE"])
		self.assertEqual(sandbox.db.events["WCE-ISTANBUL-PAST"], before["WCE-ISTANBUL-PAST"])

	def test_second_apply_finds_nothing_left_to_change(self):
		sandbox = _istanbul_and_london_site("cc-p260-c2.test", "admin@cc-p260-c2.test")
		sandbox.recalculate(apply=True)
		report = sandbox.recalculate(apply=True)
		self.assertEqual(report["changes"], [])
		self.assertEqual(len(sandbox.db.writes), 1)

	def test_an_event_edited_during_the_run_is_not_overwritten(self):
		sandbox = _istanbul_and_london_site("cc-p260-c4.test", "admin@cc-p260-c4.test")

		def user_edits_the_wall_time(name):
			if name == "WCE-ISTANBUL-FUTURE":
				sandbox.db.events[name].update(
					wall_time="2027-09-06T11:00:00", at_utc="2027-09-06T08:00:00+00:00"
				)

		sandbox.db.before_lock = user_edits_the_wall_time
		report = sandbox.recalculate(apply=1)

		self.assertEqual(sandbox.db.locks, ["WCE-ISTANBUL-FUTURE"])
		self.assertEqual(sandbox.db.writes, [])
		self.assertEqual(report["changes"], [])
		self.assertEqual(report["written"], 0)
		self.assertEqual([row["event"] for row in report["skipped"]], ["WCE-ISTANBUL-FUTURE"])
		self.assertEqual(sandbox.db.events["WCE-ISTANBUL-FUTURE"]["wall_time"], "2027-09-06T11:00:00")

	def test_a_row_with_an_unknown_zone_is_reported_and_left_alone(self):
		sandbox = _istanbul_and_london_site("cc-p260-c3.test", "admin@cc-p260-c3.test")
		sandbox.db.events["WCE-BROKEN"] = {
			"name": "WCE-BROKEN",
			**_row(datetime(2027, 9, 6, 9, 0), "Mars/Olympus", datetime(2027, 9, 6, 9, 0)),
		}
		report = sandbox.recalculate(apply=1)
		self.assertEqual([row["event"] for row in report["skipped"]], ["WCE-BROKEN"])
		self.assertEqual([write[0] for write in sandbox.db.writes], ["WCE-ISTANBUL-FUTURE"])


def _command_module():
	"""Load `platform_core/commands.py` with stand-ins for click and the bench context."""

	def command(name):
		def wrap(function):
			function.name = name
			return function

		return wrap

	printed = []
	click = _module(
		"click", command=command, option=lambda *a, **k: (lambda function: function), echo=printed.append
	)
	bench = _module(
		"frappe.commands", pass_context=lambda function: function, get_site=lambda context: context.sites[0]
	)
	spec = importlib.util.spec_from_file_location("platform_core_commands_cc_p260", PACKAGE / "commands.py")
	module = importlib.util.module_from_spec(spec)
	with patch.dict(sys.modules, {"click": click, "frappe.commands": bench, "frappe": _module("frappe")}):
		spec.loader.exec_module(module)
	return module, printed


class TestCCP260BenchCommand(unittest.TestCase):
	def run_command(self, apply):
		sandbox = _istanbul_and_london_site("cc-p260-f.test", "Administrator")
		calls = []
		sandbox.frappe.init = lambda site: calls.append(("init", site))
		sandbox.frappe.connect = lambda: calls.append(("connect",))
		sandbox.frappe.destroy = lambda: calls.append(("destroy",))
		sandbox.db.commit = lambda: calls.append(("commit",))
		commands, printed = _command_module()
		with ExitStack() as stack:
			sandbox._framework(stack, CHANGED_TZDB)
			stack.enter_context(patch.object(commands, "frappe", sandbox.frappe))
			# The command imports the service when it runs. It must get the module loaded above.
			stack.enter_context(
				patch.dict(
					sys.modules,
					{
						"platform_core": _module("platform_core", wall_clock_events=wall_clock_events),
						"platform_core.wall_clock_events": wall_clock_events,
					},
				)
			)
			commands.recalculate_wall_clock_events(SimpleNamespace(sites=[sandbox.site]), apply)
		return sandbox, calls, printed, commands

	def test_command_without_apply_lists_and_writes_nothing(self):
		sandbox, calls, printed, commands = self.run_command(False)
		self.assertIn("recalculate-wall-clock-events", [command.name for command in commands.commands])
		self.assertEqual(calls, [("init", "cc-p260-f.test"), ("connect",), ("destroy",)])
		self.assertEqual(sandbox.db.writes, [])
		self.assertIn("TZDB 2099z, preview mode.", printed)
		self.assertIn(
			"WCE-ISTANBUL-FUTURE: 2027-09-06T10:00:00 Europe/Istanbul"
			" 2027-09-06T07:00:00+00:00 -> 2027-09-06T06:00:00+00:00",
			printed,
		)
		self.assertEqual(printed[-1], "1 events change. 0 were written.")

	def test_command_with_apply_writes_and_commits(self):
		sandbox, calls, printed, _commands = self.run_command(True)
		self.assertEqual(sandbox.db.writes, [("WCE-ISTANBUL-FUTURE", "at_utc", "2027-09-06T06:00:00+00:00")])
		self.assertIn(("commit",), calls)
		self.assertEqual(printed[-1], "1 events change. 1 were written.")


class TestCCP260SavedEventGetsItsInstant(unittest.TestCase):
	def test_saved_wall_time_gets_its_utc_instant(self):
		sandbox = _istanbul_and_london_site("cc-p260-e.test", "admin@cc-p260-e.test")
		with ExitStack() as stack:
			sandbox._framework(stack, StandInTzdb("2026f"))
			stored = wall_clock_events.event_values("2027-10-25T09:00:00", "Europe/London")
			late = wall_clock_events.event_values(datetime(2027, 10, 31, 1, 30), "Europe/London", "1")
			for wall_time, fold in (
				(datetime(2027, 3, 28, 1, 30), ""),
				(datetime(2027, 10, 31, 1, 30), None),
				("2027-10-25 09:00", None),
				("25.10.2027 09:00", None),
			):
				with self.subTest(wall_time=wall_time), self.assertRaises(StandInValidationError):
					wall_clock_events.event_values(wall_time, "Europe/London", fold)
		self.assertEqual(stored, ("2027-10-25T09:00:00", "2027-10-25T08:00:00+00:00"))
		self.assertEqual(late, ("2027-10-31T01:30:00", "2027-10-31T01:30:00+00:00"))


class StandInDocument:
	"""Only the parts of `frappe.model.document.Document` that the controller uses."""

	def __init__(self, saved=None, **fields):
		self.__dict__.update(fields)
		self._saved = saved

	def has_value_changed(self, field):
		return self._saved.get(field) != getattr(self, field)


# Frappe names this method `is_new`. The stand-in sets it under the same name.
StandInDocument.is_new = lambda document: document._saved is None


def _event_controller():
	path = PACKAGE / "shell" / "doctype" / "plt_wall_clock_event" / "plt_wall_clock_event.py"
	spec = importlib.util.spec_from_file_location("plt_wall_clock_event_cc_p260", path)
	module = importlib.util.module_from_spec(spec)
	stand_ins = {
		"frappe.model": _module("frappe.model"),
		"frappe.model.document": _module("frappe.model.document", Document=StandInDocument),
		"platform_core.wall_clock_events": wall_clock_events,
	}
	with patch.dict(sys.modules, stand_ins):
		spec.loader.exec_module(module)
	return module.PLTWallClockEvent


class TestCCP260EventRecordSave(unittest.TestCase):
	def save(self, record):
		sandbox = _istanbul_and_london_site("cc-p260-i.test", "admin@cc-p260-i.test")
		with ExitStack() as stack:
			sandbox._framework(stack, CHANGED_TZDB)
			record.validate()
		return record

	def test_new_record_gets_its_instant_from_the_wall_time(self):
		record = _event_controller()(wall_time="2027-09-06T10:00:00", time_zone="Europe/Istanbul", fold="")
		self.assertEqual(self.save(record).at_utc, "2027-09-06T06:00:00+00:00")

	def test_title_edit_keeps_the_stored_instant(self):
		stored = {"wall_time": "2027-09-06T10:00:00", "time_zone": "Europe/Istanbul", "fold": ""}
		record = _event_controller()(saved=stored, **stored, at_utc="2027-09-06T07:00:00+00:00", title="New")
		self.assertEqual(self.save(record).at_utc, "2027-09-06T07:00:00+00:00")

	def test_wall_time_edit_gives_a_new_instant(self):
		stored = {"wall_time": "2027-09-06T10:00:00", "time_zone": "Europe/Istanbul", "fold": ""}
		record = _event_controller()(
			saved=stored, **{**stored, "wall_time": "2027-09-06T12:00:00"}, at_utc="2027-09-06T07:00:00+00:00"
		)
		self.assertEqual(self.save(record).at_utc, "2027-09-06T08:00:00+00:00")


class TestCCP260BootstrapCarriesTzdbVersion(unittest.TestCase):
	def test_cc_p260_d_bootstrap_carries_the_server_tzdb_version(self):
		sandbox = _istanbul_and_london_site("cc-p260-d.test", "reader@cc-p260-d.test")
		payload = sandbox.open_panel(CHANGED_TZDB)
		self.assertEqual(payload["formatting"]["tzdb_version"], "2099z")

	def test_a_new_tzdb_release_gives_a_new_bootstrap(self):
		sandbox = _istanbul_and_london_site("cc-p260-d2.test", "reader@cc-p260-d2.test")
		first = sandbox.open_panel(StandInTzdb("2026f"))
		second = sandbox.open_panel(StandInTzdb("2027a"))
		self.assertEqual(first["formatting"]["tzdb_version"], "2026f")
		self.assertEqual(second["formatting"]["tzdb_version"], "2027a")
		self.assertNotEqual(first["meta_hash"], second["meta_hash"])

	def test_system_source_reads_the_rules_again_instead_of_the_cached_copy(self):
		cached = ZoneInfo("Europe/London")
		source = time_values.SystemTzdb()
		fresh = source.zone("Europe/London")
		self.assertIsNot(fresh, cached)
		self.assertIs(source.zone("Europe/London"), fresh)
		self.assertIsNot(time_values.SystemTzdb().zone("Europe/London"), fresh)
		self.assertEqual(datetime(2027, 7, 1, 12, tzinfo=fresh).utcoffset(), timedelta(hours=1))
		with self.assertRaises(ValueError):
			source.zone("Mars/Olympus")

	def test_system_source_reads_the_version_file_of_its_zone_folder(self):
		with tempfile.TemporaryDirectory() as folder:
			(Path(folder) / "+VERSION").write_text("2031c\n", encoding="utf-8")
			self.assertEqual(time_values.SystemTzdb(tzpath=(folder,)).version(), "2031c")
		with tempfile.TemporaryDirectory() as folder:
			(Path(folder) / "tzdata.zi").write_text("# version 2031d-rearguard\nR x\n", encoding="utf-8")
			self.assertEqual(time_values.SystemTzdb(tzpath=(folder,)).version(), "2031d")
		with tempfile.TemporaryDirectory() as folder:
			self.assertIsNone(time_values.SystemTzdb(tzpath=(folder,), tzdata_version=None).version())


class TestCCP260ResponsesFollowTheContract(unittest.TestCase):
	def setUp(self):
		self.components = shell_contract.parse_json(shell_contract.SCHEMA_FILE.read_bytes())

	def valid(self, component, payload):
		return shell_contract.matches(payload, self.components[component], self.components)

	def test_recalculation_reports_match_the_schema(self):
		sandbox = _istanbul_and_london_site("cc-p260-g.test", "admin@cc-p260-g.test")
		sandbox.db.events["WCE-BROKEN"] = {
			"name": "WCE-BROKEN",
			**_row(datetime(2027, 9, 6, 9, 0), "Mars/Olympus", datetime(2027, 9, 6, 9, 0)),
		}
		for apply in (0, 1):
			with self.subTest(apply=apply):
				self.assertTrue(self.valid("WallClockRecalculation", sandbox.recalculate(apply=apply)))
		self.assertTrue(
			self.valid("WallClockRecalculation", sandbox.recalculate(apply=0, tzdb=StandInTzdb(None)))
		)

	def test_sdk_event_matches_the_schema(self):
		meeting = WallClockEvent.schedule(datetime(2027, 10, 25, 9, 0), "Europe/London", repeat="weekly")
		late = WallClockEvent.schedule(datetime(2027, 10, 31, 1, 30), "Europe/London", fold=1)
		for event in (meeting, meeting.next_occurrence(), late):
			self.assertTrue(self.valid("WallClockEvent", event.to_api()), event)

	def test_bootstrap_formatting_matches_the_schema(self):
		sandbox = _istanbul_and_london_site("cc-p260-h.test", "reader@cc-p260-h.test")
		for release in ("2026f", None):
			with self.subTest(release=release):
				formatting = sandbox.open_panel(StandInTzdb(release))["formatting"]
				self.assertTrue(self.valid("Formatting", formatting), formatting)
		self.assertIn("tzdb_version", self.components["Formatting"]["required"])
		self.assertFalse(self.valid("TzdbVersion", "2026f-rearguard"))


if __name__ == "__main__":
	unittest.main()
