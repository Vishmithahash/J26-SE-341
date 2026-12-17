"""Test-data binding of a workflow model built for a connected application.

A model drafted for NexaCart is bound to one of the NexaCart fixtures by id. A model drafted for
any other application carries the application's name, the chosen test data and the fields that
identify the seeded record as one assumption, so they are part of what the reviewer approves and
of the model's content hash. This module has no dependencies on the rest of C2.
"""

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

APP_TEST_DATA_ASSUMPTION_PREFIX = "app_test_data:"
# NexaCart names the seeded order by its order number.
NEXACART_RECORD_KEYS = ("orderNumber",)


@dataclass(frozen=True)
class AppTestDataBinding:
    application: str
    test_data_id: str
    description: str
    fixture: dict[str, Any]
    record_keys: list[str] = field(default_factory=list)
    state_changing_tools: list[str] = field(default_factory=list)

    def to_assumption(self) -> str:
        return APP_TEST_DATA_ASSUMPTION_PREFIX + json.dumps(
            asdict(self), sort_keys=True, separators=(",", ":")
        )


def binding_from_assumptions(assumptions: Iterable[str]) -> AppTestDataBinding | None:
    for assumption in assumptions:
        if not assumption.startswith(APP_TEST_DATA_ASSUMPTION_PREFIX):
            continue
        try:
            raw = json.loads(assumption.removeprefix(APP_TEST_DATA_ASSUMPTION_PREFIX))
            binding = AppTestDataBinding(**raw)
        except (ValueError, TypeError):
            return None
        if (
            not isinstance(binding.application, str)
            or not binding.application
            or not isinstance(binding.test_data_id, str)
            or not isinstance(binding.fixture, dict)
            or not isinstance(binding.record_keys, list)
            or not isinstance(binding.state_changing_tools, list)
        ):
            return None
        return binding
    return None


def record_keys_for(assumptions: Iterable[str]) -> tuple[str, ...]:
    """Fields that identify the seeded record, in tool arguments and in the fixture context."""
    binding = binding_from_assumptions(assumptions)
    return tuple(binding.record_keys) if binding else NEXACART_RECORD_KEYS
