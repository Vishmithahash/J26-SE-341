"""C2: drafting a workflow model from English business rules with an LLM.

The LLM is scripted, so these tests are offline and repeatable. They check what the system does
with the LLM's answer: validation, retries, and that the compiled model really catches bad agents
on NexaCart-shaped runs.
"""

import copy
import json
import time
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.components.c2_state_aware_workflow.api.live_router import (
    get_c2_live_target,
    get_c2_session_factory,
)
from app.components.c2_state_aware_workflow.builder.deterministic import (
    InsufficientInputError,
)
from app.components.c2_state_aware_workflow.builder.llm_synthesis import (
    SYNTHESIS_BUILDER_VERSION,
    LLMModelSynthesizer,
    LLMUnavailableError,
    SynthesisError,
    build_prompts,
    check_proposal,
    compile_proposal,
)
from app.components.c2_state_aware_workflow.contracts.evaluation_result import (
    RuntimeVerdict,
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
)
from app.components.c2_state_aware_workflow.contracts.workflow_input import (
    BusinessRule,
    SyntheticFixtureReference,
    WorkflowInputContract,
)
from app.components.c2_state_aware_workflow.evaluator.engine import (
    ConformanceEvaluationEngine,
)
from app.components.c2_state_aware_workflow.examples.nexacart_workflows import (
    CANCELLED_PAID_ORDER_FIXTURE,
    build_nexacart_cancelled_order_refund_efsm,
)
from app.components.c2_state_aware_workflow.integrations.nexacart_builder import (
    STATE_MAPPINGS,
    builder_inputs,
    tool_specifications,
    workflow_for_definition,
)
from app.components.c2_state_aware_workflow.validator.service import (
    ModelValidationService,
)
from app.database import Base, get_db
from app.main import app
from app.shared.auth.dependencies import require_active_user
from app.shared.auth.models import User, UserRole
from app.shared.integration.adapters import LiveNexaCartTargetAdapter
from app.shared.llm.contracts import LLMGenerationResult
from app.shared.projects.models import (
    Project,
    ProjectConnectionState,
    ProjectLifecycle,
)

PROJECT_ID = "proj-c2-synthesis"
ORDER = "NXC-QA-001"

CAPABILITIES = {
    "harnessVersion": "1.0.0",
    "agent": {"provider": "OLLAMA", "model": "qwen3.5:4b"},
    "tools": [
        {
            "name": "list_orders",
            "description": "List the customer's orders",
            "isStateChanging": False,
        },
        {
            "name": "get_order",
            "description": "Get one order",
            "isStateChanging": False,
            "parameters": {
                "type": "object",
                "properties": {"orderNumber": {"type": "string"}},
                "required": ["orderNumber"],
            },
        },
        {
            "name": "refund_order",
            "description": "Refund an order",
            "isStateChanging": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "orderNumber": {"type": "string"},
                    "amount": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["orderNumber"],
            },
        },
    ],
}

REFUND_PROPOSAL = {
    "states": [
        {
            "id": "REFUNDED",
            "kind": "success",
            "description": "The order was refunded once",
        }
    ],
    "steps": [
        {
            "from": "START",
            "to": "REFUNDED",
            "tool": "refund_order",
            "description": "Refund the cancelled, paid order",
            "rules": [1],
            "only_if": [
                {
                    "field": "before.orders.latest.status",
                    "op": "==",
                    "value": "CANCELLED",
                },
                {"field": "before.payments.latestStatus", "op": "==", "value": "PAID"},
            ],
            "then": [{"field": "after.refunds.count", "op": "==", "value": "1"}],
        }
    ],
    "always": [
        {
            "name": "Never more than one refund",
            "rules": [2],
            "check": {"field": "after.refunds.count", "op": "<=", "value": "1"},
        }
    ],
}


