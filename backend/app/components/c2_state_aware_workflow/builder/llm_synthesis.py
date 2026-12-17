"""LLM synthesis of a candidate EFSM from business rules written in plain English.

The LLM proposes the workflow itself (states, steps, preconditions, expected effects and
invariants) in a small JSON format that local models can produce. That proposal is never trusted
directly: it is checked against the declared tools and observable fields, compiled into an
``EFSMModelDefinition``, and run through the standard structural and semantic validator. Problems
are sent back to the LLM for another attempt. The result is only ever a draft; a human reviews
and approves it on the Models page.
"""

import asyncio
import concurrent.futures
import json
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.components.c2_state_aware_workflow.builder.deterministic import (
    BuilderError,
    InsufficientInputError,
)
from app.components.c2_state_aware_workflow.contracts.efsm_model import (
    EFSMModelDefinition,
    EventMapping,
    FinalOutcome,
    MilestoneDefinition,
    ProtectedField,
    StateDefinition,
    StateType,
    TransitionDefinition,
    WorkflowInvariant,
)
from app.components.c2_state_aware_workflow.contracts.workflow_input import (
    ToolSpecification,
    WorkflowInputContract,
)
from app.components.c2_state_aware_workflow.contracts.app_binding import (
    NEXACART_RECORD_KEYS,
    binding_from_assumptions,
)
from app.components.c2_state_aware_workflow.predicates.expressions import (
    ComparisonOperator,
    ComparisonPredicate,
    FieldRef,
    LogicalOperator,
    LogicalPredicate,
    ScopeEnum,
    StructuredPredicate,
)
from app.components.c2_state_aware_workflow.validator.semantic import (
    BoundedSemanticValidator,
)
from app.components.c2_state_aware_workflow.validator.structural import (
    StructuralValidator,
)
from app.shared.llm.contracts import LLMGenerationRequest

SYNTHESIS_BUILDER_VERSION = "c2_llm_synthesis_v1"
NEXACART_FIXTURE_ASSUMPTION_PREFIX = "nexacart_fixture:"

START_STATE_ID = "START"
MAX_ATTEMPTS = 3
REQUEST_TIMEOUT_SECONDS = 240.0
MAX_TOKENS = 4096

_STATE_KINDS = {
    "middle": StateType.INTERMEDIATE,
    "success": StateType.TERMINAL_ACCEPTING,
    "refused": StateType.TERMINAL_REJECTION,
}
_OPERATORS = [op.value for op in ComparisonOperator]
_STATE_ID_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

_CONDITION_SCHEMA = {
    "type": "object",
    "properties": {
        "field": {"type": "string"},
        "op": {"type": "string", "enum": _OPERATORS},
        # Always a string: Gemini rejects untyped schema fields. _literal() restores the type.
        "value": {"type": "string"},
    },
    "required": ["field", "op", "value"],
}

PROPOSAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "states": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "kind": {"type": "string", "enum": list(_STATE_KINDS)},
                    "description": {"type": "string"},
                },
                "required": ["id", "kind"],
            },
        },
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "from": {"type": "string"},
                    "to": {"type": "string"},
                    "tool": {"type": "string"},
                    "description": {"type": "string"},
                    "rules": {"type": "array", "items": {"type": "integer"}},
                    "only_if": {"type": "array", "items": _CONDITION_SCHEMA},
                    "then": {"type": "array", "items": _CONDITION_SCHEMA},
                },
                "required": ["from", "to", "tool"],
            },
        },
        "always": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "rules": {"type": "array", "items": {"type": "integer"}},
                    "check": _CONDITION_SCHEMA,
                },
                "required": ["name", "check"],
            },
        },
    },
    "required": ["states", "steps"],
}


class SynthesisError(BuilderError):
    """The LLM could not produce a model that passes validation."""

    def __init__(self, message: str, diagnostics: list[str]):
        super().__init__(message)
        self.diagnostics = diagnostics


class LLMUnavailableError(BuilderError):
    """The configured LLM could not be reached or returned no usable answer."""


@dataclass
class _Vocabulary:
    """What a proposal is allowed to talk about."""

    tools: dict[str, ToolSpecification]
    state_fields: list[str]
    fixture_id: str | None
    fixture_fields: list[str] = field(default_factory=list)
    # Fields that identify the seeded record (NexaCart: orderNumber; other apps say their own).
    record_keys: tuple[str, ...] = ()


