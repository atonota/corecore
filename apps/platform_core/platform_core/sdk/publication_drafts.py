# SPDX-License-Identifier: MIT
"""CC-P758 (Utopia HYB-GEN05): pure derivation of separate portal, listing and single page drafts.

Model fields stay private by default. Only fields listed for public pages reach the listing and single
drafts. The portal draft stays bound to one non-public role and never becomes a public page.
"""

from __future__ import annotations

import json
import re

from platform_core.sdk.model_event_tools import ModelContractSource

PUBLIC_ROLES = frozenset({"", "Guest", "All"})
PAGE_TEMPLATE = "Markdown"


def _slug(doctype: str) -> str:
	return re.sub(r"[^a-z0-9]+", "-", doctype.lower()).strip("-")


def _page(kind: str, source: ModelContractSource, fields: list[str], route: str) -> dict[str, object]:
	content = "\n".join(f"- {name}" for name in fields)
	values = {
		"doctype": "Web Page",
		"title": f"{source.doctype} {kind}",
		"route": route,
		"published": 0,
		"content_type": "Page Builder",
		"dynamic_template": 0,
		"page_blocks": [
			{"web_template": PAGE_TEMPLATE, "web_template_values": json.dumps({"content": content})}
		],
	}
	return {"kind": kind, "audience": "public", "fields": fields, "values": values}


def derive_publication_drafts(
	source: ModelContractSource, public_fields: tuple[str, ...], portal_role: str
) -> dict[str, dict[str, object]]:
	"""Return unpublished portal, listing and single drafts with separate field sets."""
	if portal_role.strip() in PUBLIC_ROLES:
		raise PermissionError("Portal drafts need a signed-in role, not a public role.")
	safe = [f.fieldname for f in source.fields if not f.sensitive]
	public = [name for name in safe if name in set(public_fields)]
	slug = _slug(source.doctype)
	portal_values = {
		"title": source.doctype,
		"route": f"/{slug}",
		"reference_doctype": source.doctype,
		"role": portal_role,
		"enabled": 0,
	}
	return {
		"portal": {"kind": "portal", "audience": portal_role, "fields": safe, "values": portal_values},
		"listing": _page("listing", source, public, f"{slug}-list"),
		"single": _page("single", source, public, f"{slug}-detail"),
	}


def approve_publication(kind: str, *, approved_by_human: bool, can_publish: bool) -> dict[str, int]:
	"""Return the publish switch for one draft; refuse without a permitted human approval."""
	if approved_by_human is not True or not can_publish:
		raise PermissionError("Publishing needs approval from a permitted person.")
	return {"enabled": 1} if kind == "portal" else {"published": 1}
