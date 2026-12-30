# SPDX-License-Identifier: MIT
"""HTTP specialist adapter for the separate HUF visual workflow trial service (CC-P396)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import frappe
from frappe import _
from pydantic import BaseModel, ConfigDict, Field

from platform_core.privacy.masking import mask_text

from . import access, agent_token
from .errors import CONTEXT, ToolDenied

SPECIALIST_SHORT_NAME = "huf_workflow"
SPECIALIST_NAME = f"plt_{SPECIALIST_SHORT_NAME}"
TRIAL_CONFIG_KEY = "huf_trial"
PINNED_VERSION = "1.0.0-beta.13"
PINNED_COMMIT = "f579de2d310fe98c945c16c6fa8d15686001621e"
REQUIRED_LICENSE = "AGPL-3.0"
SOURCE_URL = "https://github.com/tridz-dev/huf"
API_RUN_PATH = "/huf/api/v1/responses"
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_RESPONSE_BYTES = 64 * 1024
# HUF may have run the workflow, so the conductor must not send the same POST again.
RESULT_UNKNOWN_CODE = "specialist_result_unknown"
# Named tuples keep the file readable for the security scan, which still runs on Python 3.12.
_INVALID_JSON = (ValueError, RecursionError)
_REPLY_BROKEN = (HTTPException, OSError)


class _NoRedirect(HTTPRedirectHandler):
	def redirect_request(self, req, fp, code, msg, headers, newurl):
		return None


_DEFAULT_OPENER = build_opener(_NoRedirect())


def _valid_https_url(raw_url: str) -> str | None:
	if any(ord(char) <= 32 or ord(char) == 127 for char in raw_url):
		return None
	cleaned = raw_url.rstrip("/")
	parsed = urlsplit(cleaned)
	if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
		return None
	return None if parsed.query or parsed.fragment else cleaned


@dataclass(frozen=True)
class HufTrialSettings:
	site: str
	service_url: str
	version: str
	source_url: str
	license: str
	# Workflow IDs this site may run. An empty list lets no workflow run.
	workflows: frozenset[str] = frozenset()

	@classmethod
	def parse(cls, raw_record: Any) -> HufTrialSettings | None:
		if not isinstance(raw_record, Mapping):
			return None
		fields = {
			name: raw_record.get(name) for name in ("site", "service_url", "version", "source_url", "license")
		}
		if not all(isinstance(entry, str) and entry.strip() for entry in fields.values()):
			return None
		if (origin := _valid_https_url(fields["service_url"].strip())) is None:
			return None
		parsed = cls(
			fields["site"].strip(),
			origin,
			fields["version"].strip(),
			fields["source_url"].strip().rstrip("/"),
			fields["license"].strip(),
			_workflow_list(raw_record.get("workflows")),
		)
		return (
			parsed
			if (parsed.version, parsed.license, parsed.source_url)
			== (PINNED_VERSION, REQUIRED_LICENSE, SOURCE_URL)
			else None
		)


def _workflow_list(raw_list: Any) -> frozenset[str]:
	if not isinstance(raw_list, list) or not all(isinstance(entry, str) for entry in raw_list):
		return frozenset()
	return frozenset(entry.strip() for entry in raw_list if entry.strip())


class HufWorkflowArguments(BaseModel):
	model_config = ConfigDict(strict=True, extra="forbid")
	workflow_id: str = Field(min_length=1, max_length=140, description="Workflow ID on the HUF service.")
	prompt: str = Field(min_length=1, max_length=4000, description="Request text sent to the HUF workflow.")


class HufWorkflowOutput(BaseModel):
	model_config = ConfigDict(extra="forbid")
	run_id: str
	status: str
	output_text: str
	version: str
	license: str
	source_url: str


class HufHttpClient:
	def __init__(self, opener: Any = None) -> None:
		self._opener = opener

	def post_json(
		self,
		endpoint_url: str,
		payload: Mapping[str, Any],
		*,
		bearer_token: str,
		timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
		conversation_id: str | None = None,
	) -> dict[str, Any]:
		if _valid_https_url(endpoint_url) is None:
			raise self._unavailable()
		headers = {
			"Content-Type": "application/json",
			"Accept": "application/json",
			"Authorization": f"Bearer {bearer_token}",
		}
		if conversation_id:
			headers["X-Conversation-Id"] = conversation_id
		outbound = Request(
			endpoint_url, data=json.dumps(dict(payload)).encode("utf-8"), headers=headers, method="POST"
		)
		opener = self._opener if self._opener is not None else _DEFAULT_OPENER
		try:
			with opener.open(outbound, timeout=timeout_seconds) as http_reply:
				status_code, raw_bytes = (
					getattr(http_reply, "status", 200),
					http_reply.read(MAX_RESPONSE_BYTES + 1),
				)
		except HTTPError as http_error:
			# HUF answered with an error status, so it did not run the workflow.
			http_error.close()
			raise self._unavailable() from None
		except URLError as url_error:
			# A refused or unresolved connection never reached HUF. A timeout may have.
			if isinstance(url_error.reason, TimeoutError):
				raise self.result_unknown() from None
			raise self._unavailable() from None
		except _REPLY_BROKEN:
			# The request was sent and the reply broke off or timed out.
			raise self.result_unknown() from None
		if status_code != 200 or len(raw_bytes) > MAX_RESPONSE_BYTES:
			raise self.result_unknown()
		try:
			decoded = json.loads(raw_bytes)
		except _INVALID_JSON:
			raise self.result_unknown() from None
		if not isinstance(decoded, dict):
			raise self.result_unknown()
		return decoded

	@staticmethod
	def _unavailable() -> ToolDenied:
		return ToolDenied(
			"specialist_error", _("The HUF workflow service is not available.", context=CONTEXT)
		)

	@staticmethod
	def result_unknown() -> ToolDenied:
		return ToolDenied(
			RESULT_UNKNOWN_CODE,
			_("The HUF workflow may have run, so it is not started again.", context=CONTEXT),
		)


class HufSpecialist:
	def __init__(
		self,
		*,
		settings_reader: Callable[[], Any] | None = None,
		site_reader: Callable[[], str | None] | None = None,
		token_scope: Callable[[str], AbstractContextManager[str]] = agent_token.specialist_token,
		http_client: HufHttpClient | None = None,
		conversation_reader: Callable[[], str | None] = access.session_id,
	) -> None:
		self._settings_reader = settings_reader or (lambda: frappe.conf.get(TRIAL_CONFIG_KEY))
		self._site_reader = site_reader or (lambda: getattr(frappe.local, "site", None))
		self._token_scope = token_scope
		self._http_client = http_client or HufHttpClient()
		self._conversation_reader = conversation_reader

	def open_settings(self) -> HufTrialSettings | None:
		"""Return validated trial settings when open on the active trial site."""
		parsed = HufTrialSettings.parse(self._settings_reader())
		return parsed if parsed is not None and parsed.site == self._site_reader() else None

	def status(self) -> dict[str, Any]:
		"""Return the declared version, pinned commit, license, source URL and trial status of HUF.

		The running service is not asked for its version, so the version is the declared one.
		"""
		open_settings = self.open_settings()
		return {
			"specialist": SPECIALIST_NAME,
			"open": open_settings is not None,
			"declared_version": PINNED_VERSION,
			"pinned_commit": PINNED_COMMIT,
			"license": REQUIRED_LICENSE,
			"source_url": SOURCE_URL,
			"service_url": open_settings.service_url if open_settings is not None else None,
		}

	def run(self, workflow_id: str, prompt: str) -> dict[str, Any]:
		"""Run one workflow turn against the separate HUF service."""
		if (open_settings := self.open_settings()) is None:
			raise ToolDenied(
				"specialist_disabled",
				_("Specialist {0} is switched off.", context=CONTEXT).format(SPECIALIST_NAME),
			)
		if workflow_id not in open_settings.workflows:
			raise ToolDenied(
				"permission",
				_("Workflow {0} is not on the HUF list of this site.", context=CONTEXT).format(workflow_id),
			)
		active_conversation = self._conversation_reader()
		# HUF is an outside service. Like every model path, it gets the shared mask (privacy/masking.py).
		outbound = {
			"agent_id": workflow_id,
			"input": mask_text(prompt),
			"conversation_id": active_conversation,
		}
		with self._token_scope(SPECIALIST_SHORT_NAME) as bearer_token:
			reply = self._http_client.post_json(
				f"{open_settings.service_url}{API_RUN_PATH}",
				outbound,
				bearer_token=bearer_token,
				timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
				conversation_id=active_conversation,
			)
		run_id, run_status, output_text = reply.get("run_id"), reply.get("status"), reply.get("output_text")
		if not all(isinstance(part, str) and part.strip() for part in (run_id, run_status, output_text)):
			raise HufHttpClient.result_unknown()
		return {
			"run_id": run_id.strip(),
			"status": run_status.strip(),
			"output_text": output_text.strip(),
			"version": open_settings.version,
			"license": open_settings.license,
			"source_url": open_settings.source_url,
		}


def declare() -> list[dict[str, Any]]:
	"""Return the `ai_tools` specialist declaration for the separate HUF trial service."""
	open_settings = HufSpecialist().open_settings()
	destination = f"{open_settings.service_url}{API_RUN_PATH}" if open_settings is not None else SOURCE_URL
	return [
		{
			"name": SPECIALIST_SHORT_NAME,
			"specialist": True,
			"description": "Run a visual workflow on the separate HUF trial service.",
			"non_goals": ["Does not copy HUF code into platform_core.", "Does not bypass human approval."],
			"connection_type": "http",
			"arguments": "platform_core.ai.huf_specialist.HufWorkflowArguments",
			"output_schema": "platform_core.ai.huf_specialist.HufWorkflowOutput",
			"kind": "read",
			"roles": [],
			"max_risk_level": "R0",
			"identity_propagation": "agent_token",
			"license": REQUIRED_LICENSE,
			"version": PINNED_VERSION,
			"data_destination": destination,
			"timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
			"max_cost": "0.05",
			"fallback_specialist": None,
			"enabled": open_settings is not None,
			"handler": "platform_core.ai.huf_specialist.run_workflow",
		}
	]


def run_workflow(workflow_id: str, prompt: str) -> dict[str, Any]:
	"""Execute one HUF workflow turn on the separate trial service."""
	return HufSpecialist().run(workflow_id=workflow_id, prompt=prompt)
