# SPDX-License-Identifier: AGPL-3.0
"""Commercial MCP server of press_tr (G-27).

The server runs beside Press's own `press.mcp.handler`. Its route is
`/api/method/press_tr.mcp.serve_request`. It accepts a request only when all of these hold:

- Press MCP is enabled (`Press Settings.enable_mcp`).
- The caller is the separate service account named in the site config key
  `press_tr_mcp_service_user`. The account is a System User with the System Manager role.
- The request comes from a network in the site config key `press_tr_mcp_allowed_networks`.
  An empty list refuses every request.

Every call, including a refused one, is written to the `PTR MCP Call` history.
"""

import frappe
import frappe_mcp

from press_tr.mcp import access, history

mcp = frappe_mcp.MCP("press-tr-mcp")


# access.check_request is the permission check: only the service account, only from an allowed network.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def serve_request():
	"""Check the caller, then pass the request to the MCP server.

	This does what frappe_mcp's `register()` does, but the AI readiness gate can see the endpoint.
	"""
	from werkzeug import Response

	try:
		access.check_request()
	except frappe.AuthenticationError as error:
		history.record_refusal(str(error))
		raise

	# Importing the module registers the tools on `mcp`.
	import press_tr.mcp.tools  # noqa: F401

	return mcp.handle(frappe.request, Response())
