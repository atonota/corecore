"""Public functions of the shell module for other platform_core modules (dev/module-boundaries.json)."""

from platform_core.shell.bootstrap import get_bootstrap
from platform_core.shell.cache import BOOTSTRAP_KEY_PREFIX, forget_user_bootstrap
from platform_core.shell.session_locale import (
	AddressCatalogueProvider,
	FieldSensitivityPolicy,
	FieldSensitivityRule,
	IdentityTailFormatter,
	IdentityViewMasker,
	ProvinceDistrictSelector,
	ProvinceDistrictState,
	RoleReader,
	SessionRoleReader,
	SiteAddressCatalogueProvider,
	SiteFieldSensitivityPolicy,
	StaticFieldSensitivityPolicy,
	fold_search_text,
	format_locale_money,
	mask_identity_for_view,
	parse_locale_date,
	parse_locale_number,
	search_text_matches,
)

__all__ = [
	"AddressCatalogueProvider",
	"BOOTSTRAP_KEY_PREFIX",
	"FieldSensitivityPolicy",
	"FieldSensitivityRule",
	"IdentityTailFormatter",
	"IdentityViewMasker",
	"ProvinceDistrictSelector",
	"ProvinceDistrictState",
	"RoleReader",
	"SessionRoleReader",
	"SiteAddressCatalogueProvider",
	"SiteFieldSensitivityPolicy",
	"StaticFieldSensitivityPolicy",
	"fold_search_text",
	"forget_user_bootstrap",
	"format_locale_money",
	"get_bootstrap",
	"mask_identity_for_view",
	"parse_locale_date",
	"parse_locale_number",
	"search_text_matches",
]
