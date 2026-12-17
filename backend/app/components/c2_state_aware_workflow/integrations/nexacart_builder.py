"""NexaCart inputs for building workflow models, and fixture bindings for the built models.

Tool names and parameters are read from the running NexaCart QA harness. The observable state
fields and the test-data options are the ones the harness snapshot and fixtures support (the same
ones the reference workflows use).
"""

from typing import Any

from app.components.c2_state_aware_workflow.contracts.app_binding import (
    AppTestDataBinding,
    binding_from_assumptions,
)
from app.shared.aut.connected_apps import (
    NEXACART_APP_NAME,
    AppDescriptionError,
    workflow_description,
)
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


def _parameter_type(spec: Any) -> str:
    declared = (spec or {}).get("type")
    if isinstance(declared, list):
        # JSON Schema allows several types, e.g. ["string", "number"]; describe it by the first.
        declared = next((t for t in declared if t != "null"), None)
    return _JSON_TYPES.get(declared, "string") if isinstance(declared, str) else "string"


def tool_specifications(capabilities: dict[str, Any]) -> list[ToolSpecification]:
    """Convert the harness tool registry into C2 tool specifications, without renaming anything."""
    specs = []
    for tool in capabilities.get("tools", []):
        schema = tool.get("parameters") or {}
        required = set(schema.get("required") or [])
        params = [
            ToolParameterSpec(
                name=name,
                type=_parameter_type(spec),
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


def builder_inputs(
    capabilities: dict[str, Any], app_name: str = NEXACART_APP_NAME
) -> dict[str, Any]:
    """Tools, observable state fields and test data of the connected application.

    An application describes its own fields and test data (``workflowTesting``). NexaCart predates
    that, so its fields and test data are the ones declared above. Raises AppDescriptionError.
    """
    description = workflow_description(capabilities)
    if description is not None:
        keys = description["record_keys"]
        return {
            "application": description["application_name"],
            "domain": description["domain"],
            "tool_specifications": [
                t.model_dump(mode="json") for t in tool_specifications(capabilities)
            ],
            "observable_state_mappings": [
                ObservableStateMapping(
                    entity_type=item["entity"],
                    primary_key=keys[0] if keys else "id",
                    observable_fields=item["fields"],
                    description=item.get("description") or None,
                ).model_dump(mode="json")
                for item in description["state_fields"]
            ],
            "fixtures": [
                {"fixture_id": item["id"], "description": item["description"]}
                for item in description["test_data"]
            ],
        }
    if app_name != NEXACART_APP_NAME:
        raise AppDescriptionError(
            "This app's testing API does not describe its state fields and test data. Add "
            "'workflowTesting' to its capabilities (see backend/docs/connecting_an_app.md)."
        )
    return {
        "application": NEXACART_APP_NAME,
        "domain": "ecommerce",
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


def binding_for_test_data(
    capabilities: dict[str, Any], test_data_id: str, app_name: str
) -> AppTestDataBinding | None:
    """Binding for a self-describing app; None for NexaCart. Raises AppDescriptionError."""
    description = workflow_description(capabilities)
    if description is None:
        if app_name == NEXACART_APP_NAME:
            return None
        raise AppDescriptionError(
            "This app's testing API does not describe its test data (workflowTesting)."
        )
    item = next((i for i in description["test_data"] if i["id"] == test_data_id), None)
    if item is None:
        available = [i["id"] for i in description["test_data"]]
        raise AppDescriptionError(
            f"{description['application_name']} has no test data '{test_data_id}'. "
            f"Available: {available}."
        )
    return AppTestDataBinding(
        application=description["application_name"],
        test_data_id=item["id"],
        description=item["description"],
        fixture=item["fixture"],
        record_keys=description["record_keys"],
        state_changing_tools=sorted(
            t["name"] for t in capabilities.get("tools", []) if t.get("isStateChanging")
        ),
    )


def application_for_definition(model: EFSMModelDefinition) -> str:
    """Name of the application a runnable model belongs to."""
    binding = binding_from_assumptions(model.assumptions)
    return binding.application if binding else NEXACART_APP_NAME


def workflow_for_definition(model: EFSMModelDefinition) -> NexaCartWorkflow | None:
    """The NexaCart test data a model runs on: a reference workflow, or a built model's binding."""
    reference = nexacart_workflow_for_model(model.model_id)
    if reference is not None:
        return reference
    if model.builder_version != SYNTHESIS_BUILDER_VERSION:
        return None
    rejecting = set(model.accepting_state_ids) <= set(model.rejection_state_ids)

    def bound(fixture_id: str, fixture_definition: dict[str, Any]) -> NexaCartWorkflow:
        return NexaCartWorkflow(
            model_id=model.model_id,
            title=model.name,
            kind="REJECTION" if rejecting else "ACCEPTING",
            builder=lambda _project_id, _model=model: _model,
            fixture_id=fixture_id,
            fixture_definition=fixture_definition,
            business_rules=sorted(
                {r for t in model.transitions for r in t.source_rules}
            ),
        )

    binding = binding_from_assumptions(model.assumptions)
    if binding is not None:
        return bound(binding.test_data_id, binding.fixture)
    for assumption in model.assumptions:
        if not assumption.startswith(NEXACART_FIXTURE_ASSUMPTION_PREFIX):
            continue
        fixture_id = assumption.removeprefix(NEXACART_FIXTURE_ASSUMPTION_PREFIX)
        option = FIXTURE_OPTIONS.get(fixture_id)
        if option is None:
            return None
        return bound(fixture_id, option[1])
    return None


def is_reference_model_id(model_id: str) -> bool:
    return model_id in NEXACART_WORKFLOWS
