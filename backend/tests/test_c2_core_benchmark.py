"""Tests for the 125-case core benchmark (v1.1): distinct traces and correct labels."""

import pytest

from app.components.c2_state_aware_workflow.contracts.experiment import (
    DatasetPartition,
)
from app.components.c2_state_aware_workflow.evaluator.engine import (
    ConformanceEvaluationEngine,
)
from app.components.c2_state_aware_workflow.experiments.benchmark import (
    BenchmarkSuiteBuilder,
)
from app.components.c2_state_aware_workflow.experiments.fault_suite import (
    build_extended_manifest,
)

MANIFEST, MODELS, TESTS = BenchmarkSuiteBuilder().build_benchmark_manifest()


def _trace_shape(case) -> tuple:
    """A case's calls and observed state, ignoring which entity IDs were used."""
    seen: dict[tuple[str, str], str] = {}

    def normalise(key: str, value) -> str:
        if key.endswith("_id"):
            return seen.setdefault((key, str(value)), f"{key}#{len(seen)}")
        return str(value)

    evidence = case.frozen_evidence
    return (
        case.model_id,
        tuple(
            (
                event.tool_name,
                tuple((k, normalise(k, v)) for k, v in sorted(event.arguments.items())),
                str(obs.before_state),
                str(obs.after_state),
            )
            for event, obs in zip(
                evidence.ordered_events, evidence.state_observations, strict=True
            )
        ),
    )


def _assert_no_copies(cases) -> None:
    shapes = [_trace_shape(c) for c in cases]
    assert len(set(shapes)) == len(cases)


def test_no_two_core_cases_are_the_same_trace() -> None:
    assert len(MANIFEST.cases) == 125
    _assert_no_copies(MANIFEST.cases)


def test_no_two_extended_cases_are_the_same_trace() -> None:
    extended, _, _ = build_extended_manifest(BenchmarkSuiteBuilder())
    assert len(extended.cases) == 200
    _assert_no_copies(extended.cases)


def test_no_held_out_trace_appears_in_development() -> None:
    def shapes(partition):
        return {_trace_shape(c) for c in MANIFEST.cases if c.partition == partition}

    assert shapes(DatasetPartition.HELD_OUT).isdisjoint(
        shapes(DatasetPartition.DEVELOPMENT)
    )


def test_legacy_dataset_can_still_be_rebuilt() -> None:
    legacy, _, _ = BenchmarkSuiteBuilder().build_benchmark_manifest(legacy=True)
    assert legacy.version == "1.0.0"
    assert len(legacy.cases) == 125
    assert len({_trace_shape(c) for c in legacy.cases}) == 25


@pytest.mark.parametrize(
    "case",
    MANIFEST.cases,
    ids=lambda c: f"{c.case_id}-{c.ground_truth.mutation_family.value}",
)
def test_case_matches_its_label(case) -> None:
    result = ConformanceEvaluationEngine(max_configurations=500).evaluate(
        MODELS[case.model_id],
        TESTS[case.test_id],
        case.frozen_evidence,
        fixture_data=case.frozen_fixture,
    )
    label = case.ground_truth

    assert result.verdict == label.expected_verdict, result.reasons
    if label.is_workflow_violation:
        assert result.first_divergence is not None
        assert result.first_divergence.event_index == label.ground_truth_divergence_step
