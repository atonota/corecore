# SPDX-License-Identifier: MIT
"""CC-P240: check archives by their unpacked size and pass uploads to a virus scanner.

A ZIP archive, and the Office files built on it (xlsx, docx, pptx, ods, odt), can be small on disk
and very large once unpacked. `ArchiveInspector` reads only the table of contents of the archive
(the central directory). It never unpacks a member to disk or to memory. It refuses an archive
whose declared unpacked size, member count or compression ratio is over the site limits.

The limits come from the site configuration (`frappe.conf`, so `site_config.json` or the shared
bench configuration). DevOps sets them like this:

```json
"upload_archive_limits": {
	"max_uncompressed_bytes": 209715200,
	"max_entries": 10000,
	"max_ratio": 100,
	"ratio_min_uncompressed_bytes": 1048576
}
```

A missing or invalid value uses the product default below. The ratio limit applies only when the
unpacked size is over `ratio_min_uncompressed_bytes`, so a small file of repeated text still passes.

Only the table of contents is read, so some things are not seen: members that have only a local
header, an earlier central directory, archives inside the archive and archives hidden in other
file types. A real scanner covers those.

A virus scanner comes from an app. The app registers its class in its own `hooks.py`:

```python
upload_malware_scanners = {"<registered name>": "my_app.scanner.MyScanner"}
```

The class extends `MalwareScanner`. The site selects it in its configuration:

```json
"upload_malware_scanner": "<registered name>"
```

or, with settings for the scanner, `{"backend": "<registered name>", "...": "..."}`.
No scanner selected means no scan, so the behaviour before CC-P240 continues. A selected scanner
that is not registered, fails or cannot be reached refuses the upload.

`UploadContentGuard` runs these checks on uploads made during a web request, like its type check.
Files a background job or the console saves are not checked here.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import frappe

ARCHIVE_LIMITS_SETTING = "upload_archive_limits"
SCANNER_SETTING = "upload_malware_scanner"
SCANNER_HOOK = "upload_malware_scanners"
ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06")

DEFAULT_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
DEFAULT_MAX_ENTRIES = 10_000
DEFAULT_MAX_RATIO = 100
DEFAULT_RATIO_MIN_UNCOMPRESSED_BYTES = 1024 * 1024


@dataclass(frozen=True)
class ArchiveLimits:
	"""Upper bounds for one archive. The ratio is the unpacked size over the archive size."""

	max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES
	max_entries: int = DEFAULT_MAX_ENTRIES
	max_ratio: int = DEFAULT_MAX_RATIO
	ratio_min_uncompressed_bytes: int = DEFAULT_RATIO_MIN_UNCOMPRESSED_BYTES


@dataclass(frozen=True)
class ScanVerdict:
	"""The answer of a scanner. `threat` names what was found when `clean` is false."""

	clean: bool
	threat: str | None = None


class UploadScreeningError(ValueError):
	"""Base error of the archive check and the virus scan."""

	def __init__(self, reason: str):
		super().__init__(reason)
		self.reason = reason


class ArchiveLimitError(UploadScreeningError):
	"""The archive is over a limit ('size', 'entries', 'ratio') or cannot be read ('unreadable')."""


class MalwareFoundError(UploadScreeningError):
	"""The scanner found harmful content."""


class ScannerUnavailableError(UploadScreeningError):
	"""The site selected a scanner, but it is not registered, not set up or did not answer."""


class MalwareScanner:
	"""Base class of a virus scanner an app registers under `upload_malware_scanners`."""

	def __init__(self, settings: Mapping | None = None):
		self.settings = dict(settings or {})

	def scan(self, file_name: str, content: bytes) -> ScanVerdict:
		"""Scan the bytes and return a verdict. Raise any error when the scanner cannot answer."""
		raise NotImplementedError


def _positive_int(configured, default: int) -> int:
	if isinstance(configured, bool) or not isinstance(configured, int | float) or configured <= 0:
		return default
	return int(configured)


def _site_conf() -> Mapping:
	conf = getattr(frappe, "conf", None)
	try:
		return conf if isinstance(conf, Mapping) else dict(conf or {})
	except (TypeError, ValueError, RuntimeError):
		return {}


class SiteArchiveLimits:
	"""Archive limits read from the site configuration, with the product defaults as fallback."""

	def __init__(self, conf_reader: Callable[[], Mapping] | None = None):
		self._conf_reader = conf_reader or _site_conf

	def limits(self) -> ArchiveLimits:
		setting = self._conf_reader().get(ARCHIVE_LIMITS_SETTING)
		if not isinstance(setting, Mapping):
			return ArchiveLimits()
		return ArchiveLimits(
			max_uncompressed_bytes=_positive_int(
				setting.get("max_uncompressed_bytes"), DEFAULT_MAX_UNCOMPRESSED_BYTES
			),
			max_entries=_positive_int(setting.get("max_entries"), DEFAULT_MAX_ENTRIES),
			max_ratio=_positive_int(setting.get("max_ratio"), DEFAULT_MAX_RATIO),
			ratio_min_uncompressed_bytes=_positive_int(
				setting.get("ratio_min_uncompressed_bytes"), DEFAULT_RATIO_MIN_UNCOMPRESSED_BYTES
			),
		)


class SiteMalwareScanner:
	"""The scanner the site selected, built from the class an app registered, or `None`."""

	def __init__(
		self,
		conf_reader: Callable[[], Mapping] | None = None,
		hooks_reader: Callable[[str], object] | None = None,
		class_loader: Callable[[str], object] | None = None,
	):
		self._conf_reader = conf_reader or _site_conf
		self._hooks_reader = hooks_reader
		self._class_loader = class_loader

	def _registered(self) -> dict[str, str]:
		reader = self._hooks_reader or frappe.get_hooks
		declared = reader(SCANNER_HOOK) or {}
		if not isinstance(declared, Mapping):
			raise ScannerUnavailableError("misconfigured")
		registered = {}
		for name, paths in declared.items():
			path = paths[-1] if isinstance(paths, list | tuple) and paths else paths
			if isinstance(path, str):
				registered[name] = path
		return registered

	def scanner(self) -> MalwareScanner | None:
		setting = self._conf_reader().get(SCANNER_SETTING)
		if setting in (None, "", {}):
			return None
		if isinstance(setting, str):
			name, settings = setting, {}
		elif isinstance(setting, Mapping) and isinstance(setting.get("backend"), str):
			name, settings = setting["backend"], dict(setting)
		else:
			raise ScannerUnavailableError("misconfigured")
		path = self._registered().get(name)
		if not path:
			raise ScannerUnavailableError("unregistered")
		loader = self._class_loader or frappe.get_attr
		try:
			scanner_class = loader(path)
		except Exception as error:
			raise ScannerUnavailableError("misconfigured") from error
		if not (isinstance(scanner_class, type) and issubclass(scanner_class, MalwareScanner)):
			raise ScannerUnavailableError("misconfigured")
		try:
			return scanner_class(settings=settings)
		except Exception as error:
			raise ScannerUnavailableError("misconfigured") from error


class ArchiveInspector:
	"""Reads the table of contents of a ZIP archive and compares it with the limits."""

	@staticmethod
	def is_archive(content: bytes) -> bool:
		return content.startswith(ZIP_SIGNATURES)

	def check(self, content: bytes, limits: ArchiveLimits) -> None:
		if not self.is_archive(content):
			return
		try:
			# ZipFile reads only the central directory here. No member is opened or unpacked.
			with zipfile.ZipFile(io.BytesIO(content)) as archive:
				members = archive.infolist()
		except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, EOFError, OSError) as error:
			raise ArchiveLimitError("unreadable") from error
		if len(members) > limits.max_entries:
			raise ArchiveLimitError("entries")
		unpacked = sum(member.file_size for member in members)
		if unpacked > limits.max_uncompressed_bytes:
			raise ArchiveLimitError("size")
		if unpacked > limits.ratio_min_uncompressed_bytes and unpacked > limits.max_ratio * max(
			len(content), 1
		):
			raise ArchiveLimitError("ratio")


class UploadScreening:
	"""Runs the archive check, then the selected scanner, on the bytes of one upload."""

	def __init__(self, limits_source, scanner_source, archive_inspector: ArchiveInspector | None = None):
		if not callable(getattr(limits_source, "limits", None)):
			raise TypeError("limits_source must provide a limits() method.")
		if not callable(getattr(scanner_source, "scanner", None)):
			raise TypeError("scanner_source must provide a scanner() method.")
		self._limits_source = limits_source
		self._scanner_source = scanner_source
		self._archive_inspector = archive_inspector or ArchiveInspector()

	def screen(self, file_name: str, content: bytes) -> None:
		self._archive_inspector.check(content, self._limits_source.limits())
		scanner = self._scanner_source.scanner()
		if scanner is None:
			return
		try:
			verdict = scanner.scan(file_name, content)
		except Exception as error:
			raise ScannerUnavailableError("failed") from error
		if not isinstance(verdict, ScanVerdict):
			raise ScannerUnavailableError("failed")
		if verdict.clean is not True:
			raise MalwareFoundError(verdict.threat or "malware")