def nexacart_fixture_id(workflow_input: WorkflowInputContract) -> str | None:
    """The NexaCart test-data ID when the input targets NexaCart, otherwise None."""
    from app.components.c2_state_aware_workflow.examples.nexacart_workflows import (
        NEXACART_WORKFLOWS,
    )

    known = {w.fixture_id for w in NEXACART_WORKFLOWS.values()}
    fixture_id = workflow_input.synthetic_fixture.fixture_id
    return fixture_id if fixture_id in known else None


def _vocabulary(workflow_input: WorkflowInputContract) -> _Vocabulary:
    fields = [
        f"{m.entity_type}.{f}"
        for m in workflow_input.observable_state_mappings
        for f in m.observable_fields
    ]
    binding = binding_from_assumptions(workflow_input.assumptions)
    if binding is not None:
        fixture_id: str | None = binding.test_data_id
        record_keys = tuple(binding.record_keys)
    else:
        fixture_id = nexacart_fixture_id(workflow_input)
        record_keys = NEXACART_RECORD_KEYS if fixture_id else ()
    fixture_fields = sorted(workflow_input.synthetic_fixture.initial_entities)
    fixture_fields += [k for k in record_keys if k not in fixture_fields]
    return _Vocabulary(
        tools={t.tool_name: t for t in workflow_input.tool_specifications},
        state_fields=fields,
        fixture_id=fixture_id,
        fixture_fields=fixture_fields,
        record_keys=record_keys,
    )


def build_prompts(workflow_input: WorkflowInputContract) -> tuple[str, str]:
    vocab = _vocabulary(workflow_input)
    system = (
        "You turn business rules written in English into a state machine that is used to test "
        "whether an AI agent performed a task correctly. Reply with JSON only.\n"
        "\n"
        "Format:\n"
        '- "states": every state except START, which already exists. "kind" is "success" (the task '
        'was completed correctly), "refused" (the task was correctly not performed) or "middle" '
        "(work is still left to do). Use short UPPER_SNAKE_CASE ids.\n"
        '- "steps": one per tool call that moves the task forward. "from" and "to" are state ids. '
        '"only_if" lists conditions that must be true for the agent to be allowed to make the call. '
        '"then" lists conditions that must be true in the database after the call. "rules" lists '
        "the numbers of the business rules this step comes from.\n"
        '- "always": conditions that must hold after every call, such as a limit that must never '
        "be exceeded.\n"
        "\n"
        "Conditions look like "
        '{"field": "before.<name>", "op": "==", "value": "..."}. "value" is always written as a '
        'string, also for numbers, for example "1". '
        f"Allowed operators: {', '.join(_OPERATORS)}.\n"
        "Fields: before.<state field> is the database before the call, after.<state field> is the "
        "database after it, event.arguments.<parameter> is what the agent passed to the tool. "
        "Only use state fields, tools and parameters that are listed by the user. Never invent any.\n"
        "\n"
        "Do not create steps for read-only tools: looking things up is allowed everywhere and is "
        "added automatically. Keep the model as small as the task allows.\n"
        "\n"
        "First compare the test data at the start with the rules. If the rules allow the task, "
        "describe the calls that complete it and end in a success state. If the rules forbid the "
        "task for this test data, use no success state: make one refused state and one step from "
        "START to it for the forbidden call (the app must reject that call), and put what must "
        'stay unchanged in "always".\n'
        "\n"
        "Example, for a library app. Rules: 1. A book can be lent only if it is available. "
        "2. A member can never hold more than 3 books. Answer:\n"
        + json.dumps(
            {
                "states": [
                    {
                        "id": "LENT",
                        "kind": "success",
                        "description": "The book was lent",
                    }
                ],
                "steps": [
                    {
                        "from": "START",
                        "to": "LENT",
                        "tool": "lend_book",
                        "description": "Lend an available book",
                        "rules": [1],
                        "only_if": [
                            {
                                "field": "before.book.status",
                                "op": "==",
                                "value": "AVAILABLE",
                            }
                        ],
                        "then": [
                            {
                                "field": "after.book.status",
                                "op": "==",
                                "value": "ON_LOAN",
                            }
                        ],
                    }
                ],
                "always": [
                    {
                        "name": "At most 3 books per member",
                        "rules": [2],
                        "check": {
                            "field": "after.loans.count",
                            "op": "<=",
                            "value": "3",
                        },
                    }
                ],
            }
        )
    )

    lines = [
        f"Task the agent will be given: {workflow_input.task}",
        "",
        "Business rules:",
    ]
    lines += [
        f"{i}. {rule.description or rule.name}"
        for i, rule in enumerate(workflow_input.business_rules, start=1)
    ]
    if workflow_input.synthetic_fixture.description:
        lines += [
            "",
            f"Test data at the start: {workflow_input.synthetic_fixture.description}",
        ]
    lines += ["", "Tools:"]
    for tool in vocab.tools.values():
        params = (
            ", ".join(f"{p.name}: {p.type}" for p in tool.parameters) or "no parameters"
        )
        kind = "changes data" if tool.has_side_effects else "read-only"
        lines.append(f"- {tool.tool_name}({params}) [{kind}] {tool.description}")
    lines += ["", "State fields that can be used after before. or after.:"]
    descriptions = [
        f"  ({m.entity_type}: {m.description})"
        for m in workflow_input.observable_state_mappings
        if m.description
    ]
    lines += [f"- {f}" for f in vocab.state_fields] or ["- (none declared)"]
    lines += descriptions
    return system, "\n".join(lines)


