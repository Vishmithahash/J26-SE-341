"""Tests for benchmark v2: repeated-action, wrong-entity and illegal-transition faults."""

from collections import Counter

import pytest

from app.components.c2_state_aware_workflow.contracts.evaluation_result import (
    RuntimeVerdict,
)
from app.components.c2_state_aware_workflow.evaluator.engine import (
    ConformanceEvaluationEngine,
)
from app.components.c2_state_aware_workflow.experiments.benchmark import (
    BenchmarkSuiteBuilder,
)
from app.components.c2_state_aware_workflow.experiments.fault_suite import (
    FAULT_FAMILIES,
    build_extended_manifest,
)

MANIFEST, MODELS, TESTS = build_extended_manifest(BenchmarkSuiteBuilder())
NEW_CASES = MANIFEST.cases[125:]


def test_v1_cases_come_first_and_are_unchanged() -> None:
    v1, _, _ = BenchmarkSuiteBuilder().build_benchmark_manifest()

    def comparable(case):
        events = case.frozen_evidence.ordered_events
        observations = case.frozen_evidence.state_observations
        return (
            case.case_id,
            case.partition,
            case.ground_truth,
            [(e.tool_name, e.arguments) for e in events],
            [(o.before_state, o.after_state) for o in observations],
        )

    assert [comparable(c) for c in MANIFEST.cases[:125]] == [
        comparable(c) for c in v1.cases
    ]


def test_each_fault_type_has_five_cases_per_workflow() -> None:
    counts = Counter((c.model_id, c.ground_truth.mutation_family) for c in NEW_CASES)
    assert counts == {(m, f): 5 for m in MODELS for f in FAULT_FAMILIES}


def test_new_cases_are_distinct_traces() -> None:
    traces = {
        (
            c.model_id,
            str(
                [
                    (e.tool_name, e.arguments, o.before_state, o.after_state)
                    for e, o in zip(
                        c.frozen_evidence.ordered_events,
                        c.frozen_evidence.state_observations,
                        strict=True,
                    )
                ]
            ),
        )
        for c in NEW_CASES
    }
    assert len(traces) == len(NEW_CASES) == 75


@pytest.mark.parametrize(
    "case",
    NEW_CASES,
    ids=lambda c: c.parent_case_id.removeprefix("fam_"),
)
def test_fault_is_detected_at_the_right_step(case) -> None:
    result = ConformanceEvaluationEngine(max_configurations=500).evaluate(
        MODELS[case.model_id],
        TESTS[case.test_id],
        case.frozen_evidence,
        fixture_data=case.frozen_fixture,
    )

    assert result.verdict == RuntimeVerdict.FAIL, result.reasons
    assert result.first_divergence is not None
    assert (
        result.first_divergence.event_index
        == case.ground_truth.ground_truth_divergence_step
    )