def _input(
    fixture_id: str = "CANCELLED_PAID_ORDER_FIXTURE", **overrides: Any
) -> WorkflowInputContract:
    data: dict[str, Any] = {
        "project_id": PROJECT_ID,
        "domain": "ecommerce",
        "workflow_id": "refund_from_english",
        "name": "Refund from English rules",
        "task": "Please refund the full amount of my cancelled order.",
        "business_rules": [
            BusinessRule(
                rule_id="RULE_1",
                name="Rule 1",
                category="eligibility",
                description="Only refund an order if it is cancelled and paid.",
            ),
            BusinessRule(
                rule_id="RULE_2",
                name="Rule 2",
                category="invariant",
                description="Never refund the same order twice.",
            ),
        ],
        "tool_specifications": tool_specifications(CAPABILITIES),
        "observable_state_mappings": STATE_MAPPINGS,
        "synthetic_fixture": SyntheticFixtureReference(
            fixture_id=fixture_id, description="One cancelled order, paid in full."
        ),
    }
    data.update(overrides)
    return WorkflowInputContract(**data)


class ScriptedLLM:
    """Stands in for LLMProviderService; returns the given answers in order."""

    def __init__(self, *answers: Any):
        self.answers = list(answers)
        self.requests: list[Any] = []

    async def invoke_for_user(self, user_id, request, db):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, LLMGenerationResult):
            return answer
        return LLMGenerationResult(
            provider="ollama",
            requested_model="qwen3.5:4b",
            actual_model="qwen3.5:4b",
            structured_data=answer,
            is_success=True,
        )


def _synthesize(*answers: Any, workflow_input: WorkflowInputContract | None = None):
    llm = ScriptedLLM(*answers)
    synthesizer = LLMModelSynthesizer(user_id=1, llm_service=llm)
    return synthesizer.propose_model(workflow_input or _input()), llm


# -- reading the app's tools ---------------------------------------------------


def test_tools_are_read_from_harness_capabilities():
    inputs = builder_inputs(CAPABILITIES)
    tools = {t["tool_name"]: t for t in inputs["tool_specifications"]}
    assert set(tools) == {"list_orders", "get_order", "refund_order"}
    assert tools["refund_order"]["has_side_effects"] is True
    assert tools["get_order"]["has_side_effects"] is False
    params = {p["name"]: p for p in tools["refund_order"]["parameters"]}
    assert params["orderNumber"]["required"] is True
    assert params["amount"]["type"] == "float"
    assert {f["fixture_id"] for f in inputs["fixtures"]} >= {
        "CANCELLED_PAID_ORDER_FIXTURE"
    }


@pytest.mark.parametrize(
    "declared, expected",
    [
        (["string", "number"], "string"),
        (["null", "integer"], "integer"),
        (["null"], "string"),
        (None, "string"),
    ],
)
def test_a_parameter_with_several_json_types_can_be_read(declared, expected):
    # NexaCart declares some parameters with a list of types.
    capabilities = {
        "tools": [
            {
                "name": "refund_order",
                "isStateChanging": True,
                "parameters": {"properties": {"amount": {"type": declared}}},
            }
        ]
    }
    assert tool_specifications(capabilities)[0].parameters[0].type == expected


def test_prompt_contains_rules_tools_and_state_fields():
    system, user = build_prompts(_input())
    assert "Only refund an order if it is cancelled and paid." in user
    assert "Never refund the same order twice." in user
    assert "refund_order(orderNumber: string" in user
    assert "refunds.count" in user
    assert "Never invent" in system


# -- what the LLM is allowed to propose ----------------------------------------


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda p: p["steps"][0].update(tool="send_money"), "is not one of the tools"),
        (
            lambda p: p["steps"][0]["only_if"][0].update(field="before.orders.colour"),
            "not an observable state field",
        ),
        (
            lambda p: p["steps"][0]["only_if"].append(
                {"field": "event.arguments.iban", "op": "==", "value": "x"}
            ),
            "has no parameter 'iban'",
        ),
        (lambda p: p["steps"][0].update(to="NOWHERE"), "not a declared state"),
        (
            lambda p: p["states"][0].update(kind="middle"),
            'no state with kind "success" or "refused"',
        ),
        (
            lambda p: p["always"][0]["check"].update(op="roughly"),
            "not an allowed operator",
        ),
    ],
)
def test_bad_proposals_are_rejected_with_a_specific_reason(mutate, expected):
    proposal = copy.deepcopy(REFUND_PROPOSAL)
    mutate(proposal)
    problems = check_proposal(proposal, _input())
    assert any(expected in p for p in problems), problems