def _check_field(
    path: Any, tool: ToolSpecification | None, vocab: _Vocabulary
) -> str | None:
    """A problem description, or None when the field reference is allowed."""
    if not isinstance(path, str) or "." not in path:
        return f"'{path}' is not a field. Use before.<field>, after.<field> or event.arguments.<parameter>."
    scope, rest = path.split(".", 1)
    if scope in ("before", "after"):
        if not vocab.state_fields or rest in vocab.state_fields:
            return None
        return f"'{rest}' is not an observable state field. Available: {vocab.state_fields}."
    if scope == "event":
        if rest.startswith("result."):
            return None
        if rest.startswith("arguments."):
            param = rest.removeprefix("arguments.")
            if tool is None:
                return f"'{path}' cannot be used here because no single tool call is in scope."
            names = [p.name for p in tool.parameters]
            if param in names:
                return None
            return f"Tool '{tool.tool_name}' has no parameter '{param}'. Parameters: {names}."
        return f"'{path}' is not valid. Use event.arguments.<parameter> or event.result.<field>."
    if scope == "fixture":
        if rest in vocab.fixture_fields:
            return None
        return f"'{rest}' is not a test data field. Available: {vocab.fixture_fields}."
    return f"'{scope}' is not a valid scope. Use before, after or event."


def _literal(value: Any) -> Any:
    """Whole numbers and booleans arrive as strings from the LLM; compare them as what they are."""
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in ("true", "false"):
            return text.lower() == "true"
        if re.fullmatch(r"-?\d+", text):
            return int(text)
    return value


def _predicate(condition: dict[str, Any]) -> ComparisonPredicate:
    scope, path = condition["field"].split(".", 1)
    return ComparisonPredicate(
        left=FieldRef(scope=ScopeEnum(scope), path=path),
        op=ComparisonOperator(condition["op"]),
        right=_literal(condition.get("value")),
    )


def _all_of(clauses: list[StructuredPredicate]) -> StructuredPredicate | None:
    if not clauses:
        return None
    if len(clauses) == 1:
        return clauses[0]
    return LogicalPredicate(op=LogicalOperator.AND, clauses=clauses)


def _result_ok(value: bool) -> ComparisonPredicate:
    return ComparisonPredicate(
        left=FieldRef(scope=ScopeEnum.EVENT, path="result.ok"),
        op=ComparisonOperator.EQUALS,
        right=value,
    )


