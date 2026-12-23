# SPDX-License-Identifier: AGPL-3.0
from frappe import _

no_cache = 1


def get_context(context):
	# G-79: Keycloak sends the person here after the email link. The next step is the sign-in.
	context.no_cache = 1
	context.title = _("Sign in to start your trial", context="press_tr")
