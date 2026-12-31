# SPDX-License-Identifier: MIT
"""Shared paths and samples for the gate self-tests."""

from pathlib import Path

COMMAND = Path(__file__).resolve().parents[1] / "bin" / "ai-readiness"
GATE = COMMAND.parents[1] / "ai_readiness" / "gate.py"
SCRATCH = COMMAND.parents[2] / ".pane" / "scratch"
APP = "apps/sample_app/sample_app"
DOCTYPE = f"{APP}/records/doctype/contact_card/contact_card.json"
CONTRACT = "contracts/sample_app.openapi.yaml"

READ_REGISTRATION = (
    'def declare():\n    "Register tools."\n'
    '    return [{"description": "Read a card.", "kind": "read", "handler": "sample_app.tools.run"}]\n'
)