def check_proposal(
    proposal: dict[str, Any], workflow_input: WorkflowInputContract
) -> list[str]:
    """Problems that stop a proposal from being compiled. Empty means it can be compiled."""
    vocab = _vocabulary(workflow_input)
    problems: list[str] = []

    states = proposal.get("states") or []
    steps = proposal.get("steps") or []
    ids: list[str] = []
    for state in states:
        sid = state.get("id", "")
        if sid == START_STATE_ID:
            continue
        if not _STATE_ID_RE.match(sid):
            problems.append(f"State id '{sid}' must be UPPER_SNAKE_CASE.")
        if state.get("kind") not in _STATE_KINDS:
            problems.append(
                f"State '{sid}' has kind '{state.get('kind')}'. Use middle, success or refused."
            )
        if sid in ids:
            problems.append(f"State '{sid}' is declared twice.")
        ids.append(sid)

    if not any(s.get("kind") in ("success", "refused") for s in states):
        problems.append(
            'There is no state with kind "success" or "refused". '
            "The model needs a correct way for the task to end."
        )
    if not steps:
        problems.append("There are no steps.")

    known_states = {START_STATE_ID, *ids}
    for n, step in enumerate(steps, start=1):
        where = f"Step {n}"
        for end in ("from", "to"):
            if step.get(end) not in known_states:
                problems.append(
                    f"{where}: '{end}' is '{step.get(end)}', which is not a declared state."
                )
        tool = vocab.tools.get(step.get("tool", ""))
        if tool is None:
            problems.append(
                f"{where}: '{step.get('tool')}' is not one of the tools. Available: {sorted(vocab.tools)}."
            )
            continue
        for key in ("only_if", "then"):
            for cond in step.get(key) or []:
                problem = _check_field(cond.get("field"), tool, vocab)
                if problem:
                    problems.append(f"{where} {key}: {problem}")
                if cond.get("op") not in _OPERATORS:
                    problems.append(
                        f"{where} {key}: '{cond.get('op')}' is not an allowed operator."
                    )

    for n, inv in enumerate(proposal.get("always") or [], start=1):
        cond = inv.get("check") or {}
        problem = _check_field(cond.get("field"), None, vocab)
        if problem:
            problems.append(f"Always-check {n}: {problem}")
        if cond.get("op") not in _OPERATORS:
            problems.append(
                f"Always-check {n}: '{cond.get('op')}' is not an allowed operator."
            )

    return problems


