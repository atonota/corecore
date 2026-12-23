# SPDX-License-Identifier: MIT
"""G-132: give a surrogate ID to the User, Contact and Employee records of an upgraded site."""

from platform_core import record_identity


def execute():
	record_identity.ensure()
