# SPDX-License-Identifier: MIT
"""Linked province and district address catalogue selection (CC-161)."""

import sys
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import frappe

from platform_core.shell.locale_text_search import collation_key, fold_search_text

DEFAULT_DISTRICT_CATALOGUE_DOCTYPE = "TRL District"
DEFAULT_DISTRICT_CATALOGUE_APP = "tr_localization"
ADDRESS_CATALOGUE_READY_KEY = "trl_address_catalogue_ready"
MAX_ADDRESS_CATALOGUE_ROWS = 2000

_THIS_MODULE = sys.modules[__name__]
_bound_runtime: Any = None


def bind_runtime(runtime_module: Any) -> None:
	"""Bind the `session_locale` module so `patch.object(session_locale, "frappe", ...)` applies here."""
	global _bound_runtime
	if _bound_runtime is None:
		_bound_runtime = runtime_module


def _runtime_owner() -> Any:
	if sys.modules.get(__name__) is _THIS_MODULE:
		return sys.modules.get("platform_core.shell.session_locale") or _bound_runtime
	return _bound_runtime or sys.modules.get("platform_core.shell.session_locale")


def _active_frappe() -> Any:
	owner = _runtime_owner()
	return getattr(owner, "frappe", frappe) if owner is not None else frappe


def _turkish_sort_key(place_name: str) -> tuple[tuple[int, int], ...]:
	return collation_key(place_name, "tr")


def _clean_place_name(raw_place: object) -> str:
	if not isinstance(raw_place, str):
		raise ValueError("The place name must be text.")
	return unicodedata.normalize("NFC", raw_place.strip())


def _same_place_name(first_place: str | None, second_place: str | None) -> bool:
	if not first_place or not second_place:
		return not first_place and not second_place
	return fold_search_text(first_place, "tr-TR") == fold_search_text(second_place, "tr-TR")


def _match_catalogue_entry(candidate: str, choices: Sequence[str]) -> str | None:
	cleaned = _clean_place_name(candidate)
	if not cleaned:
		return None
	folded = fold_search_text(cleaned, "tr-TR")
	for choice in choices:
		if fold_search_text(choice, "tr-TR") == folded:
			return choice
	return None


@dataclass(frozen=True, slots=True)
class ProvinceDistrictState:
	"""Linked province, loaded district options and active district choice (CC-161)."""

	province: str | None
	districts: tuple[str, ...]
	district: str | None = None

	@property
	def choices(self) -> tuple[dict[str, str], ...]:
		return tuple({"value": district_name, "label": district_name} for district_name in self.districts)

	def can_select(self, candidate_district: object) -> bool:
		if not isinstance(candidate_district, str) or not candidate_district.strip():
			return False
		return _match_catalogue_entry(candidate_district, self.districts) is not None


class AddressCatalogueProvider(Protocol):
	"""Service that reads enabled districts of a province from the local address catalogue."""

	def districts_for(self, province: str, *, user: str | None = None) -> Sequence[str]: ...


class SiteAddressCatalogueProvider:
	"""Read enabled province and district pairs from the current site's installed catalogue (CC-161)."""

	def __init__(
		self,
		doctype: str = DEFAULT_DISTRICT_CATALOGUE_DOCTYPE,
		*,
		app_name: str = DEFAULT_DISTRICT_CATALOGUE_APP,
	) -> None:
		if not isinstance(doctype, str) or not doctype.strip():
			raise TypeError("SiteAddressCatalogueProvider doctype must be a non-empty string.")
		if not isinstance(app_name, str) or not app_name.strip():
			raise TypeError("SiteAddressCatalogueProvider app_name must be a non-empty string.")
		self._doctype = doctype.strip()
		self._app_name = app_name.strip()

	def _site_conf(self):
		active_runtime = _active_frappe()
		site_conf = getattr(active_runtime, "conf", None)
		if hasattr(site_conf, "get"):
			return site_conf
		local_ctx = getattr(active_runtime, "local", None)
		local_conf = getattr(local_ctx, "conf", None)
		return local_conf if hasattr(local_conf, "get") else None

	def _is_module_closed(self) -> bool:
		site_conf = self._site_conf()
		closed = site_conf.get("closed_app_modules") if site_conf is not None else None
		return isinstance(closed, list) and self._app_name in closed

	def has_catalogue_doctype(self) -> bool:
		if self._is_module_closed():
			return False
		db = getattr(_active_frappe(), "db", None)
		if db is None or not hasattr(db, "exists"):
			return False
		return bool(db.exists("DocType", self._doctype))

	def is_catalogue_ready(self) -> bool:
		if not self.has_catalogue_doctype():
			return False
		site_conf = self._site_conf()
		if self._doctype == DEFAULT_DISTRICT_CATALOGUE_DOCTYPE and (
			site_conf is None or site_conf.get(ADDRESS_CATALOGUE_READY_KEY) is not True
		):
			return False
		return bool(_active_frappe().db.exists(self._doctype, {"enabled": 1}))

	@staticmethod
	def _collect_matching_rows(
		rows: Sequence[Any], cleaned_province: str
	) -> tuple[str | None, tuple[str, ...]]:
		canonical_province: str | None = None
		districts: list[str] = []
		seen_folded: set[str] = set()
		for row in rows:
			row_province = row.get("province") if isinstance(row, Mapping) else getattr(row, "province", None)
			row_district = row.get("district") if isinstance(row, Mapping) else getattr(row, "district", None)
			if not isinstance(row_province, str) or not isinstance(row_district, str):
				continue
			cleaned_row_province = _clean_place_name(row_province)
			if not _same_place_name(cleaned_row_province, cleaned_province):
				continue
			cleaned_district = _clean_place_name(row_district)
			if not cleaned_district:
				continue
			if canonical_province is None:
				canonical_province = cleaned_row_province
			folded_district = fold_search_text(cleaned_district, "tr-TR")
			if folded_district in seen_folded:
				continue
			seen_folded.add(folded_district)
			districts.append(cleaned_district)
		districts.sort(key=_turkish_sort_key)
		return canonical_province, tuple(districts)

	def resolve_province_districts(
		self, province: str, *, user: str | None = None
	) -> tuple[str | None, tuple[str, ...]]:
		cleaned_province = _clean_place_name(province)
		if not cleaned_province:
			return None, ()
		active_runtime = _active_frappe()
		active_user = user or getattr(getattr(active_runtime, "session", None), "user", None)
		if not active_user or active_user == "Guest":
			raise active_runtime.PermissionError(active_runtime._("Permission denied"))
		if not self.has_catalogue_doctype():
			return None, ()
		if not active_runtime.has_permission(self._doctype, "read", user=active_user):
			raise active_runtime.PermissionError(active_runtime._("Permission denied"))
		rows = active_runtime.get_list(
			self._doctype,
			filters={"province": cleaned_province, "enabled": 1},
			fields=["province", "district"],
			order_by="district asc, name asc",
			limit_page_length=MAX_ADDRESS_CATALOGUE_ROWS,
			user=active_user,
		)
		canonical_province, districts = self._collect_matching_rows(rows, cleaned_province)
		if not districts:
			fallback_rows = active_runtime.get_list(
				self._doctype,
				filters={"enabled": 1},
				fields=["province", "district"],
				order_by="district asc, name asc",
				limit_page_length=MAX_ADDRESS_CATALOGUE_ROWS,
				user=active_user,
			)
			canonical_province, districts = self._collect_matching_rows(fallback_rows, cleaned_province)
		return canonical_province, districts

	def districts_for(self, province: str, *, user: str | None = None) -> tuple[str, ...]:
		return self.resolve_province_districts(province, user=user)[1]


