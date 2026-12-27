"""Public Python interface for the model gateway."""

from platform_core import conversation
from platform_core.model_gateway import gateway, large_file, plan_quota, policy, spending_limit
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
from platform_core.model_gateway.switch import require_enabled as require_enabled
from platform_core.model_gateway.trace_storage import audit_references as audit_references
from platform_core.model_gateway.trace_storage import register_event as register_event
from platform_core.model_gateway.trace_storage import store_reference as store_reference
from platform_core.model_gateway.maintenance import clear_usage_sessions as clear_usage_sessions
from platform_core.model_gateway.maintenance import purge_usage_logs as purge_usage_logs

# The conversation helper lives only in
# `platform_core.conversation` (G-64).
CONVERSATION_HEADER = conversation.CONVERSATION_HEADER
session_id = conversation.session_id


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
	speech_locale=None,
	audio_output=False,
):
	"""Complete a request on a configured route under the current user's permissions.

	speech_locale names the language and region of the speech, such as de-CH or ar-SA.
	The route then picks only a model that supports that locale (CC-P321).
	"""
	template_options = {}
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
	return gateway.complete(route, messages, tools=tools, schema=schema, limit=limit, **template_options)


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
