# SPDX-License-Identifier: MIT
"""Apply the active membership constraint to sites with an unchanged DocType."""

from platform_core.identity.membership_uniqueness import ensure


def execute():
	ensure()
