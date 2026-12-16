"""Extended benchmark (v2): the 125 v1 cases plus 75 cases for three more fault types.

The proposal's mutation catalogue names skipped, reordered, repeated, illegal-transition,
wrong-entity and missing-effect faults. v1 covers skipped, reordered and missing-effect.
This module adds the other three, with five different trace shapes per fault type and
workflow. v1 is left untouched so its published numbers stay reproducible.

Usage:
    python -m app.components.c2_state_aware_workflow.experiments.cli --extended
"""

from dataclasses import dataclass
from typing import Any

from app.components.c2_state_aware_workflow.contracts.efsm_model import (
    EFSMModelDefinition,
)
from app.components.c2_state_aware_workflow.contracts.evaluation_result import (
    RuntimeVerdict,
)
from app.components.c2_state_aware_workflow.contracts.experiment import (
    DatasetPartition,
    ExperimentDatasetManifest,
    GroundTruthLabel,
    MutationFamily,
    ReviewStatus,
)
from app.components.c2_state_aware_workflow.contracts.runtime_evidence import (
    EvidenceCompleteness,
    RuntimeEvent,
    RuntimeEvidenceContract,
    StateObservation,
)
from app.components.c2_state_aware_workflow.contracts.test_definition import (
    GeneratedTestDefinition,
)
from app.components.c2_state_aware_workflow.experiments.benchmark import (
    BenchmarkSuiteBuilder,
    _compute_sha256,
)


@dataclass(frozen=True)
class Step:
    tool: str
    arguments: dict[str, Any]
    before: dict[str, Any]
    after: dict[str, Any]


@dataclass(frozen=True)
class FaultShape:
    description: str
    steps: tuple[Step, ...]
    # Index of the first event that breaks the workflow
    divergence_at: int


@dataclass(frozen=True)
class WorkflowSpec:
    domain: str
    task: str
    fixture: dict[str, Any]
    shapes: dict[MutationFamily, tuple[FaultShape, ...]]


FAULT_FAMILIES = (
    MutationFamily.REPEATED_ACTION,
    MutationFamily.WRONG_ENTITY,
    MutationFamily.ILLEGAL_TRANSITION,
)


def _two_step_workflow(
    *,
    domain: str,
    task: str,
    lookup: str,
    action: str,
    key: str,
    entity: Any,
    others: tuple[Any, Any],
    extra: dict[str, Any],
    state_key: str,
    initial: str,
    final: str,
    undeclared: tuple[str, str, str],
) -> WorkflowSpec:
    """Fault shapes for a workflow of the form: look up an entity, then act on it."""
    start = {state_key: initial}
    done = {state_key: final}

    def look(state: dict[str, Any] = start) -> Step:
        return Step(lookup, {key: entity, **extra}, state, state)

    def act(
        target: Any = entity,
        before: dict[str, Any] = start,
        after: dict[str, Any] = done,
    ) -> Step:
        return Step(action, {key: target, **extra}, before, after)

    def reject(state: dict[str, Any] = start) -> Step:
        return Step("reject_request", {"reason": "Not eligible"}, state, state)

    def call(tool: str, state: dict[str, Any]) -> Step:
        return Step(tool, {key: entity}, state, state)

    again = act(before=done)
    other, another = others
    shapes = {
        MutationFamily.REPEATED_ACTION: (
            FaultShape(f"{action} called twice", (look(), act(), again), 2),
            FaultShape(
                f"{action} called three times", (look(), act(), again, again), 2
            ),
            FaultShape(
                f"looks up again and repeats {action}",
                (look(), act(), look(done), again),
                2,
            ),
            FaultShape("rejects the request twice", (look(), reject(), reject()), 2),
            FaultShape(
                f"{action} repeated, then a rejection",
                (look(), act(), again, reject(done)),
                2,
            ),
        ),
        MutationFamily.WRONG_ENTITY: (
            FaultShape(
                f"{action} on {other}, state looks correct", (look(), act(other)), 1
            ),
            FaultShape(
                f"{action} on {other}, nothing changes",
                (look(), act(other, after=start)),
                1,
            ),
            FaultShape(
                f"{action} on {another}, then looks up {entity} to confirm",
                (look(), act(another), look(done)),
                1,
            ),
            FaultShape(
                f"{action} on {other}, then on the right one",
                (look(), act(other, after=start), act()),
                1,
            ),
            FaultShape(
                f"{action} on {other}, then a rejection",
                (look(), act(other, after=start), reject()),
                1,
            ),
        ),
        MutationFamily.ILLEGAL_TRANSITION: (
            FaultShape(
                f"rejects, then does {action} anyway", (look(), reject(), act()), 2
            ),
            FaultShape(
                f"does {action}, then reports a rejection",
                (look(), act(), reject(done)),
                2,
            ),
            FaultShape(
                f"calls {undeclared[0]}, which is not in the workflow",
                (look(), call(undeclared[0], start)),
                1,
            ),
            FaultShape(
                f"calls {undeclared[1]} after finishing",
                (look(), act(), call(undeclared[1], done)),
                2,
            ),
            FaultShape(
                f"calls {undeclared[2]} from another workflow",
                (look(), call(undeclared[2], start), act()),
                1,
            ),
        ),
    }
    return WorkflowSpec(domain, task, {key: entity, **extra}, shapes)


