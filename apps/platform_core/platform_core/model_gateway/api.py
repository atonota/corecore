"""Public Python interface for the model gateway."""

from functools import partial

import frappe

from platform_core import conversation
from platform_core.model_gateway import (
	gateway,
	large_file,
	ledger,
	plan_quota,
	policy,
	responses_bridge,
	routing,
	spending_limit,
	translation,
)
from platform_core.model_gateway.policy import Denied as Denied
from platform_core.model_gateway.prompt_templates import (
	InMemoryPromptTemplateStore as InMemoryPromptTemplateStore,
)
from platform_core.model_gateway.prompt_templates import PinnedPrompt as PinnedPrompt
from platform_core.model_gateway.prompt_templates import PromptTemplate as PromptTemplate
from platform_core.model_gateway.prompt_templates import (
	PromptTemplateService as PromptTemplateService,
)
from platform_core.model_gateway.prompt_templates import PromptTemplateStore as PromptTemplateStore
from platform_core.model_gateway.prompt_templates import (
	SitePromptTemplateStore as SitePromptTemplateStore,
)
from platform_core.model_gateway.prompt_templates import (
	SiteUserLocaleReader as SiteUserLocaleReader,
)
from platform_core.model_gateway.prompt_templates import UserLocaleReader as UserLocaleReader
from platform_core.model_gateway.responses_auth import (
	authenticate_request as authenticate_responses_request,
)
from platform_core.model_gateway.switch import require_enabled as require_enabled
from platform_core.model_gateway.trace_storage import audit_references as audit_references
from platform_core.model_gateway.trace_storage import register_event as register_event
from platform_core.model_gateway.trace_storage import store_reference as store_reference
from platform_core.model_gateway.translation import (
	InMemoryTranslationJobStore as InMemoryTranslationJobStore,
)
from platform_core.model_gateway.translation import (
	SiteTranslationJobStore as SiteTranslationJobStore,
)
from platform_core.model_gateway.translation import (
	SiteTranslationSettingsSource as SiteTranslationSettingsSource,
)
from platform_core.model_gateway.translation import TranslationJobRecord as TranslationJobRecord
from platform_core.model_gateway.translation import TranslationJobStore as TranslationJobStore
from platform_core.model_gateway.translation import (
	TranslationOutputGuard as TranslationOutputGuard,
)
from platform_core.model_gateway.translation import TranslationSettings as TranslationSettings
from platform_core.model_gateway.translation import (
	TranslationTaskService as TranslationTaskService,
)
from platform_core.model_gateway.ledger import has_recorded_call as has_recorded_call
from platform_core.model_gateway.maintenance import clear_usage_sessions as clear_usage_sessions
from platform_core.model_gateway.maintenance import purge_usage_logs as purge_usage_logs

# The conversation helper lives only in
# `platform_core.conversation` (G-64).
CONVERSATION_HEADER = conversation.CONVERSATION_HEADER
session_id = conversation.session_id
ALLOWED_READ_TOOLS = responses_bridge.ALLOWED_READ_TOOLS


