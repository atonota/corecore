# SPDX-License-Identifier: MIT
"""CC-P464: the manifest version a client may require from `get_manifest`.

A client that names no version reads the current shape. A client may name a version it needs.
The server builds only the versions it supports. Any other version is refused with a clear error,
so a newer client never reads an older shape by mistake.
"""

import frappe
from frappe import _

CURRENT_MANIFEST_VERSION = 1
SUPPORTED_MANIFEST_VERSIONS = (1,)


class UnsupportedManifestVersion(frappe.ValidationError):
	"""The client requires a manifest version this server cannot build."""

	http_status_code = 400


def required_manifest_version(version) -> int:
	"""Return the manifest version to build. None means the client has no requirement.

	The version arrives as text from a query string or as a number from a JSON body.
	"""
	if version is None:
		return CURRENT_MANIFEST_VERSION
	if isinstance(version, int) and not isinstance(version, bool):
		requested = str(version)
	elif isinstance(version, str):
		requested = version.strip()
	else:
		requested = None
	for supported in SUPPORTED_MANIFEST_VERSIONS:
		if requested == str(supported):
			return supported
	supported_text = ", ".join(str(supported) for supported in SUPPORTED_MANIFEST_VERSIONS)
	frappe.throw(
		_("Manifest version {0} is not supported. Supported versions: {1}.").format(
			repr(version) if requested is None else repr(requested), supported_text
		),
		UnsupportedManifestVersion,
		title=_("Unsupported manifest version"),
	)
