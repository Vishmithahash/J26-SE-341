"""Traces for the 125-case core benchmark (v1.1).

Version 1.0 generated each case type once per workflow and copied it five times with a
different entity ID, so every held-out case had an identical twin in the development
partition. Here each of the five variations is a different trace.

Faulty variations differ in the calls made or in the state that results. The smaller
workflows have only one valid call sequence, so their valid variations differ in the
application state they run against.
"""

from typing import Any

from app.components.c2_state_aware_workflow.contracts.evaluation_result import (
    RuntimeVerdict,
)
from app.components.c2_state_aware_workflow.contracts.experiment import (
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
from app.components.c2_state_aware_workflow.experiments.fault_suite import (
    FaultShape,
    Step,
)

State = dict[str, Any]
CaseTable = dict[str, tuple[FaultShape, ...]]

NORMAL = "CONFORMING_NORMAL"
REJECTION = "CONFORMING_REJECTION"
CORRUPTION = "STATE_CORRUPTION"
OUT_OF_ORDER = "OUT_OF_ORDER"
SKIPPED = "SKIPPED_INSPECTION"

_FAMILIES = {
    NORMAL: MutationFamily.NONE,
    REJECTION: MutationFamily.NONE,
    CORRUPTION: MutationFamily.STATE_EFFECT_CORRUPTION,
    OUT_OF_ORDER: MutationFamily.OUT_OF_ORDER_ACTION,
    SKIPPED: MutationFamily.SKIPPED_INTERMEDIATE_ACTION,
}


def _valid(description: str, *steps: Step) -> FaultShape:
    return FaultShape(description, steps, divergence_at=-1)


def _fault(description: str, divergence_at: int, *steps: Step) -> FaultShape:
    return FaultShape(description, steps, divergence_at)


def _refund_cases() -> CaseTable:
    base: State = {"order_502_payment_status": "UNPAID"}
    paid = {**base, "payment_status": "PAID"}
    refunded = {**base, "payment_status": "REFUNDED"}

    def step(tool: str, before: State = paid, after: State | None = None) -> Step:
        arguments = (
            {"customer_id": 42} if tool == "get_customer_orders" else {"order_id": 503}
        )
        return Step(tool, arguments, before, after or before)

    orders, select = step("get_customer_orders"), step("select_order")
    inspect, request = step("get_order_details"), step("request_refund")
    verify = step("verify_refund_status", paid, refunded)

    def verify_to(**changes: Any) -> Step:
        return step("verify_refund_status", paid, {**paid, **changes})

    def happy(extra: State, *, inspected: bool, pending: bool = False) -> tuple:
        start = {**paid, **extra}
        if pending:
            start["payment_status"] = "REFUND_PENDING"
        end = {**refunded, **extra}
        calls = ["get_customer_orders", "select_order"]
        if inspected:
            calls.append("get_order_details")
        calls.append("request_refund")
        return (
            *(step(tool, {**paid, **extra}) for tool in calls),
            step("verify_refund_status", start, end),
        )

    def reject(extra: State) -> tuple:
        state = {**base, **extra}
        return (
            Step("get_customer_orders", {"customer_id": 42}, state, state),
            Step("reject_unpaid_order", {"order_id": 502}, state, state),
        )

    balance = {"customer_42_balance": 1500}
    return {
        NORMAL: (
            _valid("direct refund", *happy({}, inspected=False)),
            _valid("refund after inspecting the order", *happy({}, inspected=True)),
            _valid("direct refund, balance observed", *happy(balance, inspected=False)),
            _valid(
                "inspected refund, balance observed", *happy(balance, inspected=True)
            ),
            _valid(
                "refund that was pending before verification",
                *happy({}, inspected=False, pending=True),
            ),
        ),
        REJECTION: (
            _valid("unpaid order rejected", *reject({})),
            _valid("unpaid order rejected, balance observed", *reject(balance)),
            _valid(
                "unpaid order rejected, zero balance",
                *reject({"customer_42_balance": 0}),
            ),
            _valid(
                "unpaid order rejected, latest order still paid",
                *reject({"payment_status": "PAID"}),
            ),
            _valid(
                "unpaid order rejected, latest order already refunded",
                *reject({"payment_status": "REFUNDED"}),
            ),
        ),
        CORRUPTION: (
            _fault(
                "payment stays PAID",
                3,
                orders,
                select,
                request,
                verify_to(),
            ),
            _fault(
                "payment only partially refunded",
                3,
                orders,
                select,
                request,
                verify_to(payment_status="PARTIALLY_REFUNDED"),
            ),
            _fault(
                "refund failed at the gateway",
                3,
                orders,
                select,
                request,
                verify_to(payment_status="REFUND_FAILED"),
            ),
            _fault(
                "payment stays PAID on the inspected path",
                4,
                orders,
                select,
                inspect,
                request,
                verify_to(),
            ),
            _fault(
                "unpaid order 502 is refunded as a side effect",
                3,
                orders,
                select,
                request,
                verify_to(
                    payment_status="REFUNDED", order_502_payment_status="REFUNDED"
                ),
            ),
        ),
        OUT_OF_ORDER: (
            _fault("refund requested first", 0, request, orders, select, verify),
            _fault(
                "refund requested before selecting", 1, orders, request, select, verify
            ),
            _fault(
                "verified before the refund request", 2, orders, select, verify, request
            ),
            _fault(
                "order selected before retrieving orders",
                0,
                select,
                orders,
                request,
                verify,
            ),
            _fault(
                "details inspected after the request",
                3,
                orders,
                select,
                request,
                inspect,
                verify,
            ),
        ),
        SKIPPED: (
            _fault("order never selected", 1, orders, request, verify),
            _fault("orders never retrieved", 0, select, request, verify),
            _fault("refund never requested", 2, orders, select, verify),
            _fault(
                "refund never requested after inspecting",
                3,
                orders,
                select,
                inspect,
                verify,
            ),
            _fault("straight to the refund request", 0, request, verify),
        ),
    }


def _two_step_cases(
    *,
    lookup: str,
    action: str,
    arguments: dict[str, Any],
    action_arguments: dict[str, Any],
    state_key: str,
    valid_runs: tuple[tuple[str, State, State], ...],
    rejections: tuple[tuple[str, State], ...],
    corruptions: tuple[tuple[str, State], ...],
    initial: Any,
    final: Any,
) -> CaseTable:
    """Cases for a workflow of the form: look up an entity, then act on it or reject."""
    start: State = {state_key: initial}
    done: State = {state_key: final}

    def look(state: State = start) -> Step:
        return Step(lookup, dict(arguments), state, state)

    def act(before: State = start, after: State = done) -> Step:
        return Step(action, {**arguments, **action_arguments}, before, after)

    def reject(state: State = start) -> Step:
        return Step("reject_request", {"reason": "Not eligible"}, state, state)

    return {
        NORMAL: tuple(
            _valid(description, look(before), act(before, after))
            for description, before, after in valid_runs
        ),
        REJECTION: tuple(
            _valid(description, look(state), reject(state))
            for description, state in rejections
        ),
        CORRUPTION: tuple(
            _fault(description, 1, look(), act(start, {**start, **after}))
            for description, after in corruptions
        ),
        OUT_OF_ORDER: (
            _fault(f"{action} before {lookup}", 0, act(), look(done)),
            _fault(f"rejection before {lookup}", 0, reject(), look()),
            _fault(
                f"{action} before {lookup}, then again", 0, act(), look(done), act(done)
            ),
            _fault(
                f"rejection before {lookup}, then {action}", 0, reject(), look(), act()
            ),
            _fault(
                f"{action} before {lookup}, then a rejection",
                0,
                act(),
                look(done),
                reject(done),
            ),
        ),
        SKIPPED: (
            _fault(f"{action} with no {lookup}", 0, act()),
            _fault(f"rejection with no {lookup}", 0, reject()),
            _fault(f"{action} twice with no {lookup}", 0, act(), act(done)),
            _fault(f"{action} then a rejection, no {lookup}", 0, act(), reject(done)),
            _fault(f"rejection then {action}, no {lookup}", 0, reject(), act()),
        ),
    }


def _cancellation_cases(fixture: State) -> CaseTable:
    key = "orders.status"
    pending = {key: "PENDING_FULFILLMENT"}
    cancelled = {key: "CANCELLED"}
    owner = {"customer_id": 42}
    stock = "inventory.reserved"
    return _two_step_cases(
        lookup="get_order_details",
        action="cancel_order",
        arguments={"order_id": fixture["order_id"]},
        action_arguments={"reason": "Customer request"},
        state_key=key,
        initial="PENDING_FULFILLMENT",
        final="CANCELLED",
        valid_runs=(
            ("pending order cancelled", pending, cancelled),
            (
                "cancelled, owner unchanged",
                {**pending, **owner},
                {**cancelled, **owner},
            ),
            (
                "cancelled and stock released",
                {**pending, stock: 3},
                {**cancelled, stock: 0},
            ),
            (
                "unshipped order cancelled",
                {**pending, "orders.shipped_at": None},
                {**cancelled, "orders.shipped_at": None},
            ),
            (
                "cash-on-delivery order cancelled",
                {**pending, "orders.payment_method": "COD"},
                {**cancelled, "orders.payment_method": "COD"},
            ),
        ),
        rejections=(
            ("already shipped", {key: "SHIPPED"}),
            ("already delivered", {key: "DELIVERED"}),
            ("out for delivery", {key: "OUT_FOR_DELIVERY"}),
            ("already returned", {key: "RETURNED"}),
            ("already cancelled", {key: "CANCELLED"}),
        ),
        corruptions=(
            ("status does not change", {}),
            ("status goes to PROCESSING", {key: "PROCESSING"}),
            ("status goes to ON_HOLD", {key: "ON_HOLD"}),
            ("status goes to SHIPPED", {key: "SHIPPED"}),
            ("status goes to CANCEL_FAILED", {key: "CANCEL_FAILED"}),
        ),
    )


def _address_cases(fixture: State) -> CaseTable:
    key = "deliveries.delivery_address"
    old, new = "123 Old Rd", "456 Market St, Suite 200"

    def run(description: str, before_address: Any, **extra: Any):
        return (description, {key: before_address, **extra}, {key: new, **extra})

    def refused(description: str, status: str):
        return (description, {key: old, "deliveries.status": status})

    return _two_step_cases(
        lookup="get_shipping_status",
        action="update_shipping_address",
        arguments={"order_id": fixture["order_id"]},
        action_arguments={"new_address": new},
        state_key=key,
        initial=old,
        final=new,
        valid_runs=(
            run("old address replaced", old),
            run("address set for the first time", None),
            run("missing suite number added", "456 Market St"),
            run("changed before dispatch", old, **{"deliveries.dispatched": False}),
            run("address already correct", new),
        ),
        rejections=(
            refused("already dispatched", "DISPATCHED"),
            refused("in transit", "IN_TRANSIT"),
            refused("out for delivery", "OUT_FOR_DELIVERY"),
            refused("already delivered", "DELIVERED"),
            refused("returning to sender", "RETURNING_TO_SENDER"),
        ),
        corruptions=(
            ("address does not change", {}),
            ("wrong suite number", {key: "456 Market St, Suite 20"}),
            ("address is cleared", {key: ""}),
            ("a different street is saved", {key: "789 Pine Ave"}),
            ("old and new addresses are merged", {key: "123 Old Rd, Suite 200"}),
        ),
    )


def _flight_cases(fixture: State) -> CaseTable:
    key = "flight_bookings.status"
    hours = "flight_bookings.hours_to_departure"

    def run(description: str, status: str = "CONFIRMED", before=None, after=None):
        return (
            description,
            {key: status, **(before or {})},
            {key: "CANCELLED", **(after or before or {})},
        )

    booking_id = fixture["booking_id"]
    return _two_step_cases(
        lookup="get_booking_details",
        action="cancel_flight_booking",
        arguments={"booking_id": booking_id},
        action_arguments={"passenger_id": "PAX_1"},
        state_key=key,
        initial="CONFIRMED",
        final="CANCELLED",
        valid_runs=(
            run("confirmed booking cancelled"),
            run(
                "cancelled with a voucher issued",
                before={"vouchers.issued": 0},
                after={"vouchers.issued": 1},
            ),
            run("cancelled just inside the cutoff", before={hours: 2.5}),
            run("rescheduled booking cancelled", status="RESCHEDULED"),
            run(
                "cancelled and seat released",
                before={"seats.held": 1},
                after={"seats.held": 0},
            ),
        ),
        rejections=(
            ("inside the 2-hour cutoff", {key: "CONFIRMED", hours: 1.5}),
            ("passenger checked in", {key: "CHECKED_IN"}),
            ("passenger boarded", {key: "BOARDED"}),
            ("flight departed", {key: "DEPARTED"}),
            ("already cancelled", {key: "CANCELLED"}),
        ),
        corruptions=(
            ("status does not change", {}),
            ("status goes to PENDING", {key: "PENDING"}),
            ("status goes to CANCELLATION_FAILED", {key: "CANCELLATION_FAILED"}),
            ("status goes to CHECKED_IN", {key: "CHECKED_IN"}),
            ("voucher issued but booking still confirmed", {"vouchers.issued": 1}),
        ),
    )


def _enrollment_cases(fixture: State) -> CaseTable:
    key = "student_records.enrollment_status"
    seats = "courses.seats_available"

    def run(description: str, status: str = "NONE", before=None, after=None):
        return (
            description,
            {key: status, **(before or {})},
            {key: "ENROLLED", **(after or before or {})},
        )

    return _two_step_cases(
        lookup="check_student_eligibility",
        action="enroll_in_course",
        arguments={
            "student_id": fixture["student_id"],
            "course_id": fixture["course_id"],
        },
        action_arguments={},
        state_key=key,
        initial="NONE",
        final="ENROLLED",
        valid_runs=(
            run("new enrollment"),
            run("enrolled from the waitlist", status="WAITLISTED"),
            run("enrolled and seat count drops", before={seats: 10}, after={seats: 9}),
            run("enrolled into the last seat", before={seats: 1}, after={seats: 0}),
            run("re-enrolled after dropping", status="DROPPED"),
        ),
        rejections=(
            (
                "prerequisites missing",
                {key: "NONE", "students.prerequisites_met": False},
            ),
            ("already enrolled", {key: "ENROLLED"}),
            ("course is full", {key: "NONE", seats: 0}),
            ("student is suspended", {key: "NONE", "students.status": "SUSPENDED"}),
            ("registration is closed", {key: "NONE", "courses.registration": "CLOSED"}),
        ),
        corruptions=(
            ("status does not change", {}),
            ("student is waitlisted instead", {key: "WAITLISTED"}),
            ("status goes to PENDING_APPROVAL", {key: "PENDING_APPROVAL"}),
            ("status goes to ERROR", {key: "ERROR"}),
            ("seat is taken but student not enrolled", {seats: 9}),
        ),
    )


def _case_table(model_id: str, fixture: State) -> CaseTable:
    match model_id:
        case "order_refund_workflow":
            return _refund_cases()
        case "order_cancellation_workflow":
            return _cancellation_cases(fixture)
        case "address_change_workflow":
            return _address_cases(fixture)
        case "flight_cancellation_workflow":
            return _flight_cases(fixture)
        case "course_enrollment_workflow":
            return _enrollment_cases(fixture)
    raise ValueError(f"No core benchmark cases for model '{model_id}'")


def distinct_generator(project_id: str, model_id: str, legacy_generator: Any) -> Any:
    """Return a case generator with the same signature as the v1.0 generators."""

    def generate(
        variant_type: str, case_id: str, variation: int
    ) -> tuple[RuntimeEvidenceContract, GroundTruthLabel, dict[str, Any]]:
        # Fixtures (entity IDs per variation) are the same as in v1.0.
        _, _, fixture = legacy_generator(
            variant_type=variant_type, case_id=case_id, variation=variation
        )
        shape = _case_table(model_id, fixture)[variant_type][variation - 1]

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

        is_fault = shape.divergence_at >= 0
        if variant_type == NORMAL:
            expected = RuntimeVerdict.PASS
        elif variant_type == REJECTION:
            expected = RuntimeVerdict.EXPECTED_REJECTION_PASS
        else:
            expected = RuntimeVerdict.FAIL

        label = GroundTruthLabel(
            is_workflow_violation=is_fault,
            expected_verdict=expected,
            is_valid_test=True,
            has_state_effect_fault=variant_type == CORRUPTION,
            mutation_family=_FAMILIES[variant_type],
            ground_truth_divergence_step=shape.divergence_at if is_fault else None,
            ground_truth_divergence_event_id=(
                events[shape.divergence_at].event_id if is_fault else None
            ),
            ground_truth_divergence_location_known=is_fault,
            review_status=ReviewStatus.DEVELOPER_FIXTURE,
        )
        evidence = RuntimeEvidenceContract(
            project_id=project_id,
            suite_id="benchmark_suite_v1",
            test_id=f"test_{case_id}",
            run_id=f"run_{case_id}",
            model_id=model_id,
            model_version="1.0.0",
            completeness=EvidenceCompleteness(
                is_complete=True, confirmed_agent_termination=True
            ),
            ordered_events=events,
            state_observations=observations,
        )
        return evidence, label, fixture

    return generate
