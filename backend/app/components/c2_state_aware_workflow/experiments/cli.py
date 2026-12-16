"""Offline reproducible CLI command for C2 baseline comparisons, overhead profiling, and research evaluation.

Runs the complete 125-case multi-domain benchmark without requiring external network or paid credentials.
Usage:
    python -m app.components.c2_state_aware_workflow.experiments.cli [--output-dir DIR]

Add --extended to run benchmark v2: the same 125 cases plus 75 cases for repeated-action,
wrong-entity and illegal-transition faults.
Add --legacy to reproduce the original v1.0 cases (five copies of each trace).
"""

import argparse
import json
import sys
from pathlib import Path

from app.components.c2_state_aware_workflow.baselines.contracts import BaselineType
from app.components.c2_state_aware_workflow.evaluator.fixtures import (
    ScriptedDemonstrationAgent,
)
from app.components.c2_state_aware_workflow.evaluator.observer import (
    IndependentStateObserver,
)
from app.components.c2_state_aware_workflow.evaluator.sut import SyntheticRefundSUT
from app.components.c2_state_aware_workflow.examples.refund_workflow import (
    build_synthetic_refund_efsm,
)
from app.components.c2_state_aware_workflow.experiments.benchmark import (
    BenchmarkSuiteBuilder,
)
from app.components.c2_state_aware_workflow.experiments.fault_suite import (
    build_extended_manifest,
)
from app.components.c2_state_aware_workflow.experiments.overhead import (
    OverheadProfiler,
)
from app.components.c2_state_aware_workflow.experiments.runner import (
    ExperimentRunner,
)


