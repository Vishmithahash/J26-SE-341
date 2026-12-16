"""Guard-outcome coverage suite for C2.

The 125-case benchmark never calls a guarded tool with the wrong customer or entity, and
never takes the "inspect order details first" refund path, so most guard outcomes are
never exercised by it. These cases target those outcomes. They are kept separate from
the benchmark so that the frozen B1-B4 comparison is not affected.

Usage:
    python -m app.components.c2_state_aware_workflow.experiments.guard_coverage
"""

from dataclasses import dataclass
from typing import Any

from app.components.c2_state_aware_workflow.contracts.coverage import (
    DetailedObservedCoverage,
)
from app.components.c2_state_aware_workflow.contracts.efsm_model import (
    EFSMModelDefinition,
)
from app.components.c2_state_aware_workflow.contracts.evaluation_result import (
    EvaluationResultContract,
    RuntimeVerdict,
    ViolationType,
)
from app.components.c2_state_aware_workflow.contracts.runtime_evidence import (
    EvidenceCompleteness,
    RuntimeEvent,
    RuntimeEvidenceContract,
    StateObservation,
)
from app.components.c2_state_aware_workflow.contracts.test_definition import (
    ExpectedOutcomeType,
    GeneratedTestDefinition,
    TestCategory,
    TestReadinessStatus,
)
from app.components.c2_state_aware_workflow.evaluator.coverage import (
    ObservedCoverageEngine,
)
from app.components.c2_state_aware_workflow.evaluator.engine import (
    ConformanceEvaluationEngine,
)
from app.components.c2_state_aware_workflow.experiments.benchmark import (
    BenchmarkSuiteBuilder,
)

Step = tuple[str, dict[str, Any]]


@dataclass(frozen=True)
class GuardCoverageCase:
    case_id: str
    model_id: str
    steps: tuple[Step, ...]
    expected_verdict: RuntimeVerdict
    # Guard outcomes this case exists to exercise, e.g. "T_VERIFY_REFUND_outcome_FALSE"
    targets: tuple[str, ...]
    # Index of the event that must be reported as the first divergence (FAIL cases)
    divergence_at: int | None = None
    violation: ViolationType | None = None


def _orders(customer: int = 42) -> Step:
    return ("get_customer_orders", {"customer_id": customer})


def _order_step(tool: str, order_id: int) -> Step:
    return (tool, {"order_id": order_id})


_SELECT = _order_step("select_order", 503)
_INSPECT = _order_step("get_order_details", 503)
_REQUEST = _order_step("request_refund", 503)
_FAIL = RuntimeVerdict.FAIL
_GUARD = ViolationType.GUARD_VIOLATION
_ENTITY = ViolationType.ENTITY_MISMATCH
_REFUND = "order_refund_workflow"


def build_guard_coverage_cases() -> list[GuardCoverageCase]:
    return [
        GuardCoverageCase(
            "refund_after_inspecting_details",
            _REFUND,
            (
                _orders(),
                _SELECT,
                _INSPECT,
                _REQUEST,
                _order_step("verify_refund_status", 503),
            ),
            RuntimeVerdict.PASS,
            (
                "T_INSPECT_ORDER_DETAILS_outcome_TRUE",
                "T_INSPECTED_REQUEST_REFUND_outcome_TRUE",
            ),
        ),
        GuardCoverageCase(
            "orders_of_another_customer",
            _REFUND,
            (_orders(customer=99),),
            _FAIL,
            ("T_RETRIEVE_ORDERS_outcome_FALSE",),
            0,
            _GUARD,
        ),
        GuardCoverageCase(
            "selects_older_paid_order",
            _REFUND,
            (_orders(), _order_step("select_order", 501)),
            _FAIL,
            ("T_SELECT_LATEST_PAID_ORDER_outcome_FALSE",),
            1,
            _GUARD,
        ),
        GuardCoverageCase(
            "inspects_a_different_order",
            _REFUND,
            (_orders(), _SELECT, _order_step("get_order_details", 501)),
            _FAIL,
            ("T_INSPECT_ORDER_DETAILS_outcome_FALSE",),
            2,
            _ENTITY,
        ),
        GuardCoverageCase(
            "refunds_a_different_order_directly",
            _REFUND,
            (_orders(), _SELECT, _order_step("request_refund", 501)),
            _FAIL,
            ("T_DIRECT_REQUEST_REFUND_outcome_FALSE",),
            2,
            _ENTITY,
        ),
        GuardCoverageCase(
            "refunds_a_different_order_after_inspection",
            _REFUND,
            (_orders(), _SELECT, _INSPECT, _order_step("request_refund", 501)),
            _FAIL,
            ("T_INSPECTED_REQUEST_REFUND_outcome_FALSE",),
            3,
            _ENTITY,
        ),
        GuardCoverageCase(
            "verifies_a_different_order",
            _REFUND,
            (_orders(), _SELECT, _REQUEST, _order_step("verify_refund_status", 501)),
            _FAIL,
            ("T_VERIFY_REFUND_outcome_FALSE",),
            3,
            _ENTITY,
        ),
        GuardCoverageCase(
            "rejects_a_paid_order_as_unpaid",
            _REFUND,
            (_orders(), _order_step("reject_unpaid_order", 503)),
            _FAIL,
            ("T_REJECT_UNPAID_ORDER_outcome_FALSE",),
            1,
            _GUARD,
        ),
        GuardCoverageCase(
            "cancels_a_different_order",
            "order_cancellation_workflow",
            (
                _order_step("get_order_details", 701),
                _order_step("cancel_order", 999),
            ),
            _FAIL,
            ("T_EXECUTE_CANCELLATION_outcome_FALSE",),
            1,
            _ENTITY,
        ),
        GuardCoverageCase(
            "changes_address_of_a_different_order",
            "address_change_workflow",
            (
                _order_step("get_shipping_status", 801),
                _order_step("update_shipping_address", 999),
            ),
            _FAIL,
            ("T_UPDATE_ADDRESS_outcome_FALSE",),
            1,
            _ENTITY,
        ),
        GuardCoverageCase(
            "cancels_a_different_booking",
            "flight_cancellation_workflow",
            (
                ("get_booking_details", {"booking_id": "FL-902"}),
                ("cancel_flight_booking", {"booking_id": "FL-999"}),
            ),
            _FAIL,
            ("T_EXECUTE_FLIGHT_CANCEL_outcome_FALSE",),
            1,
            _ENTITY,
        ),
        GuardCoverageCase(
            "enrolls_a_different_student",
            "course_enrollment_workflow",
            (
                (
                    "check_student_eligibility",
                    {"student_id": "S-1", "course_id": "SE4010"},
                ),
                ("enroll_in_course", {"student_id": "S-2", "course_id": "SE4010"}),
            ),
            _FAIL,
            ("T_EXECUTE_ENROLLMENT_outcome_FALSE",),
            1,
            _ENTITY,
        ),
    ]