class ProvinceDistrictSelector:
	"""Link province and district selection using a constructor-injected catalogue provider (CC-161)."""

	def __init__(self, catalogue_provider: AddressCatalogueProvider | None = None) -> None:
		if catalogue_provider is not None and not callable(
			getattr(catalogue_provider, "districts_for", None)
		):
			raise TypeError(
				"ProvinceDistrictSelector needs a catalogue_provider with a districts_for() method."
			)
		self._catalogue_provider = (
			SiteAddressCatalogueProvider() if catalogue_provider is None else catalogue_provider
		)
		self._custom_provider = catalogue_provider is not None

	def is_catalogue_active(self) -> bool:
		ready_check = getattr(self._catalogue_provider, "is_catalogue_ready", None)
		if callable(ready_check):
			return bool(ready_check())
		return self._custom_provider

	@staticmethod
	def _normalise_districts(raw_districts: Sequence[str]) -> tuple[str, ...]:
		districts: list[str] = []
		seen_folded: set[str] = set()
		for entry in raw_districts:
			cleaned_district = _clean_place_name(entry)
			if not cleaned_district:
				continue
			folded_district = fold_search_text(cleaned_district, "tr-TR")
			if folded_district in seen_folded:
				continue
			seen_folded.add(folded_district)
			districts.append(cleaned_district)
		districts.sort(key=_turkish_sort_key)
		return tuple(districts)

	def districts_for(self, province: object, *, user: str | None = None) -> tuple[str, ...]:
		if province is None:
			return ()
		cleaned_province = _clean_place_name(province)
		if not cleaned_province:
			return ()
		raw_districts = self._catalogue_provider.districts_for(cleaned_province, user=user)
		return self._normalise_districts(raw_districts)

	def change_province(
		self,
		province: object,
		*,
		previous: ProvinceDistrictState | None = None,
		user: str | None = None,
	) -> ProvinceDistrictState:
		if previous is not None and not isinstance(previous, ProvinceDistrictState):
			raise TypeError("previous must be a ProvinceDistrictState or None.")
		if province is None:
			return ProvinceDistrictState(province=None, districts=(), district=None)
		cleaned_province = _clean_place_name(province)
		if not cleaned_province:
			return ProvinceDistrictState(province=None, districts=(), district=None)
		resolver = getattr(self._catalogue_provider, "resolve_province_districts", None)
		if callable(resolver):
			canonical_province, raw_districts = resolver(cleaned_province, user=user)
			resolved_province = canonical_province or cleaned_province
			loaded_districts = self._normalise_districts(raw_districts)
		else:
			resolved_province = cleaned_province
			loaded_districts = self.districts_for(cleaned_province, user=user)
		retained_district = None
		if (
			previous is not None
			and previous.province is not None
			and _same_place_name(previous.province, resolved_province)
			and previous.district
		):
			retained_district = _match_catalogue_entry(previous.district, loaded_districts)
		return ProvinceDistrictState(
			province=resolved_province,
			districts=loaded_districts,
			district=retained_district,
		)

	def select_district(
		self,
		current: ProvinceDistrictState | str,
		district: object,
		*,
		user: str | None = None,
	) -> ProvinceDistrictState:
		if isinstance(current, ProvinceDistrictState):
			state = current
		elif isinstance(current, str):
			state = self.change_province(current, user=user)
		else:
			raise TypeError("current must be a ProvinceDistrictState or a province name.")
		if not state.province:
			raise ValueError("Select a province before choosing a district.")
		cleaned_district = _clean_place_name(district)
		if not cleaned_district:
			raise ValueError("The district name must not be empty.")
		matched_district = _match_catalogue_entry(cleaned_district, state.districts)
		if matched_district is None:
			raise ValueError("The selected district does not belong to the selected province.")
		return ProvinceDistrictState(
			province=state.province,
			districts=state.districts,
			district=matched_district,
		)