def complete(
	route,
	messages,
	tools=None,
	schema=None,
	limit=1024,
	*,
	template_id=None,
	template_version=None,
	template_variables=None,
	template_service=None,
	locale_reader=None,
	task=routing.COMPLETION_TASK,
	target_language=None,
	source_language=None,
	translation_service=None,
	speech_locale=None,
	audio_output=False,
	max_tools=None,
	require_new_usage=False,
):
	"""Complete a request on a configured route under the current user's permissions.

	speech_locale names the language and region of the speech, such as de-CH or ar-SA.
	The route then picks only a model that supports that locale (CC-P321).
	For completions, require_new_usage skips the answer cache and charges normal provider usage.
	"""
	if task == routing.TRANSLATION_TASK:
		# Translation masks text and has its own cache. Speech and fresh usage apply only to completions.
		if speech_locale is not None or audio_output is not False or require_new_usage:
			raise policy.Denied(400, "invalid_request")
		return translation.complete_translation(
			route,
			messages,
			target_language=target_language,
			source_language=source_language,
			tools=tools,
			schema=schema,
			limit=limit,
			template_id=template_id,
			template_version=template_version,
			template_variables=template_variables,
			template_service=template_service,
			translation_service=translation_service,
		)
	if task != routing.COMPLETION_TASK or target_language is not None or source_language is not None:
		raise policy.Denied(400, "invalid_request")
	template_options = {}
	if require_new_usage:
		template_options["require_new_usage"] = True
	if speech_locale is not None:
		template_options["speech_locale"] = speech_locale
	if audio_output is not False:
		template_options["audio_output"] = audio_output
	if template_id is not None:
		template_options["template_id"] = template_id
	if template_version is not None:
		template_options["template_version"] = template_version
	if template_variables is not None:
		template_options["template_variables"] = template_variables
	if template_service is not None:
		template_options["template_service"] = template_service
	if locale_reader is not None:
		template_options["locale_reader"] = locale_reader
	if max_tools is not None:
		template_options["max_tools"] = max_tools
	return gateway.complete(route, messages, tools=tools, schema=schema, limit=limit, **template_options)


def complete_responses(route, body, *, read_only=True, allowed_tools=None, require_new_usage=False):
	"""Complete a Responses-format request on a route and answer in the same format (CC-P377).

	The request runs through `complete`, including its quota and permission checks.
	Only an in-process caller can require new usage. The request body cannot opt out of caching.
	In read-only mode only tools on the explicit allowlist are accepted before or after the model call.
	"""
	return responses_bridge.ResponsesTranslator(
		partial(complete, require_new_usage=True) if require_new_usage else complete,
		read_only=read_only,
		allowed_tools=allowed_tools,
	).complete(route, body)


def recorded_calls_since(since):
	"""Return the current user's gateway records written at or after `since` (CC-P377)."""
	policy.require_user()
	return ledger.attempts_since(frappe.session.user, since)


def translate(
	source_text,
	target_language,
	*,
	route=None,
	source_language=None,
	limit=1024,
	template_id=None,
	template_version=None,
	template_variables=None,
	template_service=None,
	translation_service=None,
):
	"""Run a masked machine translation task and enforce the site's quality threshold."""
	return translation.translate(
		source_text,
		target_language,
		route=route,
		source_language=source_language,
		limit=limit,
		template_id=template_id,
		template_version=template_version,
		template_variables=template_variables,
		template_service=template_service,
		translation_service=translation_service,
	)


def translation_job(job_name, *, job_store=None):
	"""Return one stored translation job record visible to the current caller."""
	return translation.translation_job(job_name, job_store=job_store)


def available_spending():
	"""Return the remaining monthly spending balance of the current company site, or None."""
	return spending_limit.available_spending()


def plan_quota_status():
	"""Return the site's plan-based monthly AI quota and its use. AI Manager or System Manager only."""
	return plan_quota.status()


def create_file_job(route, file, instruction, limit=1024):
	"""Record a large PDF job and queue its page text step. No provider is called (G-156)."""
	require_enabled()
	return large_file.create_job(route, file, instruction, limit)


def file_job_status(file_job):
	"""Return the chunk count, cost estimate and chunk states of a large file job."""
	return large_file.job_status(file_job)


def start_file_job(file_job):
	"""Queue every planned chunk after the user has seen the count and the estimate."""
	require_enabled()
	return large_file.start_job(file_job)


def retry_file_chunk(file_job, chunk_index):
	"""Queue one failed chunk again. Finished chunks are not sent again."""
	require_enabled()
	return large_file.retry_chunk(file_job, chunk_index)


def expire_file_jobs():
	"""Fail file jobs and chunks that waited too long and remove their text. System Manager only."""
	return large_file.expire_stale_jobs()