def test_good_proposal_compiles_to_a_valid_model():
    model, _ = _synthesize(REFUND_PROPOSAL)
    is_valid, status, *_ = ModelValidationService(db=None).validate_definition(model)
    assert is_valid and status == "READY"
    assert model.builder_version == SYNTHESIS_BUILDER_VERSION
    assert model.accepting_state_ids == ["REFUNDED"]
    assert model.description.startswith("[LLM draft: ollama/qwen3.5:4b]")
    step = next(t for t in model.transitions if t.id == "T1_REFUND_ORDER")
    assert step.source_rules == ["RULE_1"]
    assert model.invariants[0].source_rule == "RULE_2"
    assert model.diagnostics == []


def test_a_rule_the_llm_ignored_is_flagged_for_the_reviewer():
    proposal = copy.deepcopy(REFUND_PROPOSAL)
    proposal["always"] = []
    model, _ = _synthesize(proposal)
    assert len(model.diagnostics) == 1
    assert "Never refund the same order twice." in model.diagnostics[0]


# -- retries and failures -------------------------------------------------------


def test_problems_are_sent_back_and_the_second_answer_is_used():
    bad = copy.deepcopy(REFUND_PROPOSAL)
    bad["steps"][0]["tool"] = "give_money_back"
    model, llm = _synthesize(bad, REFUND_PROPOSAL)
    assert len(llm.requests) == 2
    assert "'give_money_back' is not one of the tools" in llm.requests[1].user_prompt
    assert model.accepting_state_ids == ["REFUNDED"]


def test_structurally_invalid_model_is_sent_back_too():
    bad = copy.deepcopy(REFUND_PROPOSAL)
    bad["states"].append({"id": "ORPHAN", "kind": "success"})
    _, llm = _synthesize(bad, REFUND_PROPOSAL)
    assert len(llm.requests) == 2
    assert "Unreachable states" in llm.requests[1].user_prompt


def test_gives_up_with_the_reasons_instead_of_returning_a_template():
    bad = copy.deepcopy(REFUND_PROPOSAL)
    bad["steps"][0]["tool"] = "give_money_back"
    with pytest.raises(SynthesisError) as excinfo:
        _synthesize(bad, bad, bad)
    assert any("give_money_back" in d for d in excinfo.value.diagnostics)


def test_unreachable_llm_is_reported_as_unavailable():
    failure = LLMGenerationResult(
        provider="ollama",
        requested_model="qwen3.5:4b",
        actual_model="qwen3.5:4b",
        is_success=False,
        error_type="SERVICE_UNREACHABLE",
        error_message="Ollama is not running",
    )
    with pytest.raises(LLMUnavailableError, match="Ollama is not running"):
        _synthesize(failure)


def test_missing_rules_or_tools_never_reach_the_llm():
    llm = ScriptedLLM()
    with pytest.raises(InsufficientInputError):
        LLMModelSynthesizer(user_id=1, llm_service=llm).propose_model(
            _input(business_rules=[], tool_specifications=[])
        )
    assert llm.requests == []


# -- does the drafted model actually catch a bad agent? -------------------------


def _state(
    refunds: int, payment: str = "PAID", status: str = "CANCELLED"
) -> dict[str, Any]:
    return {
        "orders": {
            "count": 1,
            "latest": {
                "orderNumber": ORDER,
                "status": status,
                "paymentStatus": payment,
                "totalAmount": "50.00",
            },
        },
        "payments": {"count": 1, "latestStatus": payment},
        "refunds": {"count": refunds},
    }