def run_benchmark_pipeline(
    output_dir: str | None = None, extended: bool = False, legacy: bool = False
) -> int:
    """Execute complete benchmark pipeline, baseline evaluation, overhead profiling, and report generation."""
    print("=" * 80)
    print(" C2: STATE-AWARE MULTI-STEP WORKFLOW TESTING — RESEARCH BENCHMARK PIPELINE")
    print("=" * 80)

    # 1. Build Multi-Domain Benchmark Suite (>=100 cases)
    print("\n[Step 1/4] Constructing versioned multi-domain benchmark suite...")
    builder = BenchmarkSuiteBuilder(project_id="c2_domain_portability_project")
    if extended:
        manifest, models, tests = build_extended_manifest(builder)
    else:
        manifest, models, tests = builder.build_benchmark_manifest(
            dataset_id="c2_benchmark_v1",
            name="C2 Multi-Domain Portability & Robustness Benchmark",
            legacy=legacy,
        )
    print(f"  ✓ Total distinct cases: {manifest.case_count}")
    print(f"  ✓ Development partition: {manifest.development_count} cases")
    print(f"  ✓ Held-out partition:    {manifest.held_out_count} cases")
    print(f"  ✓ Workflows evaluated:   {len(models)} ({', '.join(models.keys())})")
    print(f"  ✓ Manifest digest:       {manifest.manifest_digest[:16]}...")
    print(f"  ✓ Manifest frozen:       {manifest.is_frozen}")

    # 2. Run Baselines B1–B4 over Frozen Retained Evidence
    print("\n[Step 2/4] Executing comparative evaluation across B1, B2, B3, and B4...")
    runner = ExperimentRunner()
    report, case_results = runner.run_experiment(
        experiment_id="exp_c2_benchmark_2026",
        experiment_name="C2 Multi-Domain Comparative Benchmark",
        manifest=manifest,
        models_by_id=models,
        tests_by_id=tests,
        eval_methods=[
            BaselineType.B1_FINAL_STATE_ONLY,
            BaselineType.B2_TRACE_ONLY,
            BaselineType.B3_MILESTONE_BASED,
            BaselineType.B4_FULL_C2,
        ],
    )
    print(f"  ✓ Total evaluations completed: {len(case_results)}")
    print(
        f"  ✓ Generated test validity rate: {report.generated_test_validity_rate * 100:.1f}%"
    )

    # 3. Measure Execution and Evaluation Overhead
    print(
        "\n[Step 3/4] Profiling runtime overhead across runner, observation, and evaluator scopes..."
    )
    refund_model = build_synthetic_refund_efsm()
    sut = SyntheticRefundSUT()
    observer = IndependentStateObserver(sut)
    agent = ScriptedDemonstrationAgent(sut, observer)
    sample_evidence = manifest.cases[0].frozen_evidence

    def runner_only():
        sut.reset()
        sut.get_customer_orders(customer_id=42)
        sut.select_order(customer_id=42, order_id=503)
        ref = sut.request_refund(
            customer_id=42, order_id=503, reason="Latest order refund"
        )
        ref_id = ref.get("refund_id") if isinstance(ref, dict) else "ref_001"
        sut.verify_refund_status(refund_id=ref_id)

    def observed_runner():
        sut.reset()
        agent.run_happy_path(
            project_id="c2_domain_portability_project",
            test_id="test_perf",
            run_id="run_perf",
            model_id="order_refund_workflow",
            model_version="1.0.0",
        )

    def evaluator_only():
        runner.baseline_service.b4.engine.evaluate(
            model=refund_model,
            test_def=tests[next(iter(tests.keys()))],
            evidence=sample_evidence,
        )

    overhead_report = OverheadProfiler.compute_profile(
        runner_fn=runner_only,
        observed_runner_fn=observed_runner,
        evaluator_fn=evaluator_only,
        repetitions=25,
        warmup_iterations=3,
    )
    print(
        f"  ✓ Runner-only latency:        median={overhead_report.runner_only.median_ms}ms, p95={overhead_report.runner_only.p95_ms}ms"
    )
    print(
        f"  ✓ Runner+Observation latency: median={overhead_report.runner_with_observation.median_ms}ms, p95={overhead_report.runner_with_observation.p95_ms}ms"
    )
    print(
        f"  ✓ Evaluator-only latency:     median={overhead_report.evaluator_only.median_ms}ms, p95={overhead_report.evaluator_only.p95_ms}ms"
    )
    print(
        f"  ✓ Observation overhead delta: {overhead_report.observation_overhead_ms}ms ({overhead_report.observation_overhead_ratio * 100:.2f}%)"
    )

    # 4. Print Metrics Comparison Table across partitions
    print(
        "\n[Step 4/4] Research Metrics Comparison Table (Positive Class = Workflow Violations):"
    )
    for part_name, part_metrics in report.metrics_by_partition.items():
        sample_cnt = (
            next(iter(part_metrics.values())).sample_count if part_metrics else 0
        )
        print(f"\n--- PARTITION: {part_name} (n={sample_cnt}) ---")
        print("-" * 115)
        print(
            f"{'Method':<25} | {'TP':<4} | {'FP':<4} | {'TN':<4} | {'FN':<4} | {'Prec':<6} | {'Recall':<6} | {'F1':<6} | {'Loc Acc':<8} | {'Mutation':<8} | {'State Flts':<10} | {'Med (ms)':<8}"
        )
        print("-" * 115)
        for m_id, m_metrics in part_metrics.items():
            det = m_metrics.detection_metrics
            loc = m_metrics.localization_metrics
            p_str = f"{det.precision:.4f}" if det.precision is not None else "N/A"
            r_str = f"{det.recall:.4f}" if det.recall is not None else "N/A"
            f1_str = f"{det.f1_score:.4f}" if det.f1_score is not None else "N/A"
            loc_str = f"{loc.accuracy:.4f}" if loc.accuracy is not None else "N/A"
            mut_str = (
                f"{det.mutation_detection_score:.4f}"
                if det.mutation_detection_score is not None
                else "N/A"
            )
            eff_str = (
                f"{det.state_effect_fault_detection_score:.4f}"
                if det.state_effect_fault_detection_score is not None
                else "N/A"
            )
            med_str = f"{m_metrics.overhead_median_ms:.2f}"
            print(
                f"{m_id:<25} | {det.true_positives:<4} | {det.false_positives:<4} | {det.true_negatives:<4} | {det.false_negatives:<4} | {p_str:<6} | {r_str:<6} | {f1_str:<6} | {loc_str:<8} | {mut_str:<8} | {eff_str:<10} | {med_str:<8}"
            )
        print("-" * 115)

    print("\nFaults detected by fault type:")
    print(f"  {'Fault type':<30} {'B1':>7} {'B2':>7} {'B3':>7} {'B4':>7}")
    for family, by_method in report.metrics_by_mutation.items():
        if family == "NONE":
            continue
        cells = []
        for b_type in BaselineType:
            m = by_method[b_type.value]
            cells.append(f"{m.true_positives}/{m.total_evaluated}")
        print(f"  {family:<30} " + " ".join(f"{c:>7}" for c in cells))

    # Acceptance Targets Verification by Method
    print("\nAcceptance Targets Verification by Method (Proposal Thresholds):")
    for m_id, targets in report.acceptance_criteria_by_method.items():
        print(f"  Method: {m_id}")
        for target_key, passed in targets.items():
            if passed is True:
                mark = "✓ PASS"
            elif passed is False:
                mark = "✗ FAIL"
            else:
                mark = "- N/A (Unavailable)"
            print(f"    [{mark}] {target_key}")

    # Export Files
    suffix = "_v2" if extended else "_legacy" if legacy else ""
    default_dir = "backend_c2_benchmark_results" + suffix
    out_path = Path(output_dir or default_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    manifest_file = out_path / "c2_benchmark_manifest.json"
    report_file = out_path / "c2_benchmark_report.json"
    csv_file = out_path / "c2_benchmark_metrics.csv"
    case_predictions_file = out_path / "c2_benchmark_case_predictions.csv"
    coverage_targets_file = out_path / "c2_benchmark_coverage_targets.json"

    manifest_file.write_text(json.dumps(manifest.model_dump(mode="json"), indent=2))
    report_file.write_text(json.dumps(report.model_dump(mode="json"), indent=2))

    # CSV metrics summary partitioned by partition and method
    lines = [
        "partition,method_id,sample_count,tp,fp,tn,fn,precision,recall,f1_score,localization_accuracy,mutation_detection,state_fault_detection,overhead_median_ms,overhead_p95_ms"
    ]
    for part_name, part_metrics in report.metrics_by_partition.items():
        for m_id, m_metrics in part_metrics.items():
            det = m_metrics.detection_metrics
            loc = m_metrics.localization_metrics
            lines.append(
                f"{part_name},{m_id},{m_metrics.sample_count},{det.true_positives},{det.false_positives},"
                f"{det.true_negatives},{det.false_negatives},{det.precision},{det.recall},{det.f1_score},"
                f"{loc.accuracy},{det.mutation_detection_score},{det.state_effect_fault_detection_score},"
                f"{m_metrics.overhead_median_ms},{m_metrics.overhead_p95_ms}"
            )
    csv_file.write_text("\n".join(lines))

    # Per-case predictions export
    case_lines = [
        "case_id,domain,workflow,partition,mutation_family,has_state_effect_fault,ground_truth_violation,expected_verdict,method_id,predicted_verdict,predicted_violation,can_localize,predicted_step,source_evidence_digest,evidence_digest_consumed"
    ]
    cases_by_id = {c.case_id: c for c in manifest.cases}
    for res in case_results:
        c_record = cases_by_id.get(res.case_id)
        if not c_record:
            continue
        gt = c_record.ground_truth
        case_lines.append(
            f"{res.case_id},{c_record.domain},{c_record.workflow_name},{res.partition},"
            f"{gt.mutation_family.value},{gt.has_state_effect_fault},{gt.is_workflow_violation},"
            f"{gt.expected_verdict.value},{res.method_id},{res.verdict},{res.is_violation},"
            f"{res.can_localize},{res.first_divergence_predicted_step},"
            f"{res.source_evidence_digest or ''},{res.evidence_digest_consumed}"
        )
    case_predictions_file.write_text("\n".join(case_lines))

    # Coverage targets export (B4)
    b4_metrics = report.metrics_by_method.get(BaselineType.B4_FULL_C2.value)
    coverage_export = {}
    if b4_metrics and b4_metrics.detailed_coverage_by_model:
        for mid, det_cov in b4_metrics.detailed_coverage_by_model.items():
            coverage_export[mid] = (
                det_cov.model_dump(mode="json")
                if hasattr(det_cov, "model_dump")
                else det_cov
            )
    elif b4_metrics and b4_metrics.detailed_coverage:
        coverage_export["primary"] = (
            b4_metrics.detailed_coverage.model_dump(mode="json")
            if hasattr(b4_metrics.detailed_coverage, "model_dump")
            else b4_metrics.detailed_coverage
        )
    coverage_targets_file.write_text(json.dumps(coverage_export, indent=2))

    print("\nSaved benchmark artifacts:")
    print(f"  - Manifest:         {manifest_file.resolve()}")
    print(f"  - Report:           {report_file.resolve()}")
    print(f"  - Metrics CSV:      {csv_file.resolve()}")
    print(f"  - Predictions CSV:  {case_predictions_file.resolve()}")
    print(f"  - Coverage Targets: {coverage_targets_file.resolve()}")
    print("\nPipeline execution completed successfully.")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Run C2 comparative research benchmark pipeline offline."
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Directory to save reviewable JSON and CSV artifacts",
    )
    dataset = parser.add_mutually_exclusive_group()
    dataset.add_argument(
        "--legacy",
        action="store_true",
        help="Run the original v1.0 cases, in which each trace is copied five times",
    )
    dataset.add_argument(
        "--extended",
        action="store_true",
        help="Also run the repeated-action, wrong-entity and illegal-transition cases",
    )
    args = parser.parse_args()
    sys.exit(
        run_benchmark_pipeline(
            args.output_dir, extended=args.extended, legacy=args.legacy
        )
    )


if __name__ == "__main__":
    main()
