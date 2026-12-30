"""Tenant model gateway HTTP entry points."""

from __future__ import annotations

import json
from typing import Literal, NotRequired, TypedDict

import frappe
from werkzeug.wrappers import Response

from platform_core.identity import step_up
from platform_core.model_gateway import (
	api,
	connections,
	gateway,
	maintenance,
	plan_quota,
	policy,
	responses_auth,
	responses_format,
	usage,
)


class CompletionMessage(TypedDict):
	role: Literal["system", "user", "assistant"]
	content: str


class OfferedTool(TypedDict):
	name: str
	parameters: dict[str, object]
	description: NotRequired[str]


class ToolCall(TypedDict):
	id: str
	name: str
	arguments: dict[str, object]


class TokenUsage(TypedDict):
	input: int | None
	output: int | None


class CompletionResult(TypedDict):
	ai_generated: Literal[True]
	disclosure_key: Literal["ai_generated"]
	disclosure_text: NotRequired[str]
	text: str
	tool_calls: list[ToolCall]
	usage: TokenUsage
	model: str
	api: str
	# Spoken answer with its media_type and base64 bytes (CC-P321).
	audio: NotRequired[dict[str, str]]
	template_id: NotRequired[str]
	template_version: NotRequired[int]
	template_locale: NotRequired[str]
	task: NotRequired[Literal["translation"]]
	job: NotRequired[str]
	status: NotRequired[Literal["Draft", "Approved"]]
	review_required: NotRequired[bool]
	quality_score: NotRequired[float]
	quality_threshold: NotRequired[float]
	target_language: NotRequired[str]
	source_language: NotRequired[str | None]


class ResolvedUsage(TypedDict):
	name: str
	result: Literal["resolved"]
	cost: str
	currency: str


class PurgedUsage(TypedDict):
	eligible: int
	deleted: int
	dry_run: bool
	targets: list[str]
	preview_token: str | None


class ReconciledPending(TypedDict):
	closed: int
	targets: list[str]


class ClearedCredential(TypedDict):
	name: str
	cleared: Literal[True]


class ErrorResponse(TypedDict):
	error: str
	fields: NotRequired[list[str]]
	retry_after: NotRequired[int]


class CatalogField(TypedDict):
	name: str
	label: str
	kind: Literal["secret", "text", "url"]
	required: bool
	scope: Literal["account", "api"]
	description: str


class CatalogCategory(TypedDict):
	id: str
	label: str
	description: str


class CatalogProvider(TypedDict):
	id: str
	category: str
	label: str
	description: str
	auth_type: Literal["none", "api_key", "bearer", "oauth_client_credentials"]
	fields: list[CatalogField]
	common_fields: list[CatalogField]


class ProviderCatalog(TypedDict):
	version: int
	categories: list[CatalogCategory]
	providers: list[CatalogProvider]


class SavedConnection(TypedDict):
	provider: str
	account: str
	api: str
	connection_status: Literal["not_checked"]


class ConnectionCheck(TypedDict):
	api: str
	status: str
	checked_at: str
	models_visible: int | None


class FileJobCreated(TypedDict):
	name: str


class FileJobChunk(TypedDict):
	index: int
	first_page: int
	last_page: int
	byte_count: int
	status: Literal["planned", "queued", "running", "done", "failed"]
	failure_code: str | None


class FileJobStatus(TypedDict):
	name: str
	status: Literal["preparing", "planned", "queued", "running", "completed", "failed"]
	failure_code: str | None
	chunk_count: int | None
	estimated_cost: str | None
	currency: str | None
	chunks: list[FileJobChunk]


class FileJobQueued(TypedDict):
	name: str
	status: Literal["queued"]


class FileChunkQueued(TypedDict):
	name: str
	chunk_index: int
	status: Literal["queued"]


def _respond(call, *args, allow_api_key=False):
	try:
		policy.require_session(allow_api_key=allow_api_key)
		return call(*args)
	except policy.Denied as failure:
		# Frappe commits a POST whose handler returns normally, even on an error status.
		if getattr(frappe.local, "request", None) is not None:
			frappe.db.rollback(chain=True)
		frappe.local.response.http_status_code = failure.status
		body = {"error": failure.code}
		fields = getattr(failure, "fields", None)
		if fields:
			body["fields"] = fields
		retry_after = getattr(failure, "retry_after", None)
		if retry_after:
			# A temporary outage stays visible: the caller learns when to try again (CC-147).
			body["retry_after"] = retry_after
			headers = getattr(frappe.local, "response_headers", None)
			if headers is not None:
				headers["Retry-After"] = str(retry_after)
		return body


