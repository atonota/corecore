# SPDX-License-Identifier: MIT
"""CC-54: the manifest service is an object and takes its clock through the constructor.

Each case builds its own service and its own clock. The endpoint is called the way Frappe calls it,
so the tests also check the wiring in `api/app_modules.py`.
"""

from datetime import datetime, timedelta, timezone
from inspect import unwrap
from unittest import TestCase
from unittest.mock import MagicMock, patch

from platform_core.api.app_modules import get_manifest, manifest_service
from platform_core.shell.app_modules import AppManifestService, MissingClockError, SystemClock

ISTANBUL = timezone(timedelta(hours=3))


class FixedClock:
	"""Test double. It always returns the same instant and counts the calls."""

	def __init__(self, instant: datetime) -> None:
		self.instant = instant
		self.calls = 0

	def now(self) -> datetime:
		self.calls += 1
		return self.instant


def _site_patches():
	return (
		patch("platform_core.api.app_modules.require_session"),
		patch("platform_core.api.app_modules.app_tool_references", return_value={}),
		patch("platform_core.shell.app_modules.frappe.get_installed_apps", return_value=["sample"]),
		patch("platform_core.shell.app_modules.frappe.get_hooks", return_value=[]),
	)


class TestFixedClockObject(TestCase):
	"""CC-54-A: the operation uses the time of the given clock object."""

	def test_cc_54_a_endpoint_uses_the_injected_fixed_clock(self):
		clock = FixedClock(datetime(2026, 12, 23, 12, 30, tzinfo=ISTANBUL))
		session, tools, installed, hooks = _site_patches()
		with (
			session,
			tools,
			installed,
			hooks,
			patch(
				"platform_core.api.app_modules.manifest_service",
				side_effect=lambda: AppManifestService(clock),
			),
			patch("platform_core.api.app_modules.frappe") as api_frappe,
			patch("platform_core.shell.app_modules.SystemClock.now") as system_now,
		):
			manifest = unwrap(get_manifest)()

		self.assertEqual(set(manifest), {"apps", "closed_apps", "extension_slots", "version"})
		api_frappe.local.response_headers.__setitem__.assert_called_once_with(
			"X-Manifest-Generated-At", "2026-12-23T09:30:00+00:00"
		)
		self.assertEqual(clock.calls, 1)
		system_now.assert_not_called()
		self.assertEqual(
			manifest["apps"], [{"name": "sample", "screens": [], "help_topics": [], "tools": []}]
		)

	def test_cc_54_a_clock_must_return_an_aware_instant(self):
		service = AppManifestService(FixedClock(datetime(2026, 12, 23, 12, 30)))
		with (
			patch("platform_core.shell.app_modules.frappe.get_installed_apps") as installed,
			self.assertRaises(ValueError),
		):
			service.read({})
		installed.assert_not_called()

	def test_cc_54_a_production_wiring_uses_the_system_clock(self):
		service = manifest_service()
		self.assertIsInstance(service, AppManifestService)
		self.assertIsInstance(service._clock, SystemClock)
		self.assertEqual(SystemClock().now().utcoffset(), timedelta(0))


class TestMissingClockService(TestCase):
	"""CC-54-B: without a clock the service fails. It never switches to the system time."""

	def test_cc_54_b_missing_clock_is_rejected_without_system_time(self):
		for missing in (None, object(), MagicMock(spec=[])):
			with (
				self.subTest(clock=missing),
				patch("platform_core.shell.app_modules.datetime") as system_datetime,
				self.assertRaises(MissingClockError),
			):
				AppManifestService(missing)
			system_datetime.now.assert_not_called()

	def test_cc_54_b_endpoint_fails_when_the_clock_is_missing(self):
		session, tools, installed, hooks = _site_patches()
		with (
			session,
			tools,
			installed as installed_apps,
			hooks,
			patch("platform_core.api.app_modules.SystemClock", return_value=None),
			patch("platform_core.shell.app_modules.datetime") as system_datetime,
			self.assertRaises(MissingClockError),
		):
			unwrap(get_manifest)()
		system_datetime.now.assert_not_called()
		installed_apps.assert_not_called()

	def test_cc_54_b_service_needs_the_clock_argument(self):
		with self.assertRaises(TypeError):
			AppManifestService()
		self.assertTrue(issubclass(MissingClockError, TypeError))
