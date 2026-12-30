"""Trim guest API error bodies to a generic message and a public error type (AJA-5431).

The framework's error body can carry the traceback line, the internal exception
class name and message keys that contain the framework name. A visitor without a
session gets only a generic text for the HTTP status; the status code is kept.
The text is in "error" (v1) or in "errors[].message" (v2).

The API contracts let clients recognise an error by `exc_type` (v1) or `type`
(v2), and the identity sync service relies on it. So a type stays only when it
is in PUBLIC_ERROR_TYPES. Every other type is dropped. A type that names a
vendor product is not in the list either; the client then uses the status code.
A standard OAuth error code in "error" stays too, because OAuth clients read it.
Signed-in users keep the full body, so their error flow does not change.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, TypeVar

import frappe
from frappe import _

from platform_core.sdk.grapheme import GraphemeSegmenter
from platform_core.time_values import CalendarDay

if TYPE_CHECKING:
	from werkzeug.wrappers import Response

GUEST_USERS = frozenset({"", "Guest"})
# CC-P372: this endpoint builds its Responses error object from fixed codes and messages only.
# Responses clients read its "type" and "param" keys, so a signed-in caller gets it unchanged.
RESPONSES_ERROR_PATH = "/api/method/platform_core.api.model.responses"
RESPONSES_ERROR_KEYS = frozenset({"message", "type", "code", "param"})

# Generic error types that the API contracts name for any endpoint.
GENERIC_ERROR_TYPES = frozenset(
	{
		"AuthenticationError",
		"CSRFTokenError",
		"DataError",
		"DoesNotExistError",
		"PermissionError",
		"RateLimitExceededError",
		"SessionExpired",
		"TimestampMismatchError",
		"ValidationError",
	}
)
# Error classes that Platform Core defines for its own endpoints.
PLATFORM_ERROR_TYPES = frozenset(
	{
		"ActionRefused",
		"BillingIdentityError",
		"BillingNotConnected",
		"CallBudgetUnavailable",
		"DeleteFailed",
		"DeletionKeyMissing",
		"DeskRoleNotAllowed",
		"EmailInUse",
		"EmailMismatch",
		"EmailNotVerified",
		"FieldValidationError",
		"IdempotencyInProgressError",
		"IdempotencyKeyMissingError",
		"IdempotencyKeyReusedError",
		"IdentityConflict",
		"IdentityConsoleApplicationDisabled",
		"IdentityConsoleConflict",
		"IdentityConsoleForbidden",
		"IdentityConsoleMailFailed",
		"IdentityConsoleMailRefused",
		"IdentityConsoleNoAccount",
		"IdentityConsoleNotConfigured",
		"IdentityConsolePersonLimit",
		"IdentityConsoleSenderLimit",
		"IdentityConsoleSignInAgain",
		"IdentityDeleted",
		"IdentityInternalError",
		"IdentityLinkMissing",
		"IdentityNotFound",
		"IdentityServiceUnavailable",
		"InternalServerError",
		"InvalidInput",
		"InvalidLogoutToken",
		"InvalidRedirect",
		"InvalidSummaryQuery",
		"InvitationChanged",
		"LastSignInMethod",
		"LoginReadForbidden",
		"MarketNotOpenError",
		"MarketRequiredError",
		"NoticeSignatureRejected",
		"PayloadTooLarge",
		"PendingWrites",
		"PreviewRequired",
		"ReauthenticationRequired",
		"SelectionChanged",
		"ServiceTokenRejected",
		"TermsAcceptanceRefused",
		"TransactionActive",
		"UnknownIssuer",
		"VerificationNotConfigured",
		"VersionConflictError",
		"WrongState",
	}
)
PUBLIC_ERROR_TYPES = GENERIC_ERROR_TYPES | PLATFORM_ERROR_TYPES
# Standard OAuth 2.0 and OpenID Connect error codes from RFC 6749, RFC 6750,
# RFC 7009, RFC 8628 and OpenID Connect Core. OAuth clients read the code in
# "error". Any other text in "error" is replaced.
OAUTH_ERROR_CODES = frozenset(
	{
		"access_denied",
		"account_selection_required",
		"authorization_pending",
		"consent_required",
		"expired_token",
		"insufficient_scope",
		"interaction_required",
		"invalid_client",
		"invalid_grant",
		"invalid_request",
		"invalid_request_object",
		"invalid_request_uri",
		"invalid_scope",
		"invalid_token",
		"login_required",
		"registration_not_supported",
		"request_not_supported",
		"request_uri_not_supported",
		"server_error",
		"slow_down",
		"temporarily_unavailable",
		"unauthorized_client",
		"unsupported_grant_type",
		"unsupported_response_type",
		"unsupported_token_type",
	}
)
# Body keys of the framework that carry the traceback or internal names. In v1,
# "message" is the return value of a call, so an error body does not keep it.
INTERNAL_KEYS = frozenset({"exception", "exc", "exc_type", "message"})


def generic_message(status: int) -> str:
	"""Return the generic, translated text for an HTTP error status."""
	if status == 401:
		return _("Sign in to continue.", context="platform_core.shell")
	if status == 403:
		return _("You are not allowed to do this.", context="platform_core.shell")
	if status == 404:
		return _("The requested item was not found.", context="platform_core.shell")
	if status == 429:
		return _("Too many requests. Try again later.", context="platform_core.shell")
	if status >= 500:
		return _("The server could not complete the request.", context="platform_core.shell")
	return _("The request could not be completed.", context="platform_core.shell")


def public_type(candidate: object) -> str | None:
	return candidate if isinstance(candidate, str) and candidate in PUBLIC_ERROR_TYPES else None


def trimmed_v1_body(body: dict, message: str) -> dict:
	# Keys that start with "_" are framework message and debug keys.
	kept = {key: field for key, field in body.items() if key not in INTERNAL_KEYS and not key.startswith("_")}
	if error_type := public_type(body.get("exc_type")):
		kept["exc_type"] = error_type
	# "error" may hold a list or an object, so check the type before the lookup.
	error_code = body.get("error")
	if not (isinstance(error_code, str) and error_code in OAUTH_ERROR_CODES):
		kept["error"] = message
	return kept


def trimmed_v2_body(body: dict, message: str) -> dict:
	errors = body.get("errors")
	types = (
		[error.get("type") for error in errors if isinstance(error, dict)] if isinstance(errors, list) else []
	)
	trimmed = []
	for error_type in types or [None]:
		error = {"message": message}
		if public := public_type(error_type):
			error = {"type": public, **error}
		trimmed.append(error)
	return {"errors": trimmed}


def _is_responses_error(body: object, path: str) -> bool:
	"""Return True for the Responses error object of the Responses endpoint, and for nothing else."""
	if path.rstrip("/") != RESPONSES_ERROR_PATH and not path.startswith(RESPONSES_ERROR_PATH + "/"):
		return False
	error = body.get("error") if isinstance(body, dict) and body.keys() == {"error"} else None
	return isinstance(error, Mapping) and error.keys() == RESPONSES_ERROR_KEYS


def hide_guest_error_details(response: "Response | None", user: str | None, path: str) -> None:
	if response is None or response.status_code < 400 or (user or "") not in GUEST_USERS:
		return
	if response.mimetype != "application/json" or response.is_streamed:
		return
	message = generic_message(response.status_code)
	try:
		body = json.loads(response.get_data())
	except (ValueError, UnicodeDecodeError, RecursionError):
		body = None
	if not isinstance(body, dict):
		body = {}
	trimmed = (
		trimmed_v2_body(body, message) if path.startswith("/api/v2/") else trimmed_v1_body(body, message)
	)
	response.set_data(json.dumps(trimmed))


ActionOutcome = TypeVar("ActionOutcome")
ERROR_CONTEXT = "platform_core.shell"
UNIFIED_ERROR_KEYS = frozenset({"code", "field", "fields", "message"})
FIELD_ISSUE_KEYS = frozenset({"code", "field", "message"})
DEFAULT_DATA_MAX_GRAPHEMES = 140
TEXT_LENGTH_FIELDTYPES = frozenset(
	{
		"Data",
		"Small Text",
		"Text",
		"Long Text",
		"Text Editor",
		"Markdown Editor",
		"HTML Editor",
		"Code",
		"Autocomplete",
		"Barcode",
		"Color",
		"Icon",
	}
)
_VALIDATION_BASE: type[Exception] = getattr(frappe, "ValidationError", Exception)


class MissingDependencyError(TypeError):
	"""Raised when ErrorResponseService is constructed without a required collaborator."""


@dataclass(frozen=True, slots=True)
class FieldIssue:
	"""One validation failure mapped to a concrete field name and error code."""

	field: str
	code: str
	message: str

	def to_dict(self) -> dict[str, str]:
		return {"field": self.field, "code": self.code, "message": self.message}


class FieldValidationError(_VALIDATION_BASE):
	"""Client error carrying one or more field-mapped validation issues."""

	http_status_code = 400

	def __init__(self, message: str, *, code: str, issues: Sequence[FieldIssue]) -> None:
		super().__init__(message)
		self.code = code
		self.issues = tuple(issues)
		self.field = self.issues[0].field if len(self.issues) == 1 else None

	def to_dict(self) -> dict[str, object]:
		envelope: dict[str, object] = {"code": self.code}
		if self.field is not None:
			envelope["field"] = self.field
		envelope["message"] = str(self)
		envelope["fields"] = [issue.to_dict() for issue in self.issues]
		return envelope


class InternalServerError(_VALIDATION_BASE):
	"""Safe public wrapper for unexpected server failures without technical traces."""

	http_status_code = 500
	skip_error_log = True

	def __init__(self, message: str, *, code: str = "internal_error") -> None:
		super().__init__(message)
		self.code = code

	def to_dict(self) -> dict[str, str]:
		return {"code": self.code, "message": str(self)}


class Translator(Protocol):
	"""Translation collaborator injected into ErrorResponseService."""

	def translate(self, message: str, *, context: str | None = None) -> str: ...


class FrappeTranslator:
	"""Production translator backed by the framework message catalog."""

	def translate(self, message: str, *, context: str | None = None) -> str:
		if context is None:
			return _(message)
		return _(message, context=context)


class ErrorReporter(Protocol):
	"""Safe server-side error recorder injected into ErrorResponseService."""

	def report(self, operation: str, details: dict[str, object]) -> None: ...


class FrappeErrorReporter:
	"""Production reporter writing only non-sensitive error metadata to Error Log."""

	def report(self, operation: str, details: dict[str, object]) -> None:
		log_error = getattr(frappe, "log_error", None)
		if callable(log_error):
			log_error(
				title=f"Unexpected server error: {operation}",
				message=json.dumps(details, sort_keys=True),
			)


def _response_store() -> dict[str, object] | None:
	local = getattr(frappe, "local", None)
	store = getattr(local, "response", None) if local is not None else None
	return store if isinstance(store, dict) else None


def _clear_framework_messages() -> None:
	clear = getattr(frappe, "clear_messages", None)
	if callable(clear):
		clear()


def _is_client_exception(error: Exception) -> bool:
	explicit_status = getattr(error, "http_status_code", None)
	if isinstance(explicit_status, int):
		return explicit_status < 500
	client_types: list[type[BaseException]] = [PermissionError]
	for attr_name in ("PermissionError", "ValidationError", "DoesNotExistError"):
		candidate = getattr(frappe, attr_name, None)
		if isinstance(candidate, type) and issubclass(candidate, BaseException):
			client_types.append(candidate)
	return isinstance(error, tuple(client_types))


def _clean_unified_envelope(raw_error: Mapping[str, object], fallback_message: str) -> dict[str, object]:
	code = raw_error.get("code")
	message = raw_error.get("message")
	envelope: dict[str, object] = {
		"code": code if isinstance(code, str) and code else "internal_error",
	}
	field_name = raw_error.get("field")
	if isinstance(field_name, str) and field_name:
		envelope["field"] = field_name
	envelope["message"] = message if isinstance(message, str) and message else fallback_message
	raw_fields = raw_error.get("fields")
	if isinstance(raw_fields, list):
		cleaned_fields = []
		for entry in raw_fields:
			if not isinstance(entry, Mapping):
				continue
			entry_field = entry.get("field")
			entry_code = entry.get("code")
			entry_message = entry.get("message")
			if (
				isinstance(entry_field, str)
				and entry_field
				and isinstance(entry_code, str)
				and entry_code
				and isinstance(entry_message, str)
				and entry_message
			):
				cleaned_fields.append(
					{
						key: entry[key]
						for key in ("field", "code", "message")
						if key in FIELD_ISSUE_KEYS
					}
				)
		if cleaned_fields:
			envelope["fields"] = cleaned_fields
	return {key: envelope[key] for key in ("code", "field", "message", "fields") if key in envelope}


def _field_max_graphemes(definition: object) -> int | None:
	fieldtype = getattr(definition, "fieldtype", None)
	if fieldtype not in TEXT_LENGTH_FIELDTYPES:
		return None
	if fieldtype == "Data" and getattr(definition, "options", None) == "Phone":
		return None
	raw_limit = getattr(definition, "length", None)
	if raw_limit is None and callable(getattr(definition, "get", None)):
		raw_limit = definition.get("length")
	declared_limit = 0
	if type(raw_limit) is int:
		declared_limit = raw_limit
	elif isinstance(raw_limit, str) and raw_limit.strip().isdigit():
		declared_limit = int(raw_limit.strip())
	if declared_limit > 0:
		return declared_limit
	if fieldtype == "Data":
		return DEFAULT_DATA_MAX_GRAPHEMES
	return None


class ErrorResponseService:
	"""Unify field validation errors and unexpected server failures without leaking traces."""

	def __init__(
		self,
		translator: Translator,
		reporter: ErrorReporter,
		*,
		segmenter: GraphemeSegmenter | None = None,
	) -> None:
		if translator is None or not callable(getattr(translator, "translate", None)):
			raise MissingDependencyError("ErrorResponseService requires a translator with translate().")
		if reporter is None or not callable(getattr(reporter, "report", None)):
			raise MissingDependencyError("ErrorResponseService requires a reporter with report().")
		if segmenter is not None and not callable(getattr(segmenter, "length", None)):
			raise MissingDependencyError("ErrorResponseService requires a segmenter with length().")
		self._translator = translator
		self._reporter = reporter
		self._segmenter = GraphemeSegmenter() if segmenter is None else segmenter

	def validate_field_values(self, meta: object, values: Mapping[str, object]) -> None:
		"""Validate typed field inputs against DocType metadata and raise mapped field errors."""
		get_field = getattr(meta, "get_field", None)
		if not callable(get_field):
			return
		issues: list[FieldIssue] = []
		for fieldname, raw_input in values.items():
			definition = get_field(fieldname)
			if definition is None:
				continue
			if getattr(definition, "fieldtype", None) == "Date" and raw_input not in (None, ""):
				if not self._is_valid_calendar_date(raw_input):
					issues.append(
						FieldIssue(
							field=fieldname,
							code="invalid_date",
							message=self._translator.translate(
								"Enter a valid date in YYYY-MM-DD format.",
								context=ERROR_CONTEXT,
							),
						)
					)
					continue
			if isinstance(raw_input, str) and raw_input != "":
				max_graphemes = _field_max_graphemes(definition)
				if max_graphemes is not None and self._segmenter.length(raw_input) > max_graphemes:
					issues.append(
						FieldIssue(
							field=fieldname,
							code="max_length_exceeded",
							message=self._translator.translate(
								"Enter at most {0} characters.",
								context=ERROR_CONTEXT,
							).format(max_graphemes),
						)
					)
		if issues:
			self.raise_field_errors(issues)

	@staticmethod
	def _is_valid_calendar_date(raw_input: object) -> bool:
		if not isinstance(raw_input, str):
			return False
		try:
			CalendarDay.parse(raw_input)
		except ValueError:
			return False
		return True

	def raise_field_errors(self, issues: Sequence[FieldIssue]) -> None:
		"""Attach the unified field error payload to the response and raise FieldValidationError."""
		collected = tuple(issues)
		if not collected:
			return
		codes = {issue.code for issue in collected}
		summary_code = collected[0].code if len(codes) == 1 else "validation_error"
		if len(collected) == 1:
			summary_message = collected[0].message
		else:
			summary_message = self._translator.translate(
				"Correct the highlighted fields and try again.",
				context=ERROR_CONTEXT,
			)
		validation_error = FieldValidationError(summary_message, code=summary_code, issues=collected)
		_clear_framework_messages()
		store = _response_store()
		if store is not None:
			store["http_status_code"] = validation_error.http_status_code
			store["error"] = validation_error.to_dict()
		raise validation_error

	def run(self, operation: str, action: Callable[[], ActionOutcome]) -> ActionOutcome:
		"""Run an action and convert unexpected server crashes into safe unified 500 errors."""
		try:
			return action()
		except (FieldValidationError, InternalServerError) as known_unified:
			_clear_framework_messages()
			store = _response_store()
			if store is not None:
				store["http_status_code"] = known_unified.http_status_code
				store["error"] = known_unified.to_dict()
			raise
		except AssertionError:
			raise
		except Exception as failure:
			if _is_client_exception(failure):
				raise
			self._reporter.report(
				operation,
				{
					"code": "internal_error",
					"error_type": type(failure).__name__,
					"operation": operation,
					"status": 500,
				},
			)
			_clear_framework_messages()
			safe_message = self._translator.translate(
				"The server could not complete the request.",
				context=ERROR_CONTEXT,
			)
			safe_error = InternalServerError(safe_message)
			store = _response_store()
			if store is not None:
				store.clear()
				store["http_status_code"] = 500
				store["error"] = safe_error.to_dict()
			raise safe_error from None

	def sanitize_http_response(self, response: "Response | None", user: str | None, path: str) -> None:
		"""Strip internal traces from unified error payloads and 5xx JSON responses."""
		if response is None or response.status_code < 400:
			return
		if response.mimetype != "application/json" or response.is_streamed:
			return
		if (user or "") in GUEST_USERS:
			hide_guest_error_details(response, user, path)
			return
		try:
			body = json.loads(response.get_data())
		except (ValueError, UnicodeDecodeError, RecursionError):
			body = None
		if _is_responses_error(body, path):
			return
		has_unified_error = isinstance(body, dict) and isinstance(body.get("error"), Mapping)
		if not has_unified_error and response.status_code < 500:
			return
		if not isinstance(body, dict):
			body = {}
		# Preserve controlled endpoint return envelopes on 5xx (such as gateway_busy 503 replies)
		# while still stripping any framework trace keys.
		if (
			not has_unified_error
			and "exc_type" not in body
			and "exc" not in body
			and "exception" not in body
			and isinstance(body.get("message"), Mapping)
		):
			cleaned_controlled = {
				key: field
				for key, field in body.items()
				if key not in {"exc", "exception"} and not key.startswith("_")
			}
			response.set_data(json.dumps(cleaned_controlled))
			return
		fallback = self._translator.translate(
			"The server could not complete the request."
			if response.status_code >= 500
			else "The request could not be completed.",
			context=ERROR_CONTEXT,
		)
		raw_error = body.get("error")
		unified = (
			_clean_unified_envelope(raw_error, fallback)
			if isinstance(raw_error, Mapping)
			else {"code": "internal_error", "message": fallback}
		)
		if path.startswith("/api/v2/"):
			v2_entry: dict[str, object] = {}
			if public := public_type(body.get("exc_type")):
				v2_entry["type"] = public
			v2_entry.update(unified)
			response.set_data(json.dumps({"errors": [v2_entry]}))
			return
		kept = {
			key: field
			for key, field in body.items()
			if key not in INTERNAL_KEYS and key != "error" and not key.startswith("_")
		}
		if public := public_type(body.get("exc_type")):
			kept["exc_type"] = public
		kept["error"] = {key: unified[key] for key in ("code", "field", "message", "fields") if key in unified and key in UNIFIED_ERROR_KEYS}
		response.set_data(json.dumps(kept))


def error_response_service(segmenter: GraphemeSegmenter | None = None) -> ErrorResponseService:
	"""Construct the production ErrorResponseService with Frappe collaborators."""
	return ErrorResponseService(FrappeTranslator(), FrappeErrorReporter(), segmenter=segmenter)