@frappe.whitelist(methods=["POST"])
def usage_summary() -> usage.UsageSummary | ErrorResponse:
	"""Read this tenant's monthly usage by user, account, locale and currency."""
	frappe.only_for(sorted(policy.MANAGERS))
	if not frappe.has_permission("PLT AI Usage Log", "read"):
		frappe.throw(frappe._("Not permitted"), frappe.PermissionError)
	return _respond(usage.summary)


@frappe.whitelist(methods=["POST"])
def plan_quota_status() -> plan_quota.QuotaStatus | ErrorResponse:
	"""Read this tenant's plan-based monthly AI quota and its use this month (G-92)."""
	frappe.only_for(sorted(policy.MANAGERS))
	if not frappe.has_permission("PLT AI Usage Log", "read"):
		frappe.throw(frappe._("Not permitted"), frappe.PermissionError)
	return _respond(api.plan_quota_status)


# Defer annotations so Frappe leaves JSON values to the gateway's strict validators.
# Eager validation could coerce malformed input or change the HTTP error response.
# Access to a route is checked by gateway.complete and policy.require_route.
@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def complete(
	route: str,
	messages: list[CompletionMessage],
	tools: list[OfferedTool] | None = None,
	schema: dict[str, object] | None = None,
	limit: int = 1024,
	template_id: str | None = None,
	template_version: int | None = None,
	template_variables: dict[str, str] | None = None,
	task: Literal["completion", "translation"] = "completion",
	target_language: str | None = None,
	source_language: str | None = None,
	speech_locale: str | None = None,
	audio_output: bool = False,
) -> CompletionResult | ErrorResponse:
	"""Generate a response through one tenant route. Provider use may incur a charge.

	speech_locale is the language and region of the speech, such as de-CH or ar-SA.
	The route picks only a model that supports it, or stops with unsupported_capability.
	"""
	if (
		template_id is None
		and template_version is None
		and template_variables is None
		and task == "completion"
		and target_language is None
		and source_language is None
		and speech_locale is None
		and audio_output is False
	):
		return _respond(api.complete, route, messages, tools, schema, limit, allow_api_key=True)
	return _respond(
		lambda: api.complete(
			route,
			messages,
			tools,
			schema,
			limit,
			template_id=template_id,
			template_version=template_version,
			template_variables=template_variables,
			task=task,
			target_language=target_language,
			source_language=source_language,
			speech_locale=speech_locale,
			audio_output=audio_output,
		),
		allow_api_key=True,
	)


# Gateway operations check manager permissions and record access in the service layer.
@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def test_api(api: str, model: str) -> CompletionResult | ErrorResponse:
	"""Send one bounded, billable test request as an AI or site manager."""
	return _respond(gateway.test_api, api, model)


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def resolve_usage(
	log: str, cost: str, currency: str | None = None, note: str | None = None
) -> ResolvedUsage | ErrorResponse:
	"""Reconcile a model attempt with its verified cost."""
	return _respond(maintenance.resolve_usage, log, cost, currency, note)


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def reconcile_stale_pending() -> ReconciledPending | ErrorResponse:
	"""Close expired reservations as unknown without releasing reserved cost."""
	return _respond(maintenance.reconcile_stale_pending)


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def purge_usage(dry_run: bool = True, preview_token: str | None = None) -> PurgedUsage | ErrorResponse:
	"""Preview or delete closed usage records beyond the fixed 365-day retention window."""
	step_up.require("platform_core.api.model.purge_usage")
	return _respond(maintenance.purge_usage, dry_run, preview_token)


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def clear_api_credential(api: str) -> ClearedCredential | ErrorResponse:
	"""Remove the credential of a disabled API connection."""
	step_up.require("platform_core.api.model.clear_api_credential")
	return _respond(maintenance.clear_api_credential, api)


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def provider_catalog() -> ProviderCatalog | ErrorResponse:
	"""List the provider definitions the connection form draws from, for AI or site managers."""
	return _respond(connections.provider_catalog)


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def save_connection(
	provider: str,
	api_name: str,
	fields: dict[str, str],
	account: str | None = None,
	account_name: str | None = None,
) -> SavedConnection | ErrorResponse:
	"""Save a new API connection from a provider definition. Secrets are stored encrypted."""
	step_up.require("platform_core.api.model.save_connection")
	return _respond(connections.save_connection, provider, api_name, fields, account, account_name)


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def check_connection(api: str) -> ConnectionCheck | ErrorResponse:
	"""Check a saved connection with one model-list request and record the result."""
	return _respond(connections.check_connection, api)