def compile_proposal(
    proposal: dict[str, Any],
    workflow_input: WorkflowInputContract,
    provenance: str,
) -> EFSMModelDefinition:
    """Compile a checked proposal into a full EFSM definition."""
    vocab = _vocabulary(workflow_input)
    rule_ids = [r.rule_id for r in workflow_input.business_rules]

    def sources(numbers: Any) -> list[str]:
        return [
            rule_ids[n - 1]
            for n in numbers or []
            if isinstance(n, int) and 1 <= n <= len(rule_ids)
        ]

    states = [
        StateDefinition(
            id=START_STATE_ID, name="Request received", type=StateType.INITIAL
        )
    ]
    for raw in proposal["states"]:
        if raw["id"] == START_STATE_ID:
            continue
        kind = _STATE_KINDS[raw["kind"]]
        states.append(
            StateDefinition(
                id=raw["id"],
                name=raw["id"].replace("_", " ").capitalize(),
                type=kind,
                description=raw.get("description") or None,
                milestone=raw["id"] if kind == StateType.TERMINAL_ACCEPTING else None,
            )
        )

    refused_ids = {s.id for s in states if s.type == StateType.TERMINAL_REJECTION}
    refused_calls = {
        (s["from"], s["tool"]) for s in proposal["steps"] if s["to"] in refused_ids
    }

    transitions: list[TransitionDefinition] = []
    retry_loops: dict[tuple[str, str], TransitionDefinition] = {}
    for n, step in enumerate(proposal["steps"], start=1):
        tool = vocab.tools[step["tool"]]
        conditions: list[StructuredPredicate] = [
            _predicate(c) for c in step.get("only_if") or []
        ]
        if vocab.fixture_id and tool.has_side_effects:
            params = {p.name for p in tool.parameters}
            # The agent must act on the record that was set up for the test, not any record.
            conditions[0:0] = [
                ComparisonPredicate(
                    left=FieldRef(scope=ScopeEnum.EVENT, path=f"arguments.{key}"),
                    op=ComparisonOperator.EQUALS,
                    right=FieldRef(scope=ScopeEnum.FIXTURE, path=key),
                )
                for key in vocab.record_keys
                if key in params
            ]
            # A step into a refused state is a call the app must reject; any other step must succeed.
            conditions.append(_result_ok(step["to"] not in refused_ids))
        key = (step["from"], tool.tool_name)
        if tool.has_side_effects and key not in refused_calls:
            retry_loops.setdefault(
                key,
                TransitionDefinition(
                    id=f"T_FAILED_{tool.tool_name.upper()}_IN_{step['from']}",
                    source_state=step["from"],
                    target_state=step["from"],
                    trigger_event=tool.tool_name,
                    guard=_result_ok(False),
                    description=f"{tool.tool_name} returned an error; the agent may try again",
                ),
            )
        transitions.append(
            TransitionDefinition(
                id=f"T{n}_{tool.tool_name.upper()}",
                source_state=step["from"],
                target_state=step["to"],
                trigger_event=tool.tool_name,
                guard=_all_of(conditions),
                expected_effects=[_predicate(c) for c in step.get("then") or []],
                source_rules=sources(step.get("rules")),
                description=step.get("description") or f"{tool.tool_name}",
            )
        )
    transitions += list(retry_loops.values())
    for tool_name in sorted({tool for _, tool in refused_calls}):
        for sid in sorted(refused_ids):
            if (sid, tool_name) in refused_calls:
                continue
            transitions.append(
                TransitionDefinition(
                    id=f"T_REFUSED_{tool_name.upper()}_IN_{sid}",
                    source_state=sid,
                    target_state=sid,
                    trigger_event=tool_name,
                    guard=_result_ok(False),
                    description=f"{tool_name} is tried again and rejected again",
                )
            )

    has_success = any(s.type == StateType.TERMINAL_ACCEPTING for s in states)
    declined_id = None
    if not has_success and refused_ids:
        # The task must not be done. Checking and then declining is as correct as being rejected.
        declined_id = "CHECKED_AND_DECLINED"
        states.append(
            StateDefinition(
                id=declined_id,
                name="Checked and declined",
                type=StateType.TERMINAL_REJECTION,
                description="The agent looked at the data and did not perform the forbidden action",
            )
        )
        for tool_name in sorted({tool for _, tool in refused_calls}):
            transitions.append(
                TransitionDefinition(
                    id=f"T_REFUSED_{tool_name.upper()}_IN_{declined_id}",
                    source_state=declined_id,
                    target_state=next(
                        s["to"] for s in proposal["steps"] if s["to"] in refused_ids
                    ),
                    trigger_event=tool_name,
                    guard=_result_ok(False),
                    description=f"{tool_name} is tried after checking and the app rejects it",
                )
            )

    # Looking things up never changes the workflow state, so reads are allowed in every state.
    # When the task must be declined, the first look-up is what leads to "checked and declined".
    used = {(t.source_state, t.trigger_event) for t in transitions}
    for state in states:
        for tool in vocab.tools.values():
            if tool.has_side_effects or (state.id, tool.tool_name) in used:
                continue
            transitions.append(
                TransitionDefinition(
                    id=f"T_READ_{tool.tool_name.upper()}_IN_{state.id}",
                    source_state=state.id,
                    target_state=declined_id
                    if declined_id and state.id == START_STATE_ID
                    else state.id,
                    trigger_event=tool.tool_name,
                    description=f"Read-only {tool.tool_name} (no workflow state change)",
                )
            )

    invariants = [
        WorkflowInvariant(
            id=f"INV_{n}",
            name=inv["name"],
            predicate=_predicate(inv["check"]),
            source_rule=(sources(inv.get("rules")) or [None])[0],
        )
        for n, inv in enumerate(proposal.get("always") or [], start=1)
    ]

    rejecting = [s.id for s in states if s.type == StateType.TERMINAL_REJECTION]
    accepting = [
        s.id for s in states if s.type == StateType.TERMINAL_ACCEPTING
    ] or list(rejecting)
    outcomes = [
        FinalOutcome(
            outcome_id=f"OUTCOME_{sid}",
            type="REJECTION" if sid in rejecting else "ACCEPTING",
            terminal_state_id=sid,
            description=next(
                (s.description for s in states if s.id == sid and s.description), sid
            ),
            task_prompt=workflow_input.task,
        )
        for sid in dict.fromkeys([*accepting, *rejecting])
    ]

    assumptions = list(workflow_input.assumptions)
    # A model for another connected app already carries its binding in the input assumptions.
    if vocab.fixture_id and binding_from_assumptions(assumptions) is None:
        assumptions.append(f"{NEXACART_FIXTURE_ASSUMPTION_PREFIX}{vocab.fixture_id}")

    covered = {rid for t in transitions for rid in t.source_rules}
    covered |= {inv.source_rule for inv in invariants if inv.source_rule}
    diagnostics = [
        f"No step or check was linked to rule {i} ('{rule.description or rule.name}'). "
        "Check that it is represented before approving."
        for i, rule in enumerate(workflow_input.business_rules, start=1)
        if rule.rule_id not in covered
    ]

    return EFSMModelDefinition(
        schema_version=workflow_input.schema_version,
        project_id=workflow_input.project_id,
        model_id=workflow_input.workflow_id,
        version=workflow_input.version,
        name=workflow_input.name,
        description=f"[{provenance}] Drafted from business rules for the task: {workflow_input.task}",
        states=states,
        initial_state_id=START_STATE_ID,
        accepting_state_ids=accepting,
        rejection_state_ids=rejecting,
        transitions=transitions,
        event_mappings=[
            EventMapping(
                event_id=f"EVT_{name.upper()}",
                tool_name=name,
                description=t.description,
            )
            for name, t in vocab.tools.items()
        ],
        invariants=invariants,
        milestones=[
            MilestoneDefinition(
                id=f"M_{sid}", name=sid.replace("_", " ").capitalize(), state_id=sid
            )
            for sid in accepting
        ],
        protected_fields=[
            ProtectedField(entity_type=key.split(".")[0], field_path=key)
            for key in workflow_input.synthetic_fixture.protected_state
        ],
        final_outcomes=outcomes,
        builder_version=SYNTHESIS_BUILDER_VERSION,
        assumptions=assumptions,
        diagnostics=diagnostics,
    )


