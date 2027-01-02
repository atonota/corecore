# SPDX-License-Identifier: MIT
"""User-visible notes of the conductor: why the work stopped and why a task was not completed.

Each text is English source text. The conductor translates it into the user's language.
"""

from .conductor_budget import STOP_COST, STOP_STEPS, STOP_TIME

STOP_MESSAGES = {
	STOP_STEPS: "The request stopped because it reached its step limit.",
	STOP_TIME: "The request stopped because it reached its time limit.",
	STOP_COST: "The request stopped because it reached its cost limit.",
}
LIMIT_NOTES = {
	STOP_STEPS: "Task {0} was not run because the request reached its step limit.",
	STOP_TIME: "Task {0} was not run because the request reached its time limit.",
	STOP_COST: "Task {0} was not run because the request reached its cost limit.",
}
# The limit stopped a retry or the fallback of a task that had already run once.
UNFINISHED_LIMIT_NOTES = {
	STOP_STEPS: "Task {0} was not completed because the request reached its step limit.",
	STOP_TIME: "Task {0} was not completed because the request reached its time limit.",
	STOP_COST: "Task {0} was not completed because the request reached its cost limit.",
}
# A refused task names its real reason. A note never carries the refusal's own text, because that
# text may hold a record name or a value.
REFUSAL_NOTES = {
	"suspicious_instruction": "Task {0} was stopped because its input contained a suspicious instruction.",
	"invalid_arguments": "Task {0} was stopped because its input was not valid.",
	"identity_changed": "Task {0} was stopped because specialist {1} tried to act as another user.",
	"invalid_preview": "Task {0} was stopped because specialist {1} prepared an invalid preview.",
	"unresolved_unknown": "Task {0} was stopped because the result of an earlier action is unknown. A person must check that action first.",
}