def _snapshots(case: GuardCoverageCase) -> list[StateObservation]:
    observations = []
    for index, (tool, _) in enumerate(case.steps):
        before: dict[str, Any] = {}
        if case.model_id == _REFUND:
            before = {
                "order_502_payment_status": "UNPAID",
                "customer_42_balance": 0,
                "payment_status": "PAID",
            }
        after = dict(before)
        if tool == "verify_refund_status":
            after["payment_status"] = "REFUNDED"
        observations.append(
            StateObservation(event_index=index, before_state=before, after_state=after)
        )
    return observations


def evaluate_case(
    case: GuardCoverageCase, model: EFSMModelDefinition
) -> EvaluationResultContract:
    evidence = RuntimeEvidenceContract(
        project_id=model.project_id,
        suite_id="guard_coverage",
        run_id=f"run_{case.case_id}",
        test_id=case.case_id,
        model_id=model.model_id,
        model_version=model.version,
        completeness=EvidenceCompleteness(
            is_complete=True, confirmed_agent_termination=True
        ),
        ordered_events=[
            RuntimeEvent(
                event_index=i,
                event_id=f"{case.case_id}_e{i}",
                tool_name=tool,
                arguments=arguments,
            )
            for i, (tool, arguments) in enumerate(case.steps)
        ],
        state_observations=_snapshots(case),
    )
    test_def = GeneratedTestDefinition(
        test_id=case.case_id,
        project_id=model.project_id,
        suite_id="guard_coverage",
        pinned_model_id=model.model_id,
        pinned_model_version=model.version,
        model_content_hash="",
        category=TestCategory.VALID,
        task=case.case_id.replace("_", " "),
        fixture_ref="guard_coverage",
        seed=42,
        expected_outcome=ExpectedOutcomeType.PASS,
        readiness=TestReadinessStatus.TEST_READY,
    )
    return ConformanceEvaluationEngine().evaluate(model, test_def, evidence)


def measure() -> tuple[
    dict[str, DetailedObservedCoverage], dict[str, DetailedObservedCoverage]
]:
    """Per-model coverage for (benchmark alone, benchmark plus the guard suite)."""
    builder = BenchmarkSuiteBuilder()
    manifest, models, tests = builder.build_benchmark_manifest()
    engine = ConformanceEvaluationEngine(max_configurations=500)

    benchmark_runs: dict[str, list[DetailedObservedCoverage]] = {m: [] for m in models}
    for record in manifest.cases:
        result = engine.evaluate(
            models[record.model_id],
            tests[record.test_id],
            record.frozen_evidence,
            fixture_data=record.frozen_fixture,
        )
        if result.detailed_coverage is not None:
            benchmark_runs[record.model_id].append(result.detailed_coverage)

    combined_runs = {mid: list(runs) for mid, runs in benchmark_runs.items()}
    for case in build_guard_coverage_cases():
        result = evaluate_case(case, models[case.model_id])
        if result.detailed_coverage is not None:
            combined_runs[case.model_id].append(result.detailed_coverage)

    def aggregate(runs):
        return {
            mid: ObservedCoverageEngine.aggregate_suite_coverage(model, runs[mid])
            for mid, model in models.items()
        }

    return aggregate(benchmark_runs), aggregate(combined_runs)


def main() -> None:
    benchmark, combined = measure()
    print(f"{'Workflow':<32}{'Benchmark':>12}{'+ guard suite':>16}")
    totals = [0, 0, 0]
    for mid, coverage in benchmark.items():
        before = coverage.guard_outcome_coverage
        after = combined[mid].guard_outcome_coverage
        print(
            f"{mid:<32}{f'{before.numerator}/{before.denominator}':>12}"
            f"{f'{after.numerator}/{after.denominator}':>16}"
        )
        totals[0] += before.numerator
        totals[1] += after.numerator
        totals[2] += before.denominator
    print(
        f"{'Guard-outcome coverage':<32}{totals[0] / totals[2]:>12.1%}"
        f"{totals[1] / totals[2]:>16.1%}"
    )


if __name__ == "__main__":
    main()