# Large file jobs (G-156). The service checks the route, the file and the job owner.
@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def create_file_job(
	route: str, file: str, instruction: str, limit: int = 1024
) -> FileJobCreated | ErrorResponse:
	"""Record a large PDF job and queue its page text step. No provider is called."""
	return _respond(lambda: {"name": api.create_file_job(route, file, instruction, limit)})


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def file_job_status(file_job: str) -> FileJobStatus | ErrorResponse:
	"""Show the chunk plan, the cost estimate and the progress of the caller's job."""
	return _respond(api.file_job_status, file_job)


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def start_file_job(file_job: str) -> FileJobQueued | ErrorResponse:
	"""Queue every planned chunk. Each chunk is a separate, possibly billable gateway call."""

	def start():
		api.start_file_job(file_job)
		return {"name": file_job, "status": "queued"}

	return _respond(start)


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def retry_file_chunk(file_job: str, chunk_index: int) -> FileChunkQueued | ErrorResponse:
	"""Queue one failed chunk again. Finished chunks are not sent again."""

	def retry():
		api.retry_file_chunk(file_job, chunk_index)
		return {"name": file_job, "chunk_index": chunk_index, "status": "queued"}

	return _respond(retry)


# CC-P372: messages a Responses client such as Flow shows to its user. The code stays fixed.
RESPONSES_MESSAGES = {
	"authentication_required": "Sign in or send a valid Frappe user key.",
	"permission_denied": "You may not use this model route.",
	"quota_exceeded": "The AI quota of this site is used up. Ask your administrator for more quota.",
	"spending_limit_exceeded": "The AI spending limit of this company is reached.",
	"invalid_request": "The request is not a valid Responses request for this gateway.",
	"unsupported_tool": "Only function tools are supported.",
	"previous_response_not_supported": "Send the whole conversation. The gateway does not store responses.",
	"unsupported_capability": "No model of this route supports the request.",
	"data_policy_denied": "The route data policy does not allow this content.",
	"ai_disabled": "AI is disabled on this site.",
	"responses_disabled": "The Responses endpoint is not enabled on this site.",
}


def _responses_reply(status, payload, *, media_type="application/json", retry_after=None):
	text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
	reply = Response(text, status=status, content_type=f"{media_type}; charset=utf-8")
	if retry_after:
		reply.headers["Retry-After"] = str(retry_after)
	return reply


def _responses_error(status, code, retry_after=None):
	# Frappe commits a POST whose handler returns normally, even on an error status.
	if getattr(frappe.local, "request", None) is not None:
		frappe.db.rollback(chain=True)
	message = frappe._(RESPONSES_MESSAGES.get(code, "The model gateway refused the request."))
	body = responses_format.error_body(status, code, message)
	return _responses_reply(status, body, retry_after=retry_after)


def _responses_body():
	request = getattr(frappe.local, "request", None)
	try:
		return json.loads(request.get_data(as_text=True)) if request is not None else None
	except ValueError:
		raise policy.Denied(400, "invalid_request") from None


# The body is read raw, because Responses fields are not Frappe arguments.
# The caller must read its own User record; gateway.complete then checks the route role.
@frappe.whitelist(methods=["POST"])
def responses(**_form) -> Response:
	"""Answer one Responses request through the gateway route named in `model` (CC-P372).

	Clients such as Flow set the base address to this method and append `/responses`.
	The call takes the same route access, plan quota, spending limit, masking and usage log
	as `complete`. The client sends a Frappe user key, never a provider key.
	"""
	if not responses_auth.enabled():
		return _responses_error(403, "responses_disabled")
	try:
		policy.require_session(allow_api_key=True, allow_bearer_key=True)
		user = frappe.session.user
		if not frappe.has_permission("User", "read", doc=user, user=user):
			frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
		call = responses_format.read_request(_responses_body())
		limits = {"max_tools": responses_format.MAX_TOOLS}
		gateway_answer = api.complete(call.route, call.messages, call.tools, call.schema, call.limit, **limits)
	except policy.Denied as failure:
		return _responses_error(failure.status, failure.code, getattr(failure, "retry_after", None))
	except frappe.PermissionError:
		code = "ai_disabled" if not _ai_enabled() else "permission_denied"
		return _responses_error(403, code)
	answer = responses_format.write_response(call, gateway_answer)
	if call.stream:
		events = responses_format.stream_events(answer)
		return _responses_reply(
			200, responses_format.encode_stream(events), media_type=responses_format.STREAM_MEDIA_TYPE
		)
	return _responses_reply(200, answer)


def _ai_enabled():
	try:
		api.require_enabled()
	except frappe.PermissionError:
		return False
	return True
