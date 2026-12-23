# SPDX-License-Identifier: MIT
"""G-150: add the list index of “Reseller Customer Link” on upgraded sites."""

from platform_core.reseller.doctype.reseller_customer_link import reseller_customer_link


def execute():
	reseller_customer_link.on_doctype_update()
