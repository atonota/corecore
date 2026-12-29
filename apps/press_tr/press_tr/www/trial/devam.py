# SPDX-License-Identifier: AGPL-3.0
from frappe import _

from press_tr import public_seo

no_cache = 1


def get_context(context):
	# G-79: Keycloak sends the person here after the email link. The next step is the sign-in.
	context.no_cache = 1
	context.title = _("Sign in to start your trial", context="press_tr")
	# CC-P313: canonical, hreflang and structured data of the page language.
	public_seo.fill(context, "/trial/devam")
