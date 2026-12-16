import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { buildGraphLayout } from '../utils/efsmGraphLayout.js';
import { describeVariableUpdate } from '../utils/describeVariableUpdate.js';

const state = (id) => ({ id, name: id });
const move = (id, from, to, trigger = id, extra = {}) => ({
  id,
  source_state: from,
  target_state: to,
  trigger_event: trigger,
  ...extra,
});

const flight = {
  initial_state_id: 'INIT',
  accepting_state_ids: ['CANCELLED'],
  rejection_state_ids: ['REJECTED'],
  states: ['INIT', 'INSPECTED', 'CANCELLED', 'REJECTED'].map(state),
  transitions: [
    move('T1', 'INIT', 'INSPECTED', 'get_booking'),
    move('T2', 'INSPECTED', 'CANCELLED', 'cancel_booking', { guard: { type: 'comparison' } }),
    move('T3', 'INSPECTED', 'REJECTED', 'reject_request'),
  ],
};

const byId = (layout) => Object.fromEntries(layout.nodes.map((n) => [n.id, n]));

describe('Component 2: EFSM state graph layout', () => {
  it('handles a missing or empty definition', () => {
    for (const input of [null, undefined, {}, { states: [] }]) {
      assert.deepEqual(buildGraphLayout(input), { nodes: [], edges: [], width: 0, height: 0 });
    }
  });

  it('places states left to right in workflow order', () => {
    const nodes = byId(buildGraphLayout(flight));
    assert.ok(nodes.INIT.x < nodes.INSPECTED.x);
    assert.ok(nodes.INSPECTED.x < nodes.CANCELLED.x);
    assert.equal(nodes.CANCELLED.x, nodes.REJECTED.x);
    assert.notEqual(nodes.CANCELLED.y, nodes.REJECTED.y);
  });

  it('classifies initial, intermediate, accepting and rejection states', () => {
    const nodes = byId(buildGraphLayout(flight));
    assert.equal(nodes.INIT.kind, 'initial');
    assert.equal(nodes.INSPECTED.kind, 'intermediate');
    assert.equal(nodes.CANCELLED.kind, 'accepting');
    assert.equal(nodes.REJECTED.kind, 'rejection');
  });

  it('marks an edge as guarded only when one of its transitions has a guard', () => {
    const edges = buildGraphLayout(flight).edges;
    assert.equal(edges.find((e) => e.to === 'CANCELLED').guarded, true);
    assert.equal(edges.find((e) => e.to === 'REJECTED').guarded, false);
  });

  it('collapses self-loops into their state instead of drawing edges', () => {
    const layout = buildGraphLayout({
      ...flight,
      transitions: [...flight.transitions, move('R1', 'INSPECTED', 'INSPECTED'), move('R2', 'INSPECTED', 'INSPECTED')],
    });
    assert.equal(layout.edges.length, 3);
    assert.equal(byId(layout).INSPECTED.selfLoops.length, 2);
  });

  it('groups parallel transitions between the same two states into one edge', () => {
    const layout = buildGraphLayout({
      ...flight,
      transitions: [...flight.transitions, move('T4', 'INIT', 'INSPECTED', 'list_bookings')],
    });
    const edge = layout.edges.find((e) => e.key === 'INIT->INSPECTED');
    assert.equal(edge.transitions.length, 2);
    assert.deepEqual(edge.triggers, ['get_booking', 'list_bookings']);
  });

  it('terminates on cycles and routes the closing edge below the graph', () => {
    const layout = buildGraphLayout({
      initial_state_id: 'A',
      states: ['A', 'B', 'C'].map(state),
      transitions: [move('ab', 'A', 'B'), move('bc', 'B', 'C'), move('ca', 'C', 'A')],
    });
    assert.equal(layout.edges.find((e) => e.key === 'C->A').route, 'below');
  });

  it('routes an edge that skips a column above the states', () => {
    const layout = buildGraphLayout({
      initial_state_id: 'A',
      states: ['A', 'B', 'C'].map(state),
      transitions: [move('ab', 'A', 'B'), move('bc', 'B', 'C'), move('ac', 'A', 'C')],
    });
    const skip = layout.edges.find((e) => e.key === 'A->C');
    assert.equal(skip.route, 'above');
    assert.ok(skip.label.y < byId(layout).B.y);
  });

  it('flags states that cannot be reached from the initial state', () => {
    const layout = buildGraphLayout({ ...flight, states: [...flight.states, state('ORPHAN')] });
    assert.equal(byId(layout).ORPHAN.reachable, false);
    assert.equal(byId(layout).CANCELLED.reachable, true);
  });

  it('ignores transitions that point at a state the model does not declare', () => {
    const layout = buildGraphLayout({ ...flight, transitions: [...flight.transitions, move('bad', 'INIT', 'NOWHERE')] });
    assert.equal(layout.edges.length, 3);
  });

  it('keeps every state and label inside the drawing area', () => {
    const layout = buildGraphLayout({
      initial_state_id: 'A',
      states: ['A', 'B', 'C', 'D'].map(state),
      transitions: [
        move('ab', 'A', 'B'), move('bc', 'B', 'C'), move('cd', 'C', 'D'),
        move('ac', 'A', 'C'), move('ad', 'A', 'D'), move('da', 'D', 'A'),
      ],
    });
    for (const n of layout.nodes) assert.ok(n.y > 0 && n.y < layout.height);
    for (const e of layout.edges) assert.ok(e.label.y > 0 && e.label.y < layout.height);
  });
});

describe('Component 2: variable update labels', () => {
  const ref = { scope: 'event', path: 'arguments.booking_id' };
  const cases = [
    ['SET from a field', { target_var: 'booking', op: 'SET', source_ref: ref }, 'booking = event.arguments.booking_id'],
    ['SET from a literal', { target_var: 'status', op: 'SET', literal_value: 'OPEN' }, 'status = "OPEN"'],
    ['SET to null', { target_var: 'status', op: 'SET', literal_value: null }, 'status = null'],
    ['SET to false', { target_var: 'paid', op: 'SET', literal_value: false }, 'paid = false'],
    ['missing op defaults to SET', { target_var: 'n', literal_value: 0 }, 'n = 0'],
    ['INCREMENT', { target_var: 'attempts', op: 'INCREMENT', literal_value: 1 }, 'attempts += 1'],
    ['APPEND', { target_var: 'seen', op: 'APPEND', source_ref: ref }, 'append event.arguments.booking_id to seen'],
    ['DELETE', { target_var: 'temp', op: 'DELETE' }, 'delete temp'],
  ];

  for (const [name, action, expected] of cases) {
    it(name, () => assert.equal(describeVariableUpdate(action), expected));
  }
});