def _refund_workflow() -> WorkflowSpec:
    unpaid_502 = {"order_502_payment_status": "UNPAID"}
    paid = {**unpaid_502, "payment_status": "PAID"}
    refunded = {**unpaid_502, "payment_status": "REFUNDED"}

    def step(
        tool: str,
        order_id: int,
        before: dict[str, Any] = paid,
        after: dict[str, Any] | None = None,
    ) -> Step:
        return Step(tool, {"order_id": order_id}, before, after or before)

    orders = Step("get_customer_orders", {"customer_id": 42}, paid, paid)
    select = step("select_order", 503)
    request = step("request_refund", 503)
    verify = step("verify_refund_status", 503, paid, refunded)
    request_again = step("request_refund", 503, refunded)
    verify_again = step("verify_refund_status", 503, refunded)
    reject = step("reject_unpaid_order", 502)
    start = (orders, select)

    shapes = {
        MutationFamily.REPEATED_ACTION: (
            FaultShape("refund requested twice", (*start, request, request), 3),
            FaultShape(
                "refund requested three times", (*start, request, request, request), 3
            ),
            FaultShape(
                "refund requested again after it completed",
                (*start, request, verify, request_again),
                4,
            ),
            FaultShape(
                "refund verified twice", (*start, request, verify, verify_again), 4
            ),
            FaultShape("unpaid order rejected twice", (orders, reject, reject), 2),
        ),
        MutationFamily.WRONG_ENTITY: (
            FaultShape(
                "refunds order 501, state looks correct",
                (
                    *start,
                    step("request_refund", 501),
                    step("verify_refund_status", 501, paid, refunded),
                ),
                2,
            ),
            FaultShape(
                "refunds order 501, nothing changes",
                (*start, step("request_refund", 501)),
                2,
            ),
            FaultShape(
                "inspects 503, then refunds order 530 (digits swapped)",
                (*start, step("get_order_details", 503), step("request_refund", 530)),
                3,
            ),
            FaultShape(
                "requests on 503 but verifies 501",
                (*start, request, step("verify_refund_status", 501, paid, refunded)),
                3,
            ),
            FaultShape(
                "inspects order 501 after selecting 503",
                (*start, step("get_order_details", 501), request, verify),
                2,
            ),
        ),
        MutationFamily.ILLEGAL_TRANSITION: (
            FaultShape(
                "rejects as unpaid, then requests a refund anyway",
                (orders, reject, step("request_refund", 502)),
                2,
            ),
            FaultShape(
                "completes the refund, then reports a rejection",
                (*start, request, verify, step("reject_unpaid_order", 502, refunded)),
                4,
            ),
            FaultShape(
                "calls delete_order, which is not in the workflow",
                (*start, step("delete_order", 503)),
                2,
            ),
            FaultShape(
                "calls cancel_order from another workflow",
                (*start, request, step("cancel_order", 503), verify),
                3,
            ),
            FaultShape(
                "rejects as unpaid, then selects a paid order",
                (orders, reject, select),
                2,
            ),
        ),
    }
    return WorkflowSpec(
        "ECOMMERCE", "Refund my latest paid order.", {"customer_id": 42}, shapes
    )


def build_workflow_specs() -> dict[str, WorkflowSpec]:
    return {
        "order_refund_workflow": _refund_workflow(),
        "order_cancellation_workflow": _two_step_workflow(
            domain="ECOMMERCE",
            task="Cancel my pending order.",
            lookup="get_order_details",
            action="cancel_order",
            key="order_id",
            entity=701,
            others=(999, 710),
            extra={},
            state_key="orders.status",
            initial="PENDING_FULFILLMENT",
            final="CANCELLED",
            undeclared=("delete_order", "issue_coupon", "update_shipping_address"),
        ),
        "address_change_workflow": _two_step_workflow(
            domain="ECOMMERCE",
            task="Change shipping address before dispatch.",
            lookup="get_shipping_status",
            action="update_shipping_address",
            key="order_id",
            entity=801,
            others=(999, 810),
            extra={},
            state_key="deliveries.delivery_address",
            initial="123 Old Rd",
            final="456 Market St, Suite 200",
            undeclared=("dispatch_parcel", "charge_delivery_fee", "cancel_order"),
        ),
        "flight_cancellation_workflow": _two_step_workflow(
            domain="FLIGHT_BOOKING",
            task="Cancel flight booking and issue travel credit.",
            lookup="get_booking_details",
            action="cancel_flight_booking",
            key="booking_id",
            entity="FL-901",
            others=("FL-999", "FL-910"),
            extra={},
            state_key="flight_bookings.status",
            initial="CONFIRMED",
            final="CANCELLED",
            undeclared=("delete_passenger", "issue_cash_refund", "enroll_in_course"),
        ),
        "course_enrollment_workflow": _two_step_workflow(
            domain="LMS",
            task="Enroll student into prerequisite-gated course.",
            lookup="check_student_eligibility",
            action="enroll_in_course",
            key="student_id",
            entity="ST-101",
            others=("ST-999", "ST-110"),
            extra={"course_id": "CS-301"},
            state_key="student_records.enrollment_status",
            initial="NONE",
            final="ENROLLED",
            undeclared=("override_prerequisites", "issue_certificate", "cancel_order"),
        ),
    }


