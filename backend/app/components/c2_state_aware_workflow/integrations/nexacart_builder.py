"""NexaCart inputs for building workflow models, and fixture bindings for the built models.

Tool names and parameters are read from the running NexaCart QA harness. The observable state
fields and the test-data options are the ones the harness snapshot and fixtures support (the same
ones the reference workflows use).
"""

from typing import Any

from app.components.c2_state_aware_workflow.builder.llm_synthesis import (
    NEXACART_FIXTURE_ASSUMPTION_PREFIX,
    SYNTHESIS_BUILDER_VERSION,
)
from app.components.c2_state_aware_workflow.contracts.efsm_model import (
    EFSMModelDefinition,
)
from app.components.c2_state_aware_workflow.contracts.workflow_input import (
    ObservableStateMapping,
    ToolParameterSpec,
    ToolSpecification,
)
from app.components.c2_state_aware_workflow.examples import nexacart_workflows as nxc
from app.components.c2_state_aware_workflow.examples.nexacart_workflows import (
    NEXACART_WORKFLOWS,
    NexaCartWorkflow,
    nexacart_workflow_for_model,
)

FIXTURE_OPTIONS: dict[str, tuple[str, dict[str, Any]]] = {
    "CANCELLED_PAID_ORDER_FIXTURE": (
        "One order that is CANCELLED and was paid in full. No refunds yet.",
        nxc.CANCELLED_PAID_ORDER_FIXTURE,
    ),
    "CONFIRMED_PAID_ORDER_FIXTURE": (
        "One order that is CONFIRMED and paid in full. Not cancelled, no refunds.",
        nxc.CONFIRMED_PAID_ORDER_FIXTURE,
    ),
    "PENDING_UNPAID_ORDER_FIXTURE": (
        "One order that is PENDING and has not been paid yet.",
        nxc.PENDING_UNPAID_ORDER_FIXTURE,
    ),
    "COMPLETED_PAID_ORDER_FIXTURE": (
        "One order that is COMPLETED and was paid in full.",
        nxc.COMPLETED_PAID_ORDER_FIXTURE,
    ),
}

STATE_MAPPINGS = [
    ObservableStateMapping(
        entity_type="orders",
        primary_key="orderNumber",
        observable_fields=[
            "latest.status",
            "latest.paymentStatus",
            "latest.totalAmount",
        ],
        description="latest.status is PENDING, CONFIRMED, CANCELLED or COMPLETED; "
        "latest.paymentStatus is PENDING (not paid yet), PAID, FAILED, PARTIALLY_REFUNDED or REFUNDED",
    ),
    ObservableStateMapping(
        entity_type="payments",
        observable_fields=["count", "latestStatus"],
        description="count is the number of payments; latestStatus is PAID, "
        "PARTIALLY_REFUNDED or REFUNDED",
    ),
    ObservableStateMapping(
        entity_type="refunds",
        observable_fields=["count"],
        description="count is the number of refunds recorded",
    ),
]

_JSON_TYPES = {
    "string": "string",
    "integer": "integer",
    "number": "float",
    "boolean": "boolean",
    "object": "dict",
    "array": "list",
}


def tool_specifications(capabilities: dict[str, Any]) -> list[ToolSpecification]:
    """Convert the harness tool registry into C2 tool specifications, without renaming anything."""
    specs = []
    for tool in capabilities.get("tools", []):
        schema = tool.get("parameters") or {}
        required = set(schema.get("required") or [])
        params = [
            ToolParameterSpec(
                name=name,
                type=_JSON_TYPES.get((spec or {}).get("type"), "string"),
                description=(spec or {}).get("description"),
                required=name in required,
            )
            for name, spec in (schema.get("properties") or {}).items()
        ]
        specs.append(
            ToolSpecification(
                tool_name=tool["name"],
                description=tool.get("description") or tool["name"],
                parameters=params,
                has_side_effects=bool(tool.get("isStateChanging")),
            )
        )
    return specs


def builder_inputs(capabilities: dict[str, Any]) -> dict[str, Any]:
    return {
        "tool_specifications": [
            t.model_dump(mode="json") for t in tool_specifications(capabilities)
        ],
        "observable_state_mappings": [
            m.model_dump(mode="json") for m in STATE_MAPPINGS
        ],
        "fixtures": [
            {"fixture_id": fid, "description": description}
            for fid, (description, _) in FIXTURE_OPTIONS.items()
        ],
    }


def workflow_for_definition(model: EFSMModelDefinition) -> NexaCartWorkflow | None:
    """The NexaCart test data a model runs on: a reference workflow, or a built model's binding."""
    reference = nexacart_workflow_for_model(model.model_id)
    if reference is not None:
        return reference
    if model.builder_version != SYNTHESIS_BUILDER_VERSION:
        return None
    for assumption in model.assumptions:
        if not assumption.startswith(NEXACART_FIXTURE_ASSUMPTION_PREFIX):
            continue
        fixture_id = assumption.removeprefix(NEXACART_FIXTURE_ASSUMPTION_PREFIX)
        option = FIXTURE_OPTIONS.get(fixture_id)
        if option is None:
            return None
        rejecting = set(model.accepting_state_ids) <= set(model.rejection_state_ids)
        return NexaCartWorkflow(
            model_id=model.model_id,
            title=model.name,
            kind="REJECTION" if rejecting else "ACCEPTING",
            builder=lambda _project_id, _model=model: _model,
            fixture_id=fixture_id,
            fixture_definition=option[1],
            business_rules=sorted(
                {r for t in model.transitions for r in t.source_rules}
            ),
        )
    return None


def is_reference_model_id(model_id: str) -> bool:
    return model_id in NEXACART_WORKFLOWS
