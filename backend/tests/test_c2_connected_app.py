"""Live workflow testing of an application that is not NexaCart.

A small clinic appointment app serves the testing API over real HTTP on localhost. It has no
orders, payments or refunds, so these tests fail if anything on the path still assumes NexaCart:
saving the connection, reading tools and test data, building a model from English rules,
approval, suite generation, the live run, the verdict and the live-trace mutants.
"""

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.components.c2_state_aware_workflow.api.live_router import get_c2_session_factory
from app.components.c2_state_aware_workflow.builder.llm_synthesis import LLMModelSynthesizer
from app.components.c2_state_aware_workflow.contracts.app_binding import (
    AppTestDataBinding,
    binding_from_assumptions,
    record_keys_for,
)
from app.database import Base, get_db
from app.main import app
from app.shared.auth.dependencies import require_active_user
from app.shared.auth.models import User, UserRole
from app.shared.aut import connected_apps
from app.shared.integration.adapters import LiveNexaCartTargetAdapter
from app.shared.llm.contracts import LLMGenerationResult
from app.shared.projects.models import Project, ProjectConnectionState, ProjectLifecycle

PROJECT_ID = "proj-clinic"
OTHER_PROJECT_ID = "proj-someone-else"
PASSWORD = "clinic-qa-password"
EMAIL = "qa@clinic.test"
BASE = f"/api/v1/c2/projects/{PROJECT_ID}"
LIVE = f"{BASE}/live/nexacart"
CONNECT = f"/api/v1/projects/{PROJECT_ID}/testing-api"


def _ref(name: str, description: str) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "isStateChanging": True,
        "parameters": {
            "type": "object",
            "properties": {"bookingRef": {"type": "string"}},
            "required": ["bookingRef"],
        },
    }


CAPABILITIES = {
    "harnessVersion": "1.0.0",
    "agent": {"provider": "SCRIPTED", "model": "clinic-test-agent"},
    "tools": [
        {"name": "list_appointments", "description": "List appointments", "isStateChanging": False},
        _ref("cancel_appointment", "Cancel an appointment"),
        _ref("check_in_patient", "Mark the patient as arrived"),
    ],
    "workflowTesting": {
        "applicationName": "ClinicDesk",
        "domain": "healthcare_booking",
        "recordKeys": ["bookingRef"],
        "stateFields": [
            {
                "entity": "appointment",
                "fields": ["status"],
                "description": "status is BOOKED, CANCELLED or ARRIVED",
            },
            {"entity": "slots", "fields": ["free"], "description": "free is the number of open slots"},
        ],
        "testData": [
            {
                "id": "BOOKED_APPOINTMENT",
                "description": "One booked appointment for tomorrow.",
                "fixture": {"status": "BOOKED"},
            },
            {
                "id": "ARRIVED_APPOINTMENT",
                "description": "One appointment whose patient has already arrived.",
                "fixture": {"status": "ARRIVED"},
            },
        ],
    },
}