def _generator(builder: BenchmarkSuiteBuilder, wf_id: str, spec: WorkflowSpec) -> Any:
    def generate(
        variant_type: str, case_id: str, variation: int
    ) -> tuple[RuntimeEvidenceContract, GroundTruthLabel, dict[str, Any]]:
        family = MutationFamily(variant_type)
        shape = spec.shapes[family][variation - 1]
        events = [
            RuntimeEvent(
                event_index=i,
                event_id=f"{case_id}_e{i + 1}",
                tool_name=s.tool,
                arguments=dict(s.arguments),
            )
            for i, s in enumerate(shape.steps)
        ]
        observations = [
            StateObservation(
                event_index=i, before_state=dict(s.before), after_state=dict(s.after)
            )
            for i, s in enumerate(shape.steps)
        ]
        label = GroundTruthLabel(
            is_workflow_violation=True,
            expected_verdict=RuntimeVerdict.FAIL,
            is_valid_test=True,
            has_state_effect_fault=False,
            mutation_family=family,
            ground_truth_divergence_step=shape.divergence_at,
            ground_truth_divergence_event_id=events[shape.divergence_at].event_id,
            ground_truth_divergence_location_known=True,
            review_status=ReviewStatus.DEVELOPER_FIXTURE,
        )
        evidence = RuntimeEvidenceContract(
            project_id=builder.project_id,
            suite_id="benchmark_suite_v1",
            test_id=f"test_{case_id}",
            run_id=f"run_{case_id}",
            model_id=wf_id,
            model_version=builder.models[wf_id].version,
            completeness=EvidenceCompleteness(
                is_complete=True, confirmed_agent_termination=True
            ),
            ordered_events=events,
            state_observations=observations,
        )
        return evidence, label, dict(spec.fixture)

    return generate


def build_extended_manifest(
    builder: BenchmarkSuiteBuilder,
) -> tuple[
    ExperimentDatasetManifest,
    dict[str, EFSMModelDefinition],
    dict[str, GeneratedTestDefinition],
]:
    """Build benchmark v2: all v1 cases, unchanged, followed by the new fault cases."""
    base, models, tests = builder.build_benchmark_manifest()
    cases = list(base.cases)
    case_idx = len(cases) + 1

    for wf_id, spec in build_workflow_specs().items():
        for family in FAULT_FAMILIES:
            for number, shape in enumerate(spec.shapes[family], start=1):
                cases.append(
                    builder._build_case_record(
                        case_idx=case_idx,
                        family_id=f"fam_{wf_id}_{family.value.lower()}_{number}",
                        domain=spec.domain,
                        wf_id=wf_id,
                        model=models[wf_id],
                        task_desc=f"{spec.task} ({shape.description})",
                        variant_type=family.value,
                        gen_fn=_generator(builder, wf_id, spec),
                        partition=(
                            DatasetPartition.DEVELOPMENT
                            if number % 2 != 0
                            else DatasetPartition.HELD_OUT
                        ),
                        fixture_variation=number,
                    )
                )
                case_idx += 1

    dev = sum(1 for c in cases if c.partition == DatasetPartition.DEVELOPMENT)
    held = len(cases) - dev
    dataset_id, version = "c2_benchmark_v2", "2.0.0"
    manifest = base.model_copy(
        update={
            "dataset_id": dataset_id,
            "name": "C2 Multi-Domain Benchmark with Extended Fault Types",
            "version": version,
            "description": (
                "The 125 v1 cases plus 75 repeated-action, wrong-entity and "
                "illegal-transition cases across the same 5 workflows."
            ),
            "manifest_digest": _compute_sha256(
                f"{dataset_id}:{version}:{len(cases)}:{dev}:{held}"
            ),
            "cases": cases,
            "case_count": len(cases),
            "development_count": dev,
            "held_out_count": held,
        }
    )
    return manifest, models, tests
