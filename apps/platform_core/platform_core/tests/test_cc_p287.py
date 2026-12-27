# SPDX-License-Identifier: MIT
"""CC-P287: write hand-started CLI command output in UTF-8 across every terminal and file target.

Expected behaviour from task CC-P287:

- CC-P287-A: a hand-started command runs in an `LC_ALL=C` environment without Python UTF-8 mode
  and writes Turkish text. Its output arrives as UTF-8 bytes on stdout and stderr.
- CC-P287-B: command output is redirected to a file (or written directly to an output file). The
  file reads cleanly as UTF-8 and Turkish letters remain intact without replacement or escaping.

Each test opens an isolated synthetic `cc-p287` trial site and invokes the product commands from
`platform_core.commands` as well as constructor-injected `CommandOutput` collaborators.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
BACKEND = PACKAGE.parents[2]
SAMPLE_WORD = "\u00c7a\u011fr\u0131"
SAMPLE_COUNTRY = "T\u00fcrkiye"
SAMPLE_CITY = "\u0130stanbul"
HOLIDAY_SOURCE_PATH = "cc_p287_holidays.TrialHolidaySource"


def _real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


def _fs_bytes_path(target_path: Path) -> Path | bytes:
	"""Encode non-ASCII filenames as UTF-8 bytes when POSIX runs with an ASCII filesystem locale."""
	if os.name == "posix" and sys.getfilesystemencoding().lower() not in ("utf-8", "utf8"):
		return str(target_path).encode("utf-8")
	return target_path


REAL_FRAPPE = _real_frappe()


def _make_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


def _load_enterprise_sync():
	if REAL_FRAPPE:
		return importlib.import_module("platform_core.identity.enterprise_sync")
	for folder in (PACKAGE.parent, BACKEND / "identity" / "atonota_login"):
		if folder.exists() and str(folder) not in sys.path:
			sys.path.insert(0, str(folder))
	frappe_utils = _make_module(
		"frappe.utils",
		cint=int,
		get_datetime=lambda moment: moment,
		get_system_timezone=lambda: "Europe/Istanbul",
		now_datetime=lambda: None,
	)
	stand_ins = {
		"frappe": _make_module(
			"frappe",
			whitelist=lambda *_a, **_k: (lambda fn: fn),
			_=lambda text, context=None: text,
			PermissionError=PermissionError,
			ValidationError=ValueError,
			utils=frappe_utils,
		),
		"frappe.utils": frappe_utils,
		"platform_core.identity.site_settings": _make_module(
			"platform_core.identity.site_settings",
			issuer=lambda: "http://identity.cc-p287.localhost/realms/platform",
		),
	}
	with patch.dict(sys.modules, stand_ins):
		return importlib.import_module("platform_core.identity.enterprise_sync")


ENTERPRISE_SYNC = _load_enterprise_sync()


class TrialClickError(RuntimeError):
	exit_code = 1


class TrialHolidaySource:
	"""In-memory holiday source returning synthetic calendars for the cc-p287 trial site."""

	def calendar(self, country: str, year: int):
		from platform_core.sdk.work_calendar import (
			HOLIDAY,
			CalendarException,
			CalendarYear,
		)

		return CalendarYear(
			country=country,
			year=year,
			working_weekdays=frozenset({0, 1, 2, 3, 4}),
			exceptions=(CalendarException(date(year, 10, 29), HOLIDAY, "National Holiday"),),
		)


class CCP287TrialSite:
	"""Isolated synthetic `cc-p287` trial site backing every command in `platform_core.commands`."""

	def __init__(self, site_name: str = "cc-p287.localhost") -> None:
		self.site_name = site_name
		self.holiday_source = TrialHolidaySource()
		self.countries = {SAMPLE_WORD, SAMPLE_COUNTRY}
		self.saved_calendars: dict[str, dict] = {}
		self.committed = False
		self.active_user = "System Manager"
		self.conf = {"work_calendar_holiday_source": HOLIDAY_SOURCE_PATH}
		self.hooks = {"work_calendar_holiday_sources": [HOLIDAY_SOURCE_PATH]}
		self.memberships = [
			{
				"organization": f"org-{SAMPLE_WORD.lower()}",
				"subject": "sub-cc-p287-01",
				"membership": f"MEM-{SAMPLE_WORD}",
			}
		]
		self.unnormalized_report = {
			"by_doctype": {f"PLT {SAMPLE_WORD}": {"fields": 1, "records": 1}},
			"total_fields": 1,
			"total_records": 1,
		}
		self.audit_delivery_summary = {"delivered": 1, "failed": False, "label": SAMPLE_WORD}
		self.audit_verify_report = {"checked": 1, "site_label": SAMPLE_WORD, "valid": True}
		self.synced_consents = 2

	def _save_calendar(self, calendar) -> str:
		record_name = f"{calendar.country}-{calendar.year}"
		self.saved_calendars[record_name] = {
			"country": calendar.country,
			"year": calendar.year,
			"exceptions": list(calendar.exceptions),
		}
		return record_name

	def build_frappe_modules(self) -> dict[str, types.ModuleType]:
		db_namespace = SimpleNamespace(
			commit=self._mark_committed,
			exists=lambda doctype, record_name: doctype == "Country" and record_name in self.countries,
			get_value=lambda *_args, **_kwargs: None,
		)
		frappe_stand_in = _make_module(
			"frappe",
			init=lambda site: None,
			connect=lambda: None,
			destroy=lambda: None,
			set_user=self._set_user,
			conf=self.conf,
			db=db_namespace,
			get_hooks=lambda hook_name: self.hooks.get(hook_name, []),
			get_attr=lambda dotted_path: (
				self.holiday_source if dotted_path == HOLIDAY_SOURCE_PATH else None
			),
			only_for=lambda _role: None,
			has_permission=lambda *_args, **_kwargs: True,
			_=lambda text, context=None: text,
		)
		bench_commands = _make_module(
			"frappe.commands",
			pass_context=lambda fn: fn,
			get_site=lambda context: context.sites[0],
		)
		sync_mod = _make_module(
			"frappe.utils.synchronization",
			filelock=lambda _lock_name: contextlib.nullcontext(),
		)
		return {
			"frappe": frappe_stand_in,
			"frappe.commands": bench_commands,
			"frappe.utils.synchronization": sync_mod,
		}

	def _mark_committed(self) -> None:
		self.committed = True

	def _set_user(self, user_name: str) -> None:
		self.active_user = user_name


def _build_click_stand_in() -> types.ModuleType:
	def click_echo(message: object = "", err: bool = False, nl: bool = True) -> None:
		stream = sys.stderr if err else sys.stdout
		text = "" if message is None else str(message)
		if nl:
			text += "\n"
		stream.write(text)
		stream.flush()

	def command_decorator(command_name: str):
		def register(fn):
			fn.name = command_name
			fn.callback = fn

			def make_context(info_name: str | None, args: list[str], **_extra):
				if "--help" in args:
					click_echo(f"Usage: {info_name or command_name} ({SAMPLE_COUNTRY})")
				return SimpleNamespace(info_name=info_name or command_name, args=list(args))

			def invoke(ctx):
				return fn(ctx)

			def main(args: list[str] | None = None, **_extra):
				built_ctx = make_context(command_name, list(args or []))
				return built_ctx

			fn.make_context = make_context
			fn.invoke = invoke
			fn.main = main
			return fn

		return register

	return _make_module(
		"click",
		command=command_decorator,
		option=lambda *_args, **_kwargs: (lambda fn: fn),
		echo=click_echo,
		ClickException=TrialClickError,
	)


class CCP287CommandHarness(unittest.TestCase):
	"""Loads `platform_core.commands` against an isolated `cc-p287` trial site."""

	def setUp(self) -> None:
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		self.trial_site = CCP287TrialSite("cc-p287.localhost")
		self.bench_context = SimpleNamespace(sites=[self.trial_site.site_name])

	def load_commands(self) -> dict[str, object]:
		frappe_modules = self.trial_site.build_frappe_modules()
		click_mod = _build_click_stand_in()
		spec = importlib.util.spec_from_file_location(
			"platform_core_commands_cc_p287",
			PACKAGE / "commands.py",
		)
		loaded_module = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, {**frappe_modules, "click": click_mod}):
			spec.loader.exec_module(loaded_module)
		return loaded_module, frappe_modules

	@contextlib.contextmanager
	def activate_trial_collaborators(self, commands_module, frappe_modules):
		from platform_core.sdk import work_calendar

		trial_site = self.trial_site

		class StubAuditDelivery:
			def __init__(self, *_args, **_kwargs) -> None:
				pass

			def deliver(self) -> dict:
				return dict(trial_site.audit_delivery_summary)

			def verify(self, supplied_events=None) -> dict:
				report = dict(trial_site.audit_verify_report)
				if supplied_events is not None:
					report["checked"] = len(supplied_events)
				return report

		audit_mod = _make_module("platform_core.access.audit_delivery", AuditDelivery=StubAuditDelivery)
		net_mod = _make_module("platform_core.net", safe_fetch=lambda *_a, **_k: None)
		consent_mod = _make_module(
			"platform_core.commercial_consent",
			sync_commercial_consents=lambda: self.trial_site.synced_consents,
		)
		normalization_mod = _make_module(
			"platform_core.shell.text_normalization",
			count_unnormalized_text_report=lambda doctype=None: dict(
				self.trial_site.unnormalized_report,
				selected_doctype=doctype,
			),
		)
		access_pkg = importlib.import_module("platform_core.access")
		identity_pkg = importlib.import_module("platform_core.identity")
		shell_pkg = importlib.import_module("platform_core.shell")

		with (
			patch.dict(
				sys.modules,
				{
					**frappe_modules,
					"platform_core.access.audit_delivery": audit_mod,
					"platform_core.identity.enterprise_sync": ENTERPRISE_SYNC,
					"platform_core.net": net_mod,
					"platform_core.commercial_consent": consent_mod,
					"platform_core.shell.text_normalization": normalization_mod,
				},
			),
			patch.object(commands_module, "frappe", frappe_modules["frappe"]),
			patch.object(access_pkg, "audit_delivery", audit_mod, create=True),
			patch.object(identity_pkg, "enterprise_sync", ENTERPRISE_SYNC, create=True),
			patch.object(shell_pkg, "text_normalization", normalization_mod, create=True),
			patch.object(
				work_calendar.FrappeCalendarStore,
				"save",
				side_effect=self.trial_site._save_calendar,
			),
		):
			yield


@contextlib.contextmanager
def _ascii_pipe_streams():
	"""Open OS pipes wrapped with ASCII streams as Python 3.14 does under LC_ALL=C without UTF-8 mode."""
	out_read_fd, out_write_fd = os.pipe()
	err_read_fd, err_write_fd = os.pipe()
	ascii_stdout = os.fdopen(out_write_fd, "w", encoding="ascii", errors="surrogateescape")
	ascii_stderr = os.fdopen(err_write_fd, "w", encoding="ascii", errors="backslashreplace")
	captured: dict[str, bytes] = {"stdout": b"", "stderr": b""}
	try:
		yield ascii_stdout, ascii_stderr, captured
	finally:
		if not ascii_stdout.closed:
			ascii_stdout.close()
		if not ascii_stderr.closed:
			ascii_stderr.close()
		with os.fdopen(out_read_fd, "rb") as out_reader:
			captured["stdout"] = out_reader.read()
		with os.fdopen(err_read_fd, "rb") as err_reader:
			captured["stderr"] = err_reader.read()


class TestCCP287CommandUtf8Output(CCP287CommandHarness):
	def test_cc_p287_a_command_writes_turkish_text_as_utf8_bytes_under_lc_all_c(self) -> None:
		"""CC-P287-A: under LC_ALL=C, command output arrives as UTF-8 bytes on stdout and stderr."""
		commands_module, frappe_modules = self.load_commands()
		by_name = {cmd.name: cmd for cmd in commands_module.commands}

		with (
			patch.dict(os.environ, {"LC_ALL": "C", "LANG": "C"}, clear=False),
			_ascii_pipe_streams() as (ascii_stdout, ascii_stderr, captured),
			patch.object(sys, "stdout", ascii_stdout),
			patch.object(sys, "stderr", ascii_stderr),
			self.activate_trial_collaborators(commands_module, frappe_modules),
		):
			self.assertEqual(sys.stdout.encoding.lower(), "ascii")
			self.assertEqual(sys.stderr.encoding.lower(), "ascii")

			# Surrogate-escaped UTF-8 argv bytes, as Linux Python 3.14 decodes CLI args under LC_ALL=C.
			surrogate_sample = SAMPLE_WORD.encode().decode("ascii", errors="surrogateescape")
			by_name["import-work-calendar"].callback(
				self.bench_context,
				country=surrogate_sample,
				year=2027,
			)
			by_name["count-unnormalized-text"].callback(
				self.bench_context,
				doctype=f"PLT {SAMPLE_WORD}",
			)

			self.assertIn(f"{SAMPLE_WORD}-2027", self.trial_site.saved_calendars)
			self.assertEqual(sys.stdout.encoding.lower(), "utf-8")
			self.assertEqual(sys.stderr.encoding.lower(), "utf-8")
			sys.stderr.write(f"warning: {SAMPLE_WORD}\n")
			sys.stderr.flush()

		expected_utf8_bytes = SAMPLE_WORD.encode()
		self.assertEqual(expected_utf8_bytes, b"\xc3\x87a\xc4\x9fr\xc4\xb1")
		self.assertIn(expected_utf8_bytes, captured["stdout"])
		self.assertIn(expected_utf8_bytes, captured["stderr"])

		stdout_lines = captured["stdout"].decode("utf-8").strip().splitlines()
		self.assertEqual(
			stdout_lines[0],
			f"{SAMPLE_WORD}-2027: 1 holidays, 0 make-up working days.",
		)
		parsed_count_report = json.loads(stdout_lines[1])
		self.assertEqual(parsed_count_report["selected_doctype"], f"PLT {SAMPLE_WORD}")
		self.assertIn(f"PLT {SAMPLE_WORD}", parsed_count_report["by_doctype"])
		self.assertNotIn("\\u00c7", stdout_lines[1])
		self.assertEqual(captured["stderr"].decode("utf-8").strip(), f"warning: {SAMPLE_WORD}")

	def test_cc_p287_b_redirected_and_direct_file_outputs_preserve_turkish_utf8(self) -> None:
		"""CC-P287-B: redirected command output and direct file writes read back cleanly as UTF-8."""
		commands_module, frappe_modules = self.load_commands()
		by_name = {cmd.name: cmd for cmd in commands_module.commands}
		work_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
		redirected_stdout_path = work_dir / "redirected-stdout.txt"
		redirected_stderr_path = work_dir / "redirected-stderr.txt"
		exported_memberships_path = work_dir / f"memberships-{SAMPLE_WORD}.json"

		# Simulate shell redirection (`command > file 2> err`) under a non-UTF-8 locale (ISO-8859-9 / C).
		with (
			patch.dict(os.environ, {"LC_ALL": "C"}, clear=False),
			open(redirected_stdout_path, "w", encoding="iso8859-9") as redirected_out,
			open(redirected_stderr_path, "w", encoding="ascii", errors="backslashreplace") as redirected_err,
			patch.object(sys, "stdout", redirected_out),
			patch.object(sys, "stderr", redirected_err),
			self.activate_trial_collaborators(commands_module, frappe_modules),
		):
			self.assertFalse(sys.stdout.isatty())
			by_name["import-work-calendar"].callback(
				self.bench_context,
				country=SAMPLE_WORD,
				year=2027,
			)
			by_name["import-work-calendar"].callback(
				self.bench_context,
				country=SAMPLE_COUNTRY,
				year=2027,
			)
			by_name["deliver-audit-events"].callback(self.bench_context)

			with (
				patch.object(ENTERPRISE_SYNC, "frappe", frappe_modules["frappe"]),
				patch.object(
					ENTERPRISE_SYNC,
					"membership_report",
					return_value={
						"organizations": [f"org-{SAMPLE_WORD}", f"org-{SAMPLE_CITY}"],
						"members": list(self.trial_site.memberships),
					},
				),
			):
				by_name["export-organization-memberships"].callback(
					self.bench_context,
					path=str(exported_memberships_path),
				)

			sys.stderr.write(f"diagnostic: {SAMPLE_WORD} - {SAMPLE_CITY}\n")
			sys.stderr.flush()

		redirected_text = redirected_stdout_path.read_text(encoding="utf-8")
		self.assertIn(f"{SAMPLE_WORD}-2027: 1 holidays, 0 make-up working days.", redirected_text)
		self.assertIn(f"{SAMPLE_COUNTRY}-2027: 1 holidays, 0 make-up working days.", redirected_text)
		self.assertIn(f'"label": "{SAMPLE_WORD}"', redirected_text)
		self.assertIn("1 active memberships were written.", redirected_text)

		redirected_err_text = redirected_stderr_path.read_text(encoding="utf-8")
		self.assertEqual(redirected_err_text.strip(), f"diagnostic: {SAMPLE_WORD} - {SAMPLE_CITY}")

		with open(_fs_bytes_path(exported_memberships_path), "rb") as raw_handle:
			raw_exported_bytes = raw_handle.read()
		self.assertIn(SAMPLE_WORD.encode(), raw_exported_bytes)
		self.assertIn(SAMPLE_CITY.encode(), raw_exported_bytes)
		with open(_fs_bytes_path(exported_memberships_path), encoding="utf-8") as utf8_handle:
			exported_payload = json.load(utf8_handle)
		self.assertEqual(exported_payload["organizations"], [f"org-{SAMPLE_WORD}", f"org-{SAMPLE_CITY}"])
		self.assertEqual(exported_payload["members"][0]["membership"], f"MEM-{SAMPLE_WORD}")
		self.assertEqual(os.stat(_fs_bytes_path(exported_memberships_path)).st_mode & 0o077, 0)

	def test_every_command_in_commands_py_reconfigures_stdout_and_stderr_to_utf8(self) -> None:
		commands_module, frappe_modules = self.load_commands()
		by_name = {cmd.name: cmd for cmd in commands_module.commands}
		expected_commands = {
			"export-organization-memberships",
			"deliver-audit-events",
			"verify-audit-chain",
			"sync-commercial-consents",
			"count-unnormalized-text",
			"import-work-calendar",
		}
		self.assertEqual(set(by_name), expected_commands)

		work_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
		events_file = work_dir / f"events-{SAMPLE_WORD}.json"
		with open(_fs_bytes_path(events_file), "w", encoding="utf-8") as events_handle:
			events_handle.write(json.dumps([{"name": f"EVT-{SAMPLE_WORD}"}], ensure_ascii=False))
		members_out = work_dir / "members.json"

		invocations = (
			("export-organization-memberships", {"path": str(members_out)}),
			("deliver-audit-events", {}),
			("verify-audit-chain", {"events_path": str(events_file)}),
			("sync-commercial-consents", {}),
			("count-unnormalized-text", {"doctype": None}),
			("import-work-calendar", {"country": SAMPLE_COUNTRY, "year": 2027}),
		)

		for command_name, kwargs in invocations:
			with self.subTest(command=command_name):
				with (
					_ascii_pipe_streams() as (ascii_stdout, ascii_stderr, captured),
					patch.object(sys, "stdout", ascii_stdout),
					patch.object(sys, "stderr", ascii_stderr),
					self.activate_trial_collaborators(commands_module, frappe_modules),
					patch.object(ENTERPRISE_SYNC, "frappe", frappe_modules["frappe"]),
					patch.object(
						ENTERPRISE_SYNC,
						"membership_report",
						return_value={"organizations": [], "members": []},
					),
				):
					by_name[command_name].callback(self.bench_context, **kwargs)
					self.assertEqual(sys.stdout.encoding.lower(), "utf-8")
					self.assertEqual(sys.stderr.encoding.lower(), "utf-8")
				self.assertTrue(captured["stdout"].decode("utf-8").strip())

	def test_command_output_oop_service_accepts_constructor_injected_collaborators(self) -> None:
		from platform_core.command_output import (
			CommandOutput,
			FixedStreamEnvironment,
			SystemStreamEnvironment,
			Utf8FileWriter,
		)

		with self.assertRaises(TypeError):
			CommandOutput(streams=object())
		with self.assertRaises(TypeError):
			CommandOutput(file_writer=object())
		with self.assertRaises(ValueError):
			CommandOutput(streams=SystemStreamEnvironment(), stdout=io.StringIO())

		# Non-reconfigurable stream exposing `.buffer` is wrapped in UTF-8 without closing the buffer.
		raw_out = io.BytesIO()
		raw_err = io.BytesIO()

		class LegacyBufferStream:
			def __init__(self, binary_buffer: io.BytesIO) -> None:
				self.buffer = binary_buffer
				self.encoding = "ascii"
				self.line_buffering = False
				self.write_through = True

			def flush(self) -> None:
				self.buffer.flush()

		recorded_files: dict[str, tuple[str, int | None]] = {}

		class MemoryFileWriter:
			def write_text(self, destination: str, content: str, *, mode: int | None = None) -> None:
				recorded_files[str(destination)] = (content, mode)

			def write_json(
				self,
				destination: str,
				payload: object,
				*,
				mode: int | None = None,
				indent: int | None = 2,
				sort_keys: bool = True,
			) -> None:
				serialized = (
					json.dumps(
						payload,
						ensure_ascii=False,
						indent=indent,
						sort_keys=sort_keys,
					)
					+ "\n"
				)
				self.write_text(destination, serialized, mode=mode)

			def read_text(self, source_path: str) -> str:
				return recorded_files[str(source_path)][0]

		stream_env = FixedStreamEnvironment(
			stdout=LegacyBufferStream(raw_out),
			stderr=LegacyBufferStream(raw_err),
		)
		memory_writer = MemoryFileWriter()
		output_service = CommandOutput(streams=stream_env, file_writer=memory_writer)

		output_service.write_line(f"Merhaba {SAMPLE_WORD}")
		output_service.write_error(f"Uyari {SAMPLE_CITY}")
		output_service.write_json({"city": SAMPLE_CITY, "contact": SAMPLE_WORD})
		output_service.write_file("virtual.txt", f"{SAMPLE_WORD}\n")
		output_service.write_json_file("virtual.json", {"name": SAMPLE_WORD}, mode=0o600)

		self.assertFalse(raw_out.closed)
		self.assertFalse(raw_err.closed)
		out_lines = raw_out.getvalue().decode("utf-8").splitlines()
		self.assertEqual(out_lines[0], f"Merhaba {SAMPLE_WORD}")
		self.assertEqual(json.loads(out_lines[1]), {"city": SAMPLE_CITY, "contact": SAMPLE_WORD})
		self.assertEqual(raw_err.getvalue().decode("utf-8").strip(), f"Uyari {SAMPLE_CITY}")
		self.assertEqual(output_service.read_file("virtual.txt"), f"{SAMPLE_WORD}\n")
		self.assertEqual(json.loads(output_service.read_file("virtual.json")), {"name": SAMPLE_WORD})
		self.assertEqual(recorded_files["virtual.json"][1], 0o600)

		# Real Utf8FileWriter writes UTF-8 files even when LC_ALL=C is set.
		work_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
		real_writer = Utf8FileWriter()
		target_file = work_dir / f"rapor-{SAMPLE_WORD}.txt"
		with patch.dict(os.environ, {"LC_ALL": "C"}, clear=False):
			real_writer.write_text(target_file, f"{SAMPLE_WORD} - {SAMPLE_COUNTRY}\n")
		self.assertEqual(real_writer.read_text(target_file), f"{SAMPLE_WORD} - {SAMPLE_COUNTRY}\n")
		with open(_fs_bytes_path(target_file), "rb") as target_handle:
			self.assertEqual(target_handle.read(), f"{SAMPLE_WORD} - {SAMPLE_COUNTRY}\n".encode())

	def test_bound_click_entry_points_reconfigure_streams_for_help_and_errors(self) -> None:
		commands_module, _frappe_modules = self.load_commands()
		by_name = {cmd.name: cmd for cmd in commands_module.commands}
		surrogate_country = SAMPLE_WORD.encode().decode("ascii", errors="surrogateescape")

		with (
			patch.dict(os.environ, {"LC_ALL": "C", "LANG": "C"}, clear=False),
			_ascii_pipe_streams() as (ascii_stdout, ascii_stderr, captured),
			patch.object(sys, "stdout", ascii_stdout),
			patch.object(sys, "stderr", ascii_stderr),
		):
			cli_tokens = ["--help", "--country", surrogate_country]
			built_ctx = by_name["import-work-calendar"].make_context("import-work-calendar", cli_tokens)
			self.assertEqual(sys.stdout.encoding.lower(), "utf-8")
			self.assertEqual(sys.stderr.encoding.lower(), "utf-8")
			self.assertEqual(cli_tokens[2], SAMPLE_WORD)
			self.assertEqual(built_ctx.args[2], SAMPLE_WORD)

		self.assertIn(SAMPLE_COUNTRY.encode(), captured["stdout"])


if __name__ == "__main__":
	unittest.main()
