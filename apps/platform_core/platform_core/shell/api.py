"""Public functions of the shell module for other platform_core modules (dev/module-boundaries.json)."""

from platform_core.shell.bootstrap import get_bootstrap
from platform_core.shell.cache import BOOTSTRAP_KEY_PREFIX, forget_user_bootstrap
from platform_core.shell.session_locale import (
	FieldSensitivityPolicy,
	FieldSensitivityRule,
	IdentityTailFormatter,
	IdentityViewMasker,
	RoleReader,
	SessionRoleReader,
	SiteFieldSensitivityPolicy,
	StaticFieldSensitivityPolicy,
	fold_search_text,
	mask_identity_for_view,
	parse_locale_number,
	search_text_matches,
)

__all__ = [
	"BOOTSTRAP_KEY_PREFIX",
	"FieldSensitivityPolicy",
	"FieldSensitivityRule",
	"IdentityTailFormatter",
	"IdentityViewMasker",
	"RoleReader",
	"SessionRoleReader",
	"SiteFieldSensitivityPolicy",
	"StaticFieldSensitivityPolicy",
	"fold_search_text",
	"forget_user_bootstrap",
	"get_bootstrap",
	"mask_identity_for_view",
	"parse_locale_number",
	"search_text_matches",
]
