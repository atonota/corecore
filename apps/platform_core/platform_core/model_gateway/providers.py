# SPDX-License-Identifier: MIT
"""Provider interface of the model gateway (CC-143).

The gateway takes a provider class from outside. Every provider turns its own
response into one shared result type. A provider is started only when it
supports every capability the request needs.
"""

import logging
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass

import requests

from platform_core.model_gateway import adapters, policy

LOGGER = logging.getLogger(__name__)

TEXT = "text"
TOOLS = "tools"
JSON_SCHEMA = "json_schema"
# A model that reads images declares this capability (CC-145).
VISION = "vision"
# A model that serves the machine translation task declares this capability (CC-P300).
TRANSLATION = "translation"
# A model that hears recorded speech or answers with speech declares these (CC-P321).
AUDIO_INPUT = "audio_input"
AUDIO_OUTPUT = "audio_output"


# The failure codes the gateway knows. A provider may raise only these (CC-147).
FAILURE_CODES = frozenset(
	{
		"authentication",
		"configuration",
		"connect_failed",
		"endpoint_unavailable",
		"forbidden",
		"invalid_response",
		"not_sent",
		"rate_limit",
		"rejected",
		"reservation_lost",
		"timeout",
		"unsupported_capability",
		"upstream",
	}
)


def common_failure(error):
	"""Turn any provider failure into one GatewayError with a known code.

	The provider's own message is dropped. It can hold a key, a token or a
	connection address. Only the code reaches the log, the ledger and the user.
	"""
	if isinstance(error, adapters.GatewayError):
		if error.code in FAILURE_CODES:
			return adapters.GatewayError(error.code, may_be_billed=error.may_be_billed)
		code = "upstream"
	elif isinstance(error, requests.ConnectTimeout):
		code = "connect_failed"
	elif isinstance(error, TimeoutError | requests.Timeout):
		code = "timeout"
	elif isinstance(error, ConnectionError | requests.ConnectionError):
		code = "connect_failed"
	else:
		code = "upstream"
	LOGGER.warning("Model provider failed: %s (%s)", code, type(error).__name__)
	# The request may have reached the provider, so the attempt may be billed.
	return adapters.GatewayError(code, may_be_billed=True)


def _count(tokens):
	return tokens is None or (type(tokens) is int and tokens >= 0)


def _valid_quality_score(score):
	return (
		score is None
		or (
			isinstance(score, (int, float))
			and not isinstance(score, bool)
			and math.isfinite(score)
			and 0.0 <= float(score) <= 1.0
		)
	)


def _audio(audio):
	return audio is None or (
		isinstance(audio, dict)
		and set(audio) == {"media_type", "data"}
		and audio["media_type"] in policy.AUDIO_TYPES
		and isinstance(audio["data"], str)
		and audio["data"] != ""
	)


@dataclass(frozen=True)
class ModelResult:
	"""The one result shape that every provider returns."""

	api: str
	model: str
	text: str
	tool_calls: tuple = ()
	input_tokens: int | None = None
	output_tokens: int | None = None
	quality_score: float | None = None
	# Spoken answer of a speech model, as inline data (CC-P321).
	audio: dict | None = None
	# True when the provider stopped at the output limit (CC-P372).
	truncated: bool = False

	def __post_init__(self):
		if (
			not isinstance(self.text, str)
			or not isinstance(self.tool_calls, tuple)
			or any(not isinstance(call, dict) for call in self.tool_calls)
			or not _count(self.input_tokens)
			or not _count(self.output_tokens)
			or not _valid_quality_score(self.quality_score)
			or not _audio(self.audio)
			or type(self.truncated) is not bool
		):
			raise adapters.GatewayError("invalid_response")
		if self.quality_score is not None:
			object.__setattr__(self, "quality_score", float(self.quality_score))

	def as_dict(self):
		payload = {
			"api": self.api,
			"model": self.model,
			"text": self.text,
			"tool_calls": [dict(call) for call in self.tool_calls],
			"usage": {"input": self.input_tokens, "output": self.output_tokens},
		}
		if self.quality_score is not None:
			payload["quality_score"] = self.quality_score
		if self.audio is not None:
			payload["audio"] = dict(self.audio)
		if self.truncated:
			payload["truncated"] = True
		return payload


