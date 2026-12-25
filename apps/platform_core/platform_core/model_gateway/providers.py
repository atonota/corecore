# SPDX-License-Identifier: MIT
"""Provider interface of the model gateway (CC-143).

The gateway takes a provider class from outside. Every provider turns its own
response into one shared result type. A provider is started only when it
supports every capability the request needs.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from platform_core.model_gateway import adapters, policy

TEXT = "text"
TOOLS = "tools"
JSON_SCHEMA = "json_schema"
# A model that reads images declares this capability (CC-145).
VISION = "vision"


def _count(tokens):
	return tokens is None or (type(tokens) is int and tokens >= 0)


@dataclass(frozen=True)
class ModelResult:
	"""The one result shape that every provider returns."""

	api: str
	model: str
	text: str
	tool_calls: tuple = ()
	input_tokens: int | None = None
	output_tokens: int | None = None

	def __post_init__(self):
		if (
			not isinstance(self.text, str)
			or not isinstance(self.tool_calls, tuple)
			or any(not isinstance(call, dict) for call in self.tool_calls)
			or not _count(self.input_tokens)
			or not _count(self.output_tokens)
		):
			raise adapters.GatewayError("invalid_response")

	def as_dict(self):
		return {
			"api": self.api,
			"model": self.model,
			"text": self.text,
			"tool_calls": [dict(call) for call in self.tool_calls],
			"usage": {"input": self.input_tokens, "output": self.output_tokens},
		}


def input_capabilities(request):
	"""Return the capabilities that the input types of a request need from a model."""
	return frozenset({VISION}) if policy.has_image(request.messages) else frozenset()


def required_capabilities(request):
	"""Return the capabilities a parsed request needs from a provider."""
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

	capabilities = frozenset({TEXT, TOOLS, JSON_SCHEMA, VISION})

	def send(self, model, request, **options):
		endpoint = self.endpoint
		if isinstance(endpoint, adapters.Endpoint):
			# The key is read only now, on the site of the request (CC-144).
			endpoint = endpoint.resolved()
		return adapters.complete(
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
		raw = provider.send(model, request, **options)
		try:
			answer = provider.to_result(model, raw)
		except (KeyError, IndexError, TypeError, ValueError):
			# The provider already answered, so the attempt may be billed.
			raise adapters.GatewayError("invalid_response") from None
		if not isinstance(answer, ModelResult):
			raise adapters.GatewayError("invalid_response")
		return answer