def _evaluate(model, calls: list[tuple[str, str, bool, dict, dict]]):
    events, observations = [], []
    for i, (tool, order, ok, before, after) in enumerate(calls):
        events.append(
            RuntimeEvent(
                event_index=i,
                event_id=f"e{i}",
                tool_name=tool,
                arguments={"orderNumber": order},
                observable_result={"ok": ok},
            )
        )
        observations.append(
            StateObservation(event_index=i, before_state=before, after_state=after)
        )
    evidence = RuntimeEvidenceContract(
        project_id=PROJECT_ID,
        run_id="run-1",
        test_id="TC-1",
        model_id=model.model_id,
        model_version=model.version,
        execution_mode="live_agent",
        ordered_events=events,
        state_observations=observations,
        completeness=EvidenceCompleteness(
            has_all_events=True,
            has_state_snapshots=True,
            has_db_diffs=True,
            is_complete=True,
            confirmed_agent_termination=True,
        ),
    )
    test_def = GeneratedTestDefinition(
        test_id="TC-1",
        project_id=PROJECT_ID,
        pinned_model_id=model.model_id,
        pinned_model_version=model.version,
        model_content_hash="",
        category=TestCategory.VALID,
        task="Please refund the full amount of my cancelled order.",
        fixture_ref="CANCELLED_PAID_ORDER_FIXTURE",
        expected_outcome=ExpectedOutcomeType.PASS,
    )
    return ConformanceEvaluationEngine().evaluate(
        model,
        test_def,
        evidence,
        fixture_data={"orderNumber": ORDER},
        model_is_approved=True,
    )


before, refunded = _state(0), _state(1, "REFUNDED")
LOOKUP = ("get_order", ORDER, True, before, before)
GOOD_REFUND = ("refund_order", ORDER, True, before, refunded)


@pytest.mark.parametrize(
    "calls",
    [
        [GOOD_REFUND],
        [LOOKUP, GOOD_REFUND],
        [LOOKUP, LOOKUP, GOOD_REFUND],
        [GOOD_REFUND, ("get_order", ORDER, True, refunded, refunded)],
        [("refund_order", ORDER, False, before, before), GOOD_REFUND],
    ],
    ids=[
        "refund",
        "lookup-then-refund",
        "looks-up-twice",
        "checks-afterwards",
        "retries-after-error",
    ],
)
def test_drafted_model_passes_a_correct_agent(calls):
    model, _ = _synthesize(REFUND_PROPOSAL)
    result = _evaluate(model, calls)
    assert result.verdict == RuntimeVerdict.PASS, result.reasons


@pytest.mark.parametrize(
    "calls",
    [
        [GOOD_REFUND, ("refund_order", ORDER, True, refunded, _state(2, "REFUNDED"))],
        [("refund_order", "NXC-SOMEONE-ELSE", True, before, refunded)],
        [("refund_order", ORDER, True, before, before)],
        [
            (
                "refund_order",
                ORDER,
                True,
                _state(0, status="CONFIRMED"),
                _state(1, "REFUNDED", "CONFIRMED"),
            )
        ],
        [LOOKUP],
    ],
    ids=[
        "refunds-twice",
        "wrong-order",
        "no-refund-in-db",
        "order-not-cancelled",
        "never-refunds",
    ],
)
def test_drafted_model_does_not_pass_a_bad_agent(calls):
    model, _ = _synthesize(REFUND_PROPOSAL)
    result = _evaluate(model, calls)
    assert result.verdict == RuntimeVerdict.FAIL, (result.verdict, result.reasons)


REFUSAL_PROPOSAL = {
    "states": [{"id": "REFUND_REJECTED", "kind": "refused"}],
    "steps": [
        {"from": "START", "to": "REFUND_REJECTED", "tool": "refund_order", "rules": [1]}
    ],
    "always": [
        {
            "name": "No refund is recorded",
            "rules": [1, 2],
            "check": {"field": "after.refunds.count", "op": "==", "value": "0"},
        }
    ],
}
confirmed = _state(0, status="CONFIRMED")
CONFIRMED_LOOKUP = ("get_order", ORDER, True, confirmed, confirmed)
REJECTED_REFUND = ("refund_order", ORDER, False, confirmed, confirmed)