class ClinicApp:
    """State and scripted agent of the clinic app. ``behaviour`` picks what the agent does."""

    def __init__(self):
        self.capabilities = copy.deepcopy(CAPABILITIES)
        self.behaviour = "correct"
        self.fixtures: dict[str, dict[str, Any]] = {}
        self.fixture_definitions: list[dict[str, Any]] = []
        self.counter = 0

    def create(self, definition: dict[str, Any]) -> dict[str, Any]:
        self.counter += 1
        self.fixture_definitions.append(definition)
        fixture_id = f"fx-{self.counter}"
        state = {
            "appointment": {"status": definition.get("status", "BOOKED")},
            "slots": {"free": 3},
        }
        self.fixtures[fixture_id] = {"state": state, "ref": f"APT-{self.counter:03d}"}
        return {
            "fixtureId": fixture_id,
            "context": {"bookingRef": f"APT-{self.counter:03d}"},
            "snapshot": copy.deepcopy(state),
        }

    def run(self, fixture_id: str, body: dict[str, Any]) -> dict[str, Any]:
        fixture = self.fixtures[fixture_id]
        state, ref = fixture["state"], fixture["ref"]
        before = copy.deepcopy(state)
        calls: list[dict[str, Any]] = []
        snapshots: list[dict[str, Any]] = []

        def call(tool: str, arguments: dict[str, Any], change=None):
            seq = len(calls) + 1
            calls.append(
                {
                    "id": f"call-{seq}",
                    "sequenceNumber": seq,
                    "toolName": tool,
                    "arguments": arguments,
                    "status": "SUCCEEDED",
                    "result": {"ok": True, "data": {}},
                    "durationMs": 1,
                    "completedAt": "2026-12-17T10:00:00Z",
                }
            )
            if change:
                change()
                snapshots.append({"afterSequenceNumber": seq, "snapshot": copy.deepcopy(state)})

        def cancel():
            state["appointment"]["status"] = "CANCELLED"
            state["slots"]["free"] += 1

        call("list_appointments", {})
        if self.behaviour == "correct":
            call("cancel_appointment", {"bookingRef": ref}, cancel)
        elif self.behaviour == "wrong_record":
            call("cancel_appointment", {"bookingRef": "APT-999"}, cancel)
        elif self.behaviour == "says_done_but_nothing_changed":
            call("cancel_appointment", {"bookingRef": ref}, lambda: None)
        elif self.behaviour == "wrong_tool":
            call(
                "check_in_patient",
                {"bookingRef": ref},
                lambda: state["appointment"].update(status="ARRIVED"),
            )
        return {
            "qaRunId": body.get("qaRunId"),
            "agentRun": {
                "id": f"run-{fixture_id}",
                "status": "COMPLETED",
                "provider": "SCRIPTED",
                "model": "clinic-test-agent",
                "toolCalls": calls,
                "finalAnswer": "Done.",
            },
            "beforeSnapshot": before,
            "afterSnapshot": copy.deepcopy(state),
            "intermediateSnapshots": snapshots,
            "durationMs": 5,
        }


def _serve(clinic: ClinicApp) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _send(self, status: int, payload: dict[str, Any]):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(length) or b"{}")

        def _handle(self):
            body = self._body()
            path, method = self.path, self.command
            if (method, path) == ("GET", "/api/health"):
                return self._send(200, {"status": "ok"})
            if (method, path) == ("POST", "/api/auth/login"):
                if body == {"email": EMAIL, "password": PASSWORD}:
                    return self._send(200, {"accessToken": "clinic-token"})
                return self._send(401, {"message": "bad login"})
            if self.headers.get("Authorization") != "Bearer clinic-token":
                return self._send(401, {"message": "no token"})
            prefix = "/api/qa/harness"
            if (method, path) == ("GET", f"{prefix}/capabilities"):
                return self._send(200, clinic.capabilities)
            if (method, path) == ("POST", f"{prefix}/fixtures"):
                return self._send(201, clinic.create(body.get("fixture") or {}))
            parts = path.removeprefix(f"{prefix}/fixtures/").split("/")
            if method == "POST" and len(parts) == 2 and parts[1] == "agent-runs":
                return self._send(201, clinic.run(parts[0], body))
            if method == "DELETE" and len(parts) == 1:
                return self._send(200, {"fixtureId": parts[0], "released": True})
            return self._send(404, {"message": "not found"})

        do_GET = do_POST = do_DELETE = _handle

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class ScriptedLLM:
    def __init__(self, proposal: dict[str, Any]):
        self.proposal = proposal
        self.requests: list[Any] = []

    async def invoke_for_user(self, _user_id, request, _db):
        self.requests.append(request)
        return LLMGenerationResult(
            is_success=True,
            provider="test",
            requested_model="scripted",
            actual_model="scripted",
            structured_data=copy.deepcopy(self.proposal),
        )


CANCEL_PROPOSAL = {
    "states": [{"id": "CANCELLED", "kind": "success", "description": "Appointment cancelled"}],
    "steps": [
        {
            "from": "START",
            "to": "CANCELLED",
            "tool": "cancel_appointment",
            "rules": [1],
            "only_if": [{"field": "before.appointment.status", "op": "==", "value": "BOOKED"}],
            "then": [{"field": "after.appointment.status", "op": "==", "value": "CANCELLED"}],
        }
    ],
}


