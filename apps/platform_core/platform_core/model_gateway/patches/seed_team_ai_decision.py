"""Initialize the organization decision when deploying team AI settings."""

from platform_core.model_gateway import policy


def execute():
	policy.seed_team_decision()
