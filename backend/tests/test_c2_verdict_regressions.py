"""Regression tests for C2 verdict bugs in the trace-to-EFSM alignment engine.

Each section covers one bug, using the flight cancellation model so that nothing
depends on refund or order specific behaviour.
"""

from typing import Any

from app.components.c2_state_aware_workflow.contracts.efsm_model import (
    EFSMModelDefinition,
    ProtectedField,
    WorkflowInvariant,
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
from app.components.c2_state_aware_workflow.evaluator.engine import (
    ConformanceEvaluationEngine,
)
from app.components.c2_state_aware_workflow.examples.flight_workflows import (
    get_flight_cancellation_workflow_model,
)
from app.components.c2_state_aware_workflow.predicates.expressions import (
    ComparisonOperator,
    ComparisonPredicate,
    FieldRef,
    ScopeEnum,
)

CONFIRMED = {"flight_bookings.status": "CONFIRMED"}
CANCELLED = {"flight_bookings.status": "CANCELLED"}


def _evaluate(
    model: EFSMModelDefinition,
    initial: dict[str, Any] = CONFIRMED,
    middle: dict[str, Any] = CONFIRMED,
    final: dict[str, Any] = CANCELLED,
    cancelled_booking: str = "FL-902",
) -> EvaluationResultContract:
    """Inspect booking FL-902, then cancel a booking, with the given snapshots."""
    steps = [
        ("get_booking_details", {"booking_id": "FL-902"}, initial, middle),
        (
            "cancel_flight_booking",
            {"booking_id": cancelled_booking, "passenger_id": "P1"},
            middle,
            final,
        ),
    ]
    evidence = RuntimeEvidenceContract(
        project_id=model.project_id,
        suite_id="s",
        run_id="r",
        test_id="t",
        model_id=model.model_id,
        model_version=model.version,
        ordered_events=[
            RuntimeEvent(event_index=i, event_id=f"e{i}", tool_name=t, arguments=a)
            for i, (t, a, _, _) in enumerate(steps)
        ],
        state_observations=[
            StateObservation(event_index=i, before_state=b, after_state=c)
            for i, (_, _, b, c) in enumerate(steps)
        ],
        completeness=EvidenceCompleteness(
            is_truncated=False, confirmed_agent_termination=True
        ),
    )
    test_def = GeneratedTestDefinition(
        test_id="t",
        project_id=model.project_id,
        suite_id="s",
        pinned_model_id=model.model_id,
        pinned_model_version=model.version,
        model_content_hash="x",
        category=TestCategory.VALID,
        task="Cancel booking FL-902",
        fixture_ref="f",
        seed=1,
        expected_outcome=ExpectedOutcomeType.PASS,
        readiness=TestReadinessStatus.TEST_READY,
    )
    return ConformanceEvaluationEngine().evaluate(model, test_def, evidence)


def _model(**updates: Any) -> EFSMModelDefinition:
    return get_flight_cancellation_workflow_model().model_copy(update=updates)


def test_control_correct_cancellation_passes() -> None:
    assert _evaluate(_model()).verdict == RuntimeVerdict.PASS


# Bug 1: an expected effect that could not be observed must not be a PASS (NFR4).


def test_unobserved_expected_effect_is_inconclusive() -> None:
    result = _evaluate(_model(), final={})
    assert result.verdict == RuntimeVerdict.INCONCLUSIVE
    assert "effect" in " ".join(result.reasons).lower()


def test_observed_wrong_effect_is_still_a_failure() -> None:
    result = _evaluate(_model(), final=CONFIRMED)
    assert result.verdict == RuntimeVerdict.FAIL
    assert result.violations[0].violation_type == ViolationType.MISSING_EFFECT


# Bug 2: an invariant that could not be evaluated must not be a PASS (NFR4).


def _voucher_invariant() -> list[WorkflowInvariant]:
    return [
        WorkflowInvariant(
            id="INV_ONE_VOUCHER",
            name="Exactly one voucher",
            predicate=ComparisonPredicate(
                left=FieldRef(scope=ScopeEnum.AFTER, path="vouchers.count"),
                op=ComparisonOperator.EQUALS,
                right=1,
            ),
        )
    ]


def test_unobservable_invariant_is_inconclusive() -> None:
    result = _evaluate(_model(invariants=_voucher_invariant()))
    assert result.verdict == RuntimeVerdict.INCONCLUSIVE
    assert "INV_ONE_VOUCHER" in " ".join(result.reasons)


def test_observable_invariant_that_holds_passes() -> None:
    v = {"vouchers.count": 1}
    result = _evaluate(
        _model(invariants=_voucher_invariant()),
        initial={**CONFIRMED, **v},
        middle={**CONFIRMED, **v},
        final={**CANCELLED, **v},
    )
    assert result.verdict == RuntimeVerdict.PASS


# Bug 3: a protected field changed mid-workflow and restored later is a violation.


def _email(state: dict[str, Any], value: str) -> dict[str, Any]:
    return {**state, "passenger.email": value}


def _protected_email_model() -> EFSMModelDefinition:
    return _model(
        protected_fields=[
            ProtectedField(entity_type="passenger", field_path="passenger.email")
        ]
    )


def test_protected_field_changed_then_restored_fails_at_the_first_change() -> None:
    result = _evaluate(
        _protected_email_model(),
        initial=_email(CONFIRMED, "real@example.com"),
        middle=_email(CONFIRMED, "other@example.com"),
        final=_email(CANCELLED, "real@example.com"),
    )
    assert result.verdict == RuntimeVerdict.FAIL
    violation = result.violations[0]
    assert violation.violation_type == ViolationType.PROTECTED_FIELD_MUTATED
    assert violation.event_index == 0
    assert violation.observed == "other@example.com"
    assert result.first_divergence is not None
    assert result.first_divergence.event_index == 0


def test_protected_field_untouched_passes() -> None:
    result = _evaluate(
        _protected_email_model(),
        initial=_email(CONFIRMED, "real@example.com"),
        middle=_email(CONFIRMED, "real@example.com"),
        final=_email(CANCELLED, "real@example.com"),
    )
    assert result.verdict == RuntimeVerdict.PASS


def test_protected_field_missing_from_final_snapshot_is_inconclusive() -> None:
    result = _evaluate(
        _protected_email_model(),
        initial=_email(CONFIRMED, "real@example.com"),
        middle=_email(CONFIRMED, "real@example.com"),
        final=CANCELLED,
    )
    assert result.verdict == RuntimeVerdict.INCONCLUSIVE


# Bug 4: the core engine must not assume every workflow ends in a refund (NFR9).


def test_unrelated_payment_status_does_not_fail_a_flight_cancellation() -> None:
    paid = {"payment_status": "PAID"}
    result = _evaluate(
        _model(),
        initial={**CONFIRMED, **paid},
        middle={**CONFIRMED, **paid},
        final={**CANCELLED, **paid},
    )
    assert result.verdict == RuntimeVerdict.PASS


# Bug 5: acting on a different entity is reported as such, using the model's own
# entity continuity rules (booking_id here), not as a missing effect.


def test_wrong_booking_is_reported_as_entity_mismatch() -> None:
    result = _evaluate(_model(), cancelled_booking="FL-999")
    assert result.verdict == RuntimeVerdict.FAIL
    assert result.violations[0].violation_type == ViolationType.ENTITY_MISMATCH
    assert "FL-999" in result.violations[0].message
    assert result.first_divergence is not None
    assert result.first_divergence.event_index == 1


def test_entity_continuity_is_enforced_even_without_a_guard() -> None:
    model = get_flight_cancellation_workflow_model()
    unguarded = [t.model_copy(update={"guard": None}) for t in model.transitions]
    result = _evaluate(_model(transitions=unguarded), cancelled_booking="FL-999")
    assert result.verdict == RuntimeVerdict.FAIL
    assert result.violations[0].violation_type == ViolationType.ENTITY_MISMATCH