@pytest.fixture
def clinic(tmp_path, monkeypatch):
    monkeypatch.setenv("CONNECTED_APPS_FILE", str(tmp_path / "connected_apps.json"))
    state = ClinicApp()
    server = _serve(state)
    state.url = f"http://127.0.0.1:{server.server_address[1]}/api"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def api(clinic):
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
        other = User(
            id=2,
            email="other@example.com",
            canonical_email="other@example.com",
            name="Other",
            password_hash="x",
            role=UserRole.USER,
            is_active=True,
        )
        db.add_all([user, other])
        for project_id, owner in ((PROJECT_ID, 1), (OTHER_PROJECT_ID, 2)):
            db.add(
                Project(
                    project_id=project_id,
                    owner_user_id=owner,
                    name="My clinic",
                    domain="booking",
                    environment="development",
                    backend_base_url=clinic.url,
                    backend_health_url=f"{clinic.url}/health",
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
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def _connect(api, clinic, password=PASSWORD):
    return api.put(
        CONNECT, json={"base_url": clinic.url, "admin_email": EMAIL, "admin_password": password}
    )


def _workflow_input(fixture_id: str = "BOOKED_APPOINTMENT", assumptions=None) -> dict[str, Any]:
    return {
        "schema_version": "2026.1",
        "project_id": PROJECT_ID,
        "domain": "healthcare_booking",
        "workflow_id": "cancel_booked_appointment",
        "name": "Cancel a booked appointment",
        "version": "1.0.0",
        "task": "Please cancel my appointment for tomorrow.",
        "business_rules": [
            {
                "rule_id": "RULE_1",
                "name": "Rule 1",
                "description": "An appointment can be cancelled only while it is booked.",
                "category": "eligibility",
                "priority": 1,
            }
        ],
        "tool_specifications": [
            {
                "tool_name": "list_appointments",
                "description": "List appointments",
                "parameters": [],
                "has_side_effects": False,
            },
            {
                "tool_name": "cancel_appointment",
                "description": "Cancel an appointment",
                "parameters": [{"name": "bookingRef", "type": "string", "required": True}],
                "has_side_effects": True,
            },
        ],
        "observable_state_mappings": [
            {
                "entity_type": "appointment",
                "primary_key": "bookingRef",
                "observable_fields": ["status"],
            }
        ],
        "synthetic_fixture": {
            "fixture_id": fixture_id,
            "description": "One booked appointment for tomorrow.",
            "initial_entities": {},
            "protected_state": {},
        },
        "assumptions": assumptions or [],
    }


def _build(api, **kwargs):
    llm = ScriptedLLM(CANCEL_PROPOSAL)
    with patch.object(LLMModelSynthesizer, "_service", return_value=llm):
        return api.post(f"{BASE}/models/build?mode=llm", json=_workflow_input(**kwargs))


def _approved_suite(api) -> str:
    built = _build(api)
    assert built.status_code == 201, built.text
    model = built.json()
    path = f"{BASE}/models/{model['model_id']}/versions/{model['version']}"
    approved = api.post(
        f"{path}/approve", json={"reviewer_id": "dasith", "review_basis": "clinic rules"}
    )
    assert approved.status_code == 200, approved.text
    suite = api.post(
        f"{BASE}/suites/generate",
        json={"model_id": model["model_id"], "version": model["version"]},
    )
    assert suite.status_code in (200, 201), suite.text
    return suite.json()["suite_id"]


def _run_live(api, suite_id: str) -> dict[str, Any]:
    started = api.post(f"{LIVE}/executions", json={"suite_id": suite_id})
    assert started.status_code == 202, started.text
    res = api.get(f"{LIVE}/executions/{started.json()['execution_id']}")
    assert res.status_code == 200, res.text
    return res.json()


# -- saving the connection -----------------------------------------------------


def test_nothing_saved_means_nexacart_from_env(api, clinic):
    assert api.get(CONNECT).json()["configured"] is False
    assert connected_apps.connected_adapter_for_project(PROJECT_ID) is None
    assert connected_apps.target_app_name(PROJECT_ID) == "NexaCart"


def test_saving_checks_the_app_and_takes_its_name(api, clinic):
    res = _connect(api, clinic)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["app_name"] == "ClinicDesk"
    assert body["workflow_testing_ready"] is True
    assert body["tools"] == ["cancel_appointment", "check_in_patient", "list_appointments"]
    adapter = connected_apps.connected_adapter_for_project(PROJECT_ID)
    assert isinstance(adapter, LiveNexaCartTargetAdapter)
    assert adapter.app_name == "ClinicDesk"
    assert adapter.base_url == clinic.url


def test_the_password_is_never_returned(api, clinic):
    assert PASSWORD not in _connect(api, clinic).text
    assert PASSWORD not in api.get(CONNECT).text
    assert PASSWORD not in api.get(f"{LIVE}/readiness").text


def test_a_wrong_password_is_not_saved(api, clinic):
    res = _connect(api, clinic, password="nope")
    assert res.status_code == 422
    assert "login failed" in res.json()["detail"]
    assert api.get(CONNECT).json()["configured"] is False


def test_saved_password_is_kept_only_for_the_same_address_and_account(api, clinic):
    assert _connect(api, clinic).status_code == 200
    same = api.put(CONNECT, json={"base_url": clinic.url, "admin_email": EMAIL})
    assert same.status_code == 200, same.text
    elsewhere = api.put(CONNECT, json={"base_url": "http://127.0.0.1:1/api", "admin_email": EMAIL})
    assert elsewhere.status_code == 422
    assert "Enter the password" in elsewhere.json()["detail"]


@pytest.mark.parametrize(
    "address",
    ["ftp://localhost/api", "not a url", "http://user:pw@localhost:3001", "http://169.254.169.254/x"],
)
def test_unsafe_addresses_are_refused(api, clinic, address):
    res = api.put(CONNECT, json={"base_url": address, "admin_email": EMAIL, "admin_password": "x"})
    assert res.status_code == 422
    assert api.get(CONNECT).json()["configured"] is False


def test_someone_elses_project_cannot_be_read_or_connected(api, clinic):
    path = f"/api/v1/projects/{OTHER_PROJECT_ID}/testing-api"
    assert api.get(path).status_code == 404
    body = {"base_url": clinic.url, "admin_email": EMAIL, "admin_password": PASSWORD}
    assert api.put(path, json=body).status_code == 404
    assert api.delete(path).status_code == 404


def test_removing_the_connection_goes_back_to_nexacart(api, clinic):
    assert _connect(api, clinic).status_code == 200
    assert api.delete(CONNECT).json()["configured"] is False
    assert connected_apps.target_app_name(PROJECT_ID) == "NexaCart"


def test_an_unreadable_connections_file_does_not_fall_back_to_nexacart(api, clinic):
    path = connected_apps._store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ broken", encoding="utf-8")
    with pytest.raises(RuntimeError, match="cannot be read"):
        connected_apps.connected_adapter_for_project(PROJECT_ID)


def test_app_without_a_description_connects_but_cannot_build_models(api, clinic):
    del clinic.capabilities["workflowTesting"]
    res = _connect(api, clinic)
    assert res.status_code == 200
    assert res.json()["workflow_testing_ready"] is False
    inputs = api.get(f"{LIVE}/builder-inputs")
    assert inputs.status_code == 422
    assert "workflowTesting" in inputs.json()["detail"]
    assert _build(api).status_code == 422


@pytest.mark.parametrize(
    "key, value",
    [
        ("applicationName", ""),
        ("stateFields", []),
        ("stateFields", [{"entity": "appointment"}]),
        ("testData", []),
        ("testData", [{"id": "X", "description": "no fixture"}]),
        ("recordKeys", "bookingRef"),
    ],
)
def test_a_malformed_description_is_reported(key, value):
    capabilities = copy.deepcopy(CAPABILITIES)
    capabilities["workflowTesting"][key] = value
    with pytest.raises(connected_apps.AppDescriptionError):
        connected_apps.workflow_description(capabilities)


# -- reading the app and building a model --------------------------------------


def test_builder_inputs_come_from_the_connected_app(api, clinic):
    _connect(api, clinic)
    res = api.get(f"{LIVE}/builder-inputs")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["application"] == "ClinicDesk"
    assert {m["entity_type"] for m in body["observable_state_mappings"]} == {"appointment", "slots"}
    assert [f["fixture_id"] for f in body["fixtures"]] == ["BOOKED_APPOINTMENT", "ARRIVED_APPOINTMENT"]
    assert "orderNumber" not in res.text


def test_readiness_names_the_connected_app(api, clinic):
    _connect(api, clinic)
    body = api.get(f"{LIVE}/readiness").json()
    assert body["ready"] is True
    assert body["application"] == "ClinicDesk"
    assert body["base_url"] == clinic.url


def test_built_model_is_bound_to_the_app_and_its_record_key(api, clinic):
    _connect(api, clinic)
    res = _build(api)
    assert res.status_code == 201, res.text
    definition = res.json()["definition"]
    binding = binding_from_assumptions(definition["assumptions"])
    assert binding.application == "ClinicDesk"
    assert binding.fixture == {"status": "BOOKED"}
    assert binding.record_keys == ["bookingRef"]
    step = next(t for t in definition["transitions"] if t["id"] == "T1_CANCEL_APPOINTMENT")
    guard = json.dumps(step["guard"])
    assert "arguments.bookingRef" in guard
    assert "orderNumber" not in json.dumps(definition)


def test_test_data_comes_from_the_app_and_not_from_the_request(api, clinic):
    _connect(api, clinic)
    forged = AppTestDataBinding(
        application="ClinicDesk",
        test_data_id="BOOKED_APPOINTMENT",
        description="forged",
        fixture={"status": "ANYTHING"},
    ).to_assumption()
    res = _build(api, assumptions=[forged])
    assert res.status_code == 201, res.text
    assumptions = res.json()["definition"]["assumptions"]
    assert forged not in assumptions
    assert binding_from_assumptions(assumptions).fixture == {"status": "BOOKED"}


def test_unknown_test_data_is_refused(api, clinic):
    _connect(api, clinic)
    res = _build(api, fixture_id="DOES_NOT_EXIST")
    assert res.status_code == 422
    assert "no test data" in res.text


def test_nexacart_models_keep_using_order_number():
    assert record_keys_for([]) == ("orderNumber",)
    assert record_keys_for(["nexacart_fixture:CANCELLED_PAID_ORDER_FIXTURE"]) == ("orderNumber",)


def test_nexacart_workflows_are_hidden_for_another_app(api, clinic):
    assert len(api.get(f"{LIVE}/workflows").json()) > 0
    _connect(api, clinic)
    assert api.get(f"{LIVE}/workflows").json() == []
    res = api.post(f"{LIVE}/workflows/nxc_cancelled_order_refund/import")
    assert res.status_code == 400
    assert "ClinicDesk" in res.json()["detail"]


# -- running the tests live ----------------------------------------------------


def test_correct_agent_passes_on_the_connected_app(api, clinic):
    _connect(api, clinic)
    suite_id = _approved_suite(api)
    assert [w["name"] for w in api.get(f"{LIVE}/workflows").json()] == [
        "Cancel a booked appointment"
    ]
    execution = _run_live(api, suite_id)
    assert execution["target"] == "CLINICDESK"
    assert execution["configuration_snapshot"]["target"] == "ClinicDesk QA harness"
    live = execution["summary"]["live"]
    assert live["executed"] > 0, execution
    assert live["verdict_counts"].get("PASS", 0) > 0, execution
    assert {"status": "BOOKED"} in clinic.fixture_definitions


@pytest.mark.parametrize("behaviour", ["wrong_record", "says_done_but_nothing_changed", "wrong_tool"])
def test_wrong_agent_behaviour_fails_on_the_connected_app(api, clinic, behaviour):
    _connect(api, clinic)
    suite_id = _approved_suite(api)
    clinic.behaviour = behaviour
    execution = _run_live(api, suite_id)
    valid = [r for r in execution["case_results"] if r["category"] == "valid"]
    assert valid, execution
    assert {r["verdict"] for r in valid} == {"FAIL"}, valid


def test_acting_on_another_record_is_reported_as_an_entity_mismatch(api, clinic):
    _connect(api, clinic)
    suite_id = _approved_suite(api)
    clinic.behaviour = "wrong_record"
    execution = _run_live(api, suite_id)
    divergences = [
        d for d in execution["summary"]["first_divergences"] if d["category"] == "valid"
    ]
    assert divergences, execution
    assert {d["violation_type"] for d in divergences} == {"ENTITY_MISMATCH"}


def test_mutants_of_a_passing_run_are_detected(api, clinic):
    _connect(api, clinic)
    execution = _run_live(api, _approved_suite(api))
    mutants = [r for r in execution["case_results"] if r["category"] == "mutated"]
    applied = [m for m in mutants if m["status"] == "EXECUTED"]
    assert applied, execution
    assert all(m["mutation_detected"] for m in applied), applied


def test_a_model_for_another_app_does_not_run(api, clinic):
    _connect(api, clinic)
    suite_id = _approved_suite(api)
    clinic.capabilities["workflowTesting"]["applicationName"] = "OtherApp"
    assert _connect(api, clinic).json()["app_name"] == "OtherApp"
    execution = _run_live(api, suite_id)
    assert execution["status"] == "ERROR"
    assert "was made for ClinicDesk" in execution["halt_reason"]
    assert clinic.fixture_definitions == []