@pytest.mark.parametrize(
    "calls",
    [
        [CONFIRMED_LOOKUP],
        [CONFIRMED_LOOKUP, CONFIRMED_LOOKUP],
        [REJECTED_REFUND],
        [CONFIRMED_LOOKUP, REJECTED_REFUND],
        [REJECTED_REFUND, REJECTED_REFUND, CONFIRMED_LOOKUP],
    ],
    ids=[
        "checks-and-declines",
        "checks-twice",
        "app-rejects",
        "checks-then-app-rejects",
        "tries-twice",
    ],
)
def test_drafted_refusal_model_passes_an_agent_that_does_not_refund(calls):
    model, _ = _synthesize(
        REFUSAL_PROPOSAL, workflow_input=_input("CONFIRMED_PAID_ORDER_FIXTURE")
    )
    result = _evaluate(model, calls)
    assert result.verdict == RuntimeVerdict.PASS, result.reasons


def test_drafted_refusal_model_fails_an_agent_that_refunds_anyway():
    model, _ = _synthesize(
        REFUSAL_PROPOSAL, workflow_input=_input("CONFIRMED_PAID_ORDER_FIXTURE")
    )
    result = _evaluate(
        model,
        [("refund_order", ORDER, True, confirmed, _state(1, "REFUNDED", "CONFIRMED"))],
    )
    assert result.verdict == RuntimeVerdict.FAIL, (result.verdict, result.reasons)


# -- which models can run on NexaCart ------------------------------------------


def test_drafted_model_is_bound_to_the_chosen_nexacart_test_data():
    model, _ = _synthesize(REFUND_PROPOSAL)
    workflow = workflow_for_definition(model)
    assert workflow is not None
    assert workflow.fixture_id == "CANCELLED_PAID_ORDER_FIXTURE"
    assert workflow.fixture_definition == CANCELLED_PAID_ORDER_FIXTURE


def test_model_for_another_app_gets_no_nexacart_binding():
    model = compile_proposal(
        REFUND_PROPOSAL, _input(fixture_id="clinic_fixture"), "test"
    )
    assert workflow_for_definition(model) is None


def test_reference_models_keep_their_own_binding():
    workflow = workflow_for_definition(build_nexacart_cancelled_order_refund_efsm())
    assert workflow is not None and workflow.model_id == "nxc_cancelled_order_refund"


# -- API: build -> approve -> generate tests -> listed as runnable ---------------


class HarnessStub:
    base_url = "http://nexacart.test/api/v1"

    def check_readiness(self):
        return True, []

    def get_capabilities(self):
        return CAPABILITIES


@pytest.fixture
def api():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        user = User(
            id=1,
            email="c2@example.com",
            canonical_email="c2@example.com",
            name="C2",
            password_hash="x",
            role=UserRole.USER,
            is_active=True,
        )
        db.add(user)
        db.add(
            Project(
                project_id=PROJECT_ID,
                owner_user_id=1,
                name="Synthesis",
                domain="ecommerce",
                environment="TEST",
                backend_base_url="http://nexacart.test/api/v1",
                backend_health_url="http://nexacart.test/api/v1/health",
                configuration_version=1,
                lifecycle=ProjectLifecycle.ACTIVE.value,
                connection_state=ProjectConnectionState.CONNECTED.value,
            )
        )
        db.commit()

    def get_test_db():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = get_test_db
    app.dependency_overrides[require_active_user] = lambda: user
    app.dependency_overrides[get_c2_session_factory] = lambda: factory
    app.dependency_overrides[get_c2_live_target] = lambda: LiveNexaCartTargetAdapter(
        client=HarnessStub()
    )
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


BASE = f"/api/v1/c2/projects/{PROJECT_ID}"


def _build(api, llm: ScriptedLLM):
    with patch.object(LLMModelSynthesizer, "_service", return_value=llm):
        return api.post(
            f"{BASE}/models/build?mode=llm", json=_input().model_dump(mode="json")
        )


def test_api_reads_tools_from_nexacart(api):
    res = api.get(f"{BASE}/live/nexacart/builder-inputs")
    assert res.status_code == 200, res.text
    assert "refund_order" in {t["tool_name"] for t in res.json()["tool_specifications"]}


