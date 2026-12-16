"""Tests that every guard outcome in the benchmark workflows is exercised and detected."""

import pytest

from app.components.c2_state_aware_workflow.experiments.benchmark import (
    BenchmarkSuiteBuilder,
)
from app.components.c2_state_aware_workflow.experiments.guard_coverage import (
    build_guard_coverage_cases,
    evaluate_case,
    measure,
)

CASES = build_guard_coverage_cases()


@pytest.fixture(scope="module")
def models():
    _, models, _ = BenchmarkSuiteBuilder().build_benchmark_manifest()
    return models


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.case_id)
def test_case_gets_the_right_verdict_and_exercises_its_guard(case, models) -> None:
    result = evaluate_case(case, models[case.model_id])

    assert result.verdict == case.expected_verdict, result.reasons
    if case.divergence_at is not None:
        assert result.first_divergence is not None
        assert result.first_divergence.event_index == case.divergence_at
        assert result.first_divergence.violation_type == case.violation

    assert result.detailed_coverage is not None
    covered = set(result.detailed_coverage.guard_outcome_coverage.covered_targets)
    assert set(case.targets) <= covered


def test_suite_lifts_guard_outcome_coverage_above_the_proposal_target() -> None:
    benchmark, combined = measure()

    def ratio(by_model):
        guards = [c.guard_outcome_coverage for c in by_model.values()]
        return sum(g.numerator for g in guards) / sum(g.denominator for g in guards)

    assert ratio(benchmark) < 0.75
    assert ratio(combined) >= 0.75
