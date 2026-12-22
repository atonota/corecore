# SPDX-License-Identifier: AGPL-3.0
"""Replay one minute of check_tenant_session calls from one tenant server (AJA-3138, G-18).

The script runs Frappe's real rate_limit decorator twice: with the old key (request IP only) and
with the current key ("<ip>:<site>"). Redis is replaced by a dictionary and no network is used.
Each line reports how many checks Press refused. A refused check ends a valid support session.

Run inside a Press bench Python, from apps/press_tr/tests:
    python -B measure_support_rate_limit.py
"""

import inspect
import json
import time
from unittest.mock import patch

import frappe
import frappe.rate_limiter

from press_tr.api import support

LIMIT = 1200
SERVER_IP = "198.18.0.20"
# (sites on one tenant server, checks per site in one minute)
SCENARIOS = ((1, 600), (1, 1200), (2, 700), (3, 600), (5, 300), (10, 200), (20, 100))


class MemoryCache:
	def __init__(self):
		self.values = {}

	def make_key(self, key):
		return f"press.localhost|{key}".encode()

	def get(self, key):
		return self.values.get(key)

	def setex(self, key, seconds, count):
		self.values[key] = count

	def incrby(self, key, amount):
		self.values[key] = self.values.get(key, 0) + amount
		return self.values[key]


class Refused(Exception):
	pass


def replay(endpoint, sites, per_site):
	framework = frappe.rate_limiter.frappe
	framework.cache = MemoryCache()
	refused = 0
	started = time.perf_counter()
	# Requests of all sites arrive interleaved, as they do on a shared server.
	for _attempt in range(per_site):
		for index in range(sites):
			site = f"site-{index}.example.test"
			framework.form_dict = frappe._dict(session_key="k" * 43, site=site)
			try:
				endpoint(session_key="k" * 43, site=site)
			except Refused:
				refused += 1
	elapsed = time.perf_counter() - started
	return refused, elapsed * 1_000_000 / (sites * per_site)


def main():
	old = frappe.rate_limiter.rate_limit(limit=LIMIT, seconds=60)(
		inspect.unwrap(support.check_tenant_session)
	)
	rows = []
	with (
		patch.object(frappe.rate_limiter, "frappe") as framework,
		patch.object(frappe.rate_limiter, "_", side_effect=str),
		patch.object(support.service, "check_tenant_session", return_value={}),
	):
		framework.request.method = "POST"
		framework.local.request_ip = SERVER_IP

		def refuse(*args):
			raise Refused

		framework.throw.side_effect = refuse
		for sites, per_site in SCENARIOS:
			old_refused = replay(old, sites, per_site)[0]
			new_refused, micros = replay(support.check_tenant_session, sites, per_site)
			rows.append(
				{
					"sites": sites,
					"checks_per_site": per_site,
					"total": sites * per_site,
					"refused_ip_key": old_refused,
					"refused_site_key": new_refused,
					"limiter_us_per_call": round(micros, 1),
				}
			)
	print(json.dumps({"frappe": frappe.__version__, "limit_per_minute": LIMIT, "rows": rows}, indent=1))


if __name__ == "__main__":
	main()