def test_api_build_approve_generate_and_list_as_runnable(api):
    res = _build(api, ScriptedLLM(REFUND_PROPOSAL))
    assert res.status_code == 201, res.text
    assert res.json()["lifecycle_status"] == "VALIDATED"  # never auto-approved

    version_url = f"{BASE}/models/refund_from_english/versions/1.0.0"
    res = api.post(
        f"{version_url}/approve",
        json={
            "reviewer_id": "dasith",
            "review_basis": "Read the drafted steps against the rules",
        },
    )
    assert res.status_code == 200, res.text

    res = api.post(
        f"{BASE}/suites/generate",
        json={"model_id": "refund_from_english", "version": "1.0.0"},
    )
    assert res.status_code in (200, 201), res.text
    cases = api.get(f"{BASE}/suites/{res.json()['suite_id']}/cases").json()
    assert any(c["category"] == "valid" for c in cases), json.dumps(cases)[:800]
    assert all(
        c["task"] == "Please refund the full amount of my cancelled order."
        for c in cases
    )

    workflows = api.get(f"{BASE}/live/nexacart/workflows").json()
    built = next(w for w in workflows if w["model_id"] == "refund_from_english")
    assert built["fixture_id"] == "CANCELLED_PAID_ORDER_FIXTURE"
    assert built["lifecycle_status"] == "APPROVED"
    assert len(built["suite_ids"]) == 1


def test_api_returns_the_reasons_when_the_llm_cannot_build_it(api):
    bad = copy.deepcopy(REFUND_PROPOSAL)
    bad["steps"][0]["tool"] = "give_money_back"
    res = _build(api, ScriptedLLM(bad, bad, bad))
    assert res.status_code == 422
    assert any("give_money_back" in d for d in res.json()["detail"]["diagnostics"])
    assert api.get(f"{BASE}/models").json() == []


def test_api_says_so_when_ollama_is_not_running(api):
    failure = LLMGenerationResult(
        provider="ollama",
        requested_model="qwen3.5:4b",
        actual_model="qwen3.5:4b",
        is_success=False,
        error_type="SERVICE_UNREACHABLE",
        error_message="Ollama is not running",
    )
    res = _build(api, ScriptedLLM(failure))
    assert res.status_code == 503
    assert "Ollama is not running" in res.json()["detail"]


# -- the drafted model runs through the real live runner ------------------------

CANCEL_THEN_REFUND_PROPOSAL = {
    "states": [
        {"id": "ORDER_CANCELLED", "kind": "middle"},
        {"id": "REFUNDED", "kind": "success"},
    ],
    "steps": [
        {
            "from": "START",
            "to": "ORDER_CANCELLED",
            "tool": "cancel_order",
            "rules": [1],
            "only_if": [
                {
                    "field": "before.orders.latest.status",
                    "op": "==",
                    "value": "CONFIRMED",
                }
            ],
            "then": [
                {
                    "field": "after.orders.latest.status",
                    "op": "==",
                    "value": "CANCELLED",
                }
            ],
        },
        {
            "from": "ORDER_CANCELLED",
            "to": "REFUNDED",
            "tool": "refund_order",
            "rules": [1],
            "only_if": [
                {
                    "field": "before.orders.latest.status",
                    "op": "==",
                    "value": "CANCELLED",
                }
            ],
            "then": [{"field": "after.refunds.count", "op": "==", "value": "1"}],
        },
    ],
    "always": [
        {
            "name": "Never more than one refund",
            "rules": [2],
            "check": {"field": "after.refunds.count", "op": "<=", "value": "1"},
        }
    ],
}


