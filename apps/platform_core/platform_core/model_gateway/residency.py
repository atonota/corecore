# SPDX-License-Identifier: MIT
"""Keep model requests in the regions that the company chose (CC-128).

The company policy lists the allowed regions in the site config key
``ai_data_regions``. Each deployment-approved endpoint in
``model_gateway_endpoints`` declares its region with a ``region`` entry.

Without a company policy the gateway routes as before. With a policy, an
endpoint is used only when its declared region is allowed. An endpoint
without a region is never used. When no endpoint of the route is in an
allowed region, the request is refused. It never falls back to another region.

CC-P270: the organization's data region (``data_region``, see ``platform_core.data_region``)
narrows the allowed regions to that one region. ``ai_data_regions`` can only narrow it further:
a policy that does not list the data region allows no endpoint at all.
"""

from collections.abc import Callable

import frappe

from platform_core import data_region
from platform_core.model_gateway.policy import Denied

POLICY_KEY = "ai_data_regions"
ENDPOINTS_KEY = "model_gateway_endpoints"
DATA_REGION_KEY = data_region.SETTING
MAX_REGION_LENGTH = 64


def _region(code):
	"""Return a normalized region code, or None when the entry is not one."""
	if not isinstance(code, str):
		return None
	cleaned = code.strip().lower()
	if not cleaned or len(cleaned) > MAX_REGION_LENGTH or not cleaned.isascii():
		return None
	return cleaned


def _site_config(key):
	# Each key is read by its literal name, so the deployment settings scan can list it.
	if key == POLICY_KEY:
		return frappe.conf.get("ai_data_regions")
	if key == ENDPOINTS_KEY:
		return frappe.conf.get("model_gateway_endpoints")
	if key == DATA_REGION_KEY:
		# Only the site's own file names the data region, never the common file of the bench.
		return data_region.configured_value()
	return None


class RegionPolicy:
	"""Resolve the company's allowed regions and the region of each endpoint."""

	def __init__(self, config_reader: Callable[[str], object] | None = None):
		if config_reader is not None and not callable(config_reader):
			raise TypeError("RegionPolicy config_reader must be callable.")
		self._read = config_reader or _site_config

	def data_region(self):
		"""Return the organization's data region, or None when it set none."""
		configured = self._read(DATA_REGION_KEY)
		if configured in (None, ""):
			return None
		region = data_region.normalize(configured)
		if region is None:
			raise Denied(503, "region_policy_invalid")
		return region

	def allowed(self):
		"""Return the allowed regions, or None when the company set no policy."""
		home = self.data_region()
		configured = self._read(POLICY_KEY)
		if configured is None:
			return None if home is None else frozenset({home})
		if not isinstance(configured, (list, tuple)) or not configured:
			raise Denied(503, "region_policy_invalid")
		regions = [_region(entry) for entry in configured]
		if any(region is None for region in regions):
			raise Denied(503, "region_policy_invalid")
		regions = frozenset(regions)
		return regions if home is None else regions & {home}

	def region_of(self, url):
		"""Return the declared region of an approved endpoint, or None."""
		endpoints = self._read(ENDPOINTS_KEY)
		if not isinstance(endpoints, dict) or not isinstance(url, str):
			return None
		setting = endpoints.get(url)
		if not isinstance(setting, dict):
			return None
		return _region(setting.get("region"))

	def permits(self, url, allowed=None):
		"""Return True when a request may go to this endpoint."""
		allowed = self.allowed() if allowed is None else allowed
		if allowed is None:
			return True
		return self.region_of(url) in allowed

	def restrict(self, targets):
		"""Keep only the targets in an allowed region. Refuse when none is left."""
		allowed = self.allowed()
		if allowed is None:
			return list(targets)
		kept = [target for target in targets if self.permits(target.base_url, allowed)]
		if not kept:
			raise Denied(503, "region_unavailable")
		return kept
