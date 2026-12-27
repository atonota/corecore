# SPDX-License-Identifier: MIT
"""Site-local label counters in Prometheus text format 0.0.4."""

import logging

METRIC = "platform_label_fallbacks_total"


class LabelFallbacks:
	"""Use one atomic Redis increment per language and DocType per schema."""

	def __init__(self, cache):
		self.cache = cache

	def record(self, language: str, context: str, count: int) -> None:
		if self.cache is None:
			return
		try:
			with self.cache.pipeline() as pipe:
				pipe.hincrby(self.cache.make_key(METRIC), f"{language}:{context}", count)
				pipe.execute()
		except Exception:
			# A telemetry outage must not prevent the user from reading the schema.
			logging.getLogger(__name__).warning("Could not update label fallback counters")

	def render(self) -> str:
		with self.cache.pipeline() as pipe:
			pipe.hgetall(self.cache.make_key(METRIC))
			(values,) = pipe.execute()
		lines = [
			f"# HELP {METRIC} Labels displayed in the source language after translation misses.",
			f"# TYPE {METRIC} counter",
		]
		for field, count in sorted(values.items()):
			language, context = field.decode().split(":", 1)
			context = context.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
			lines.append(f'{METRIC}{{language="{language}",context="{context}"}} {int(count)}')
		return "\n".join(lines) + "\n"