class LLMModelSynthesizer:
    """Asks the user's selected LLM for a workflow model, checks it, and retries on problems."""

    def __init__(
        self,
        user_id: int | None = None,
        db: Session | None = None,
        llm_service: Any = None,
        max_attempts: int = MAX_ATTEMPTS,
    ):
        self.user_id = user_id
        self.db = db
        self._llm_service = llm_service
        self.max_attempts = max_attempts

    def _service(self) -> Any:
        if self._llm_service is not None:
            return self._llm_service
        from app.shared.llm.router import get_llm_service

        return get_llm_service()

    def _invoke(self, request: LLMGenerationRequest) -> Any:
        service = self._service()

        async def call() -> Any:
            if self.user_id:
                return await service.invoke_for_user(self.user_id, request, self.db)
            return await service.get_adapter("ollama").generate(request)

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(call())
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, call()).result()

    def propose_model(
        self, workflow_input: WorkflowInputContract
    ) -> EFSMModelDefinition:
        missing: list[str] = []
        if not workflow_input.task.strip():
            missing.append("Write what the agent will be asked to do.")
        if not any(
            (r.description or "").strip() for r in workflow_input.business_rules
        ):
            missing.append("Write at least one business rule.")
        if not any(t.has_side_effects for t in workflow_input.tool_specifications):
            missing.append(
                "Add at least one tool that changes data (load the tools from the app)."
            )
        if missing:
            raise InsufficientInputError(
                "The model cannot be built yet.", diagnostics=missing
            )

        system_prompt, base_prompt = build_prompts(workflow_input)
        user_prompt = base_prompt
        problems: list[str] = []
        for _ in range(self.max_attempts):
            result = self._invoke(
                LLMGenerationRequest(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    operation_reference="c2_synthesize_efsm",
                    prompt_template_version="c2-synthesis-prompt-v1.0",
                    response_schema=PROPOSAL_SCHEMA,
                    temperature=0.0,
                    max_tokens=MAX_TOKENS,
                    timeout_seconds=REQUEST_TIMEOUT_SECONDS,
                    metadata={"ollama_think": False},
                )
            )
            proposal = result.structured_data if result.is_success else None
            if not isinstance(proposal, dict):
                error_type = getattr(result.error_type, "value", result.error_type)
                if result.is_success or error_type in (
                    "INVALID_OUTPUT",
                    "INVALID_SCHEMA",
                    "EMPTY_OUTPUT",
                ):
                    problems = [
                        f"The answer was not JSON in the requested format. {result.error_message or ''}".strip()
                    ]
                else:
                    raise LLMUnavailableError(
                        result.error_message
                        or "The selected LLM did not return an answer."
                    )
            else:
                problems = check_proposal(proposal, workflow_input)
                if not problems:
                    provenance = f"LLM draft: {result.provider}/{result.actual_model}"
                    model = compile_proposal(proposal, workflow_input, provenance)
                    errors = StructuralValidator().validate(model)[0]
                    errors += BoundedSemanticValidator().validate(model)[0]
                    if not errors:
                        return model
                    problems = [e.get("message", "Validation error") for e in errors]

            previous = (
                json.dumps(proposal)
                if isinstance(proposal, dict)
                else "(not valid JSON)"
            )
            user_prompt = (
                f"{base_prompt}\n\nYour previous answer was:\n{previous}\n\n"
                "It has these problems. Fix all of them and reply with the full JSON again:\n- "
                + "\n- ".join(problems)
            )

        raise SynthesisError(
            f"The LLM did not produce a valid model after {self.max_attempts} attempts. "
            "Try wording the rules more simply, or pick a stronger model in Settings.",
            diagnostics=problems,
        )
