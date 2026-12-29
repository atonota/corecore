# SPDX-License-Identifier: AGPL-3.0
"""Sitemap of the Press host with language links (CC-P313).

This file replaces the stock sitemap, the way the status pages replace the stock pages. The stock
entries stay. The status pages leave the list, and each public page lists its language addresses.
"""

from frappe.www import sitemap as stock_sitemap

from press_tr import public_seo

no_cache = 1
base_template_path = "press_tr/www/sitemap.xml"


def get_context(context):
	links = public_seo.merge_sitemap(stock_sitemap.get_context(context)["links"])
	return {"sitemap_xml": public_seo.sitemap_xml(links)}
