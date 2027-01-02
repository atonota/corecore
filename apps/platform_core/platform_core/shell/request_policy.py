"""Validate shell query parameters before applying the read policy."""

from typing import Literal

import frappe
from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as QueryValidationError

FRAMEWORK_PARAMETERS = {"cmd", "_lang"}


class BootstrapQuery(BaseModel):
	model_config = ConfigDict(extra="forbid")


class MetadataQuery(BootstrapQuery):
	doctype: str
	surface: Literal["web", "mobile"] = "web"
	purpose: Literal["display", "export"] = "display"


class RequiredCheckQuery(MetadataQuery):
	"""CC-79: the form values arrive as a JSON object, or as its text in a form-encoded request."""

	values: dict | str


class NumberQuery(MetadataQuery):
	fieldname: str = Field(max_length=140)
	number: str = Field(max_length=64)


class CalculationQuery(MetadataQuery):
	"""CC-84: the form values arrive as a JSON object, or as its text in a form-encoded request."""

	values: dict | str


class PublicPageQuery(BootstrapQuery):
	"""CC-P618: public page publication accepts only `route` and optional `language`."""

	route: object = Field(default="", description="Public route slug of the published page.")
	language: object = Field(default=None, description="Optional open BCP 47 language tag.")


class PublicPageListingQuery(BootstrapQuery):
	"""CC-P619: the public Listing Page accepts only a parent route, a language and a window."""

	prefix: object = Field(default="", description="Optional parent route whose child pages are listed.")
	language: object = Field(default=None, description="Optional open BCP 47 language tag.")
	start: object = Field(default=0, description="Zero-based index of the first summary.")
	page_length: object = Field(default=20, description="Number of summaries, from 1 to 50.")


def validate_query(schema: type[BootstrapQuery]) -> None:
	query = {key: value for key, value in frappe.form_dict.items() if key not in FRAMEWORK_PARAMETERS}
	try:
		schema.model_validate(query)
		return
	except QueryValidationError:
		pass
	frappe.throw(
		frappe._("The request has invalid parameters.", context="shell.request"),
		frappe.ValidationError,
	)
