"""Regenerate the checked-in JSON Schema contracts for supervised agent messages."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_studio.agents.contracts import (
    ContinuityPacket,
    ImplementerResult,
    OrchestratorSummary,
    TaskAuthorization,
    TaskRequest,
    ValidatorResult,
)

ROOT = Path(__file__).resolve().parents[2]
MODELS = {
    "agent-task-v1.schema.json": TaskRequest,
    "agent-task-authorization-v1.schema.json": TaskAuthorization,
    "agent-implementer-result-v1.schema.json": ImplementerResult,
    "agent-validator-result-v1.schema.json": ValidatorResult,
    "agent-orchestrator-summary-v1.schema.json": OrchestratorSummary,
    "agent-continuity-packet-v1.schema.json": ContinuityPacket,
}


def main() -> None:
    schema_root = ROOT / "schemas"
    for filename, model in MODELS.items():
        schema: dict[str, Any] = model.model_json_schema(mode="validation")
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["$id"] = f"https://agent-studio.local/schemas/{filename}"
        (schema_root / filename).write_text(
            json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