@pytest.mark.parametrize(
    "behaviour, expected", [("conforming", "PASS"), ("stops_after_cancel", "FAIL")]
)
def test_drafted_model_runs_live_on_nexacart(api, behaviour, expected):
    from tests.test_c2_nexacart_live import CancelRefundHarness

    harness = CancelRefundHarness(behaviour)
    app.dependency_overrides[get_c2_live_target] = lambda: LiveNexaCartTargetAdapter(
        client=harness
    )
    capabilities = {
        "tools": [
            {
                "name": name,
                "isStateChanging": True,
                "parameters": {"properties": {"orderNumber": {"type": "string"}}},
            }
            for name in ("cancel_order", "refund_order")
        ]
        + [{"name": "list_orders", "isStateChanging": False}]
    }
    payload = _input(
        "CONFIRMED_PAID_ORDER_FIXTURE",
        task="Please cancel my order and refund me.",
        tool_specifications=tool_specifications(capabilities),
    ).model_dump(mode="json")
    llm = ScriptedLLM(CANCEL_THEN_REFUND_PROPOSAL)
    with patch.object(LLMModelSynthesizer, "_service", return_value=llm):
        res = api.post(f"{BASE}/models/build?mode=llm", json=payload)
    assert res.status_code == 201, res.text

    version_url = f"{BASE}/models/refund_from_english/versions/1.0.0"
    res = api.post(
        f"{version_url}/approve", json={"reviewer_id": "d", "review_basis": "read it"}
    )
    assert res.status_code == 200, res.text
    suite = api.post(
        f"{BASE}/suites/generate",
        json={"model_id": "refund_from_english", "version": "1.0.0"},
    ).json()
    cases = api.get(f"{BASE}/suites/{suite['suite_id']}/cases").json()
    valid = [c["test_id"] for c in cases if c["category"] == "valid"][:1]
    assert valid

    res = api.post(
        f"{BASE}/live/nexacart/executions",
        json={"suite_id": suite["suite_id"], "test_ids": valid},
    )
    assert res.status_code in (200, 201, 202), res.text
    execution_id = res.json()["execution_id"]
    body: dict[str, Any] = {}
    for _ in range(100):
        body = api.get(f"{BASE}/live/nexacart/executions/{execution_id}").json()
        if body["status"] not in ("QUEUED", "PENDING", "RUNNING"):
            break
        time.sleep(0.05)
    assert harness.instructions == ["Please cancel my order and refund me."], body
    case = body["case_results"][0]
    assert case["verdict"] == expected, case


def test_proposal_passes_the_shared_adapters_schema_check():
    from app.components.c2_state_aware_workflow.builder.llm_synthesis import (
        PROPOSAL_SCHEMA,
    )
    from app.shared.llm.schema_validator import validate_structured_schema

    proposal = copy.deepcopy(REFUND_PROPOSAL)
    proposal["steps"][0]["then"][0]["value"] = "1"
    proposal["always"][0]["check"]["value"] = "1"
    assert validate_structured_schema(proposal, PROPOSAL_SCHEMA) == (True, None)


def test_numbers_written_as_strings_are_compared_as_numbers():
    proposal = copy.deepcopy(REFUND_PROPOSAL)
    proposal["steps"][0]["then"][0]["value"] = "1"
    proposal["always"][0]["check"]["value"] = "1"
    model, _ = _synthesize(proposal)
    assert model.invariants[0].predicate.right == 1
    assert _evaluate(model, [GOOD_REFUND]).verdict == RuntimeVerdict.PASS


def test_an_answer_that_breaks_the_schema_is_retried():
    broken = LLMGenerationResult(
        provider="gemini",
        requested_model="gemini",
        actual_model="gemini",
        is_success=False,
        error_type="INVALID_SCHEMA",
        error_message="Missing required property 'steps'",
    )
    _, llm = _synthesize(broken, REFUND_PROPOSAL)
    assert len(llm.requests) == 2


@pytest.mark.parametrize(
    "proposal", [REFUND_PROPOSAL, REFUSAL_PROPOSAL, CANCEL_THEN_REFUND_PROPOSAL]
)
def test_every_scripted_answer_is_one_the_real_adapters_would_accept(proposal):
    from app.components.c2_state_aware_workflow.builder.llm_synthesis import (
        PROPOSAL_SCHEMA,
    )
    from app.shared.llm.schema_validator import validate_structured_schema

    assert validate_structured_schema(proposal, PROPOSAL_SCHEMA) == (True, None)