def input_capabilities(request):
	"""Return the capabilities that the media types of a request need from a model.

	An image needs vision. Recorded speech needs audio input. A spoken answer
	needs audio output (CC-P321).
	"""
	needed = set()
	if policy.has_image(request.messages):
		needed.add(VISION)
	if policy.has_audio(request.messages):
		needed.add(AUDIO_INPUT)
	if getattr(request, "audio_output", False):
		needed.add(AUDIO_OUTPUT)
	return frozenset(needed)


def required_capabilities(request):
	"""Return the capabilities a parsed request needs from a provider."""
	request_task = getattr(request, "task", "completion")
	if request_task == TRANSLATION:
		needed = {TRANSLATION, *input_capabilities(request)}
		if request.tools:
			needed.add(TOOLS)
		return frozenset(needed)
	needed = {TEXT, *input_capabilities(request)}
	if request.tools:
		needed.add(TOOLS)
	if request.schema is not None:
		needed.add(JSON_SCHEMA)
	return frozenset(needed)


class ModelProvider(ABC):
	"""A model provider. Subclasses declare their capabilities and two steps."""

	capabilities: frozenset = frozenset()

	def __init__(self, endpoint):
		self.endpoint = endpoint

	@classmethod
	def supports(cls, request):
		return required_capabilities(request) <= cls.capabilities

	@abstractmethod
	def send(self, model, request, **options):
		"""Send one request and return the provider's own response."""

	@abstractmethod
	def to_result(self, model, raw):
		"""Turn the provider's own response into a ModelResult."""


class HttpProvider(ModelProvider):
	"""The built-in provider. It uses the HTTP adapters of the gateway."""

	capabilities = frozenset({TEXT, TOOLS, JSON_SCHEMA, VISION, TRANSLATION})

	def send(self, model, request, **options):
		endpoint = self.endpoint
		if isinstance(endpoint, adapters.Endpoint):
			# The key is read only now, on the site of the request (CC-144).
			endpoint = endpoint.resolved()
		return adapters.complete_answer(
			endpoint,
			model,
			request.messages,
			request.limit,
			tools=request.tools,
			schema=request.schema,
			**options,
		)

	def to_result(self, model, raw):
		# adapters.complete has already normalized and checked the response.
		usage = raw.get("usage") or {}
		return ModelResult(
			api=raw.get("api", getattr(self.endpoint, "api", "")),
			model=raw.get("model", model),
			text=raw["text"],
			tool_calls=tuple(raw.get("tool_calls") or ()),
			input_tokens=usage.get("input"),
			output_tokens=usage.get("output"),
			truncated=raw.get("truncated") is True,
		)


BUILT_IN = {adapter: HttpProvider for adapter in adapters.PATHS}


def for_adapter(adapter):
	"""Return the provider class of a configured adapter."""
	return BUILT_IN.get(adapter, HttpProvider)


class ProviderClient:
	"""Runs one request through a provider class that the caller supplies."""

	def __init__(self, provider_class):
		if not (isinstance(provider_class, type) and issubclass(provider_class, ModelProvider)):
			raise TypeError("provider_class must be a ModelProvider subclass")
		self.provider_class = provider_class

	def supports(self, request):
		return self.provider_class.supports(request)

	def complete(self, endpoint, model, request, **options):
		# Check first. A provider that cannot serve the request is never started.
		if not self.supports(request):
			raise adapters.GatewayError("unsupported_capability", may_be_billed=False)
		provider = self.provider_class(endpoint)
		try:
			raw = provider.send(model, request, **options)
		except Exception as failure:
			raise common_failure(failure) from None
		try:
			answer = provider.to_result(model, raw)
		except adapters.GatewayError as failure:
			raise common_failure(failure) from None
		except Exception:
			# The provider already answered, so the attempt may be billed.
			raise adapters.GatewayError("invalid_response") from None
		if not isinstance(answer, ModelResult):
			raise adapters.GatewayError("invalid_response")
		return answer
