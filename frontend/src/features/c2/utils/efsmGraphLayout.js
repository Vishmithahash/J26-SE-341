/**
 * Pure layout for drawing an EFSM model definition as a left-to-right state graph.
 * No React or DOM here, so it can be unit tested with node:test.
 */

export const NODE_WIDTH = 208;
export const NODE_HEIGHT = 68;
const COLUMN_GAP = 230;
const ROW_GAP = 76;
const PADDING = 48;
const ARC_STEP = 64;

function stateKind(state, definition) {
  if (state.id === definition.initial_state_id) return 'initial';
  if ((definition.accepting_state_ids || []).includes(state.id)) return 'accepting';
  if ((definition.rejection_state_ids || []).includes(state.id)) return 'rejection';
  return 'intermediate';
}

/** Rank states left to right: longest path from the initial state, ignoring cycle-closing edges. */
function rankStates(ids, initialId, successors) {
  const status = new Map();
  const postOrder = [];
  const backEdges = new Set();

  const visit = (id) => {
    status.set(id, 'open');
    for (const next of successors.get(id) || []) {
      if (status.get(next) === 'open') backEdges.add(`${id}\u0000${next}`);
      else if (!status.has(next)) visit(next);
    }
    status.set(id, 'done');
    postOrder.push(id);
  };

  if (ids.includes(initialId)) visit(initialId);
  const reachable = new Set(status.keys());
  for (const id of ids) if (!status.has(id)) visit(id);

  const rank = new Map(ids.map((id) => [id, 0]));
  for (const id of [...postOrder].reverse()) {
    for (const next of successors.get(id) || []) {
      if (backEdges.has(`${id}\u0000${next}`)) continue;
      rank.set(next, Math.max(rank.get(next), rank.get(id) + 1));
    }
  }
  return { rank, reachable };
}

function bezierPoint(p0, p1, p2, p3, t) {
  const u = 1 - t;
  return {
    x: u * u * u * p0.x + 3 * u * u * t * p1.x + 3 * u * t * t * p2.x + t * t * t * p3.x,
    y: u * u * u * p0.y + 3 * u * u * t * p1.y + 3 * u * t * t * p2.y + t * t * t * p3.y,
  };
}

export function buildGraphLayout(definition) {
  const def = definition || {};
  const states = def.states || [];
  const transitions = def.transitions || [];
  if (states.length === 0) return { nodes: [], edges: [], width: 0, height: 0 };

  const ids = states.map((s) => s.id);
  const known = new Set(ids);
  const selfLoops = new Map(ids.map((id) => [id, []]));
  const grouped = new Map();
  const successors = new Map(ids.map((id) => [id, []]));

  for (const t of transitions) {
    if (!known.has(t.source_state) || !known.has(t.target_state)) continue;
    if (t.source_state === t.target_state) {
      selfLoops.get(t.source_state).push(t);
      continue;
    }
    const key = `${t.source_state}\u0000${t.target_state}`;
    if (!grouped.has(key)) {
      grouped.set(key, []);
      successors.get(t.source_state).push(t.target_state);
    }
    grouped.get(key).push(t);
  }

  const { rank, reachable } = rankStates(ids, def.initial_state_id, successors);

  const columns = [];
  for (const id of ids) {
    const r = rank.get(id);
    (columns[r] ||= []).push(id);
  }
  const tallest = Math.max(...columns.map((c) => (c ? c.length : 0)));
  const bodyHeight = tallest * NODE_HEIGHT + (tallest - 1) * ROW_GAP;

  const position = new Map();
  columns.forEach((column, r) => {
    if (!column) return;
    const columnHeight = column.length * NODE_HEIGHT + (column.length - 1) * ROW_GAP;
    column.forEach((id, row) => {
      position.set(id, {
        x: PADDING + r * (NODE_WIDTH + COLUMN_GAP),
        y: (bodyHeight - columnHeight) / 2 + row * (NODE_HEIGHT + ROW_GAP),
      });
    });
  });

  // Edges between neighbouring columns go straight across. Longer ones arc above the
  // nodes and backward ones arc below, each in its own lane so they do not overlap.
  const entries = [...grouped.entries()].map(([key, list]) => {
    const [from, to] = key.split('\u0000');
    const span = rank.get(to) - rank.get(from);
    return { from, to, list, span, route: span === 1 ? 'direct' : span > 1 ? 'above' : 'below' };
  });
  const lanes = { above: 0, below: 0 };
  entries
    .filter((e) => e.route !== 'direct')
    .sort((a, b) => Math.abs(a.span) - Math.abs(b.span))
    .forEach((e) => {
      lanes[e.route] += 1;
      e.lane = lanes[e.route];
    });

  const edges = entries.map((e) => {
    const a = position.get(e.from);
    const b = position.get(e.to);
    let p0, p1, p2, p3;
    if (e.route === 'direct') {
      p0 = { x: a.x + NODE_WIDTH, y: a.y + NODE_HEIGHT / 2 };
      p3 = { x: b.x, y: b.y + NODE_HEIGHT / 2 };
      const bend = (p3.x - p0.x) * 0.4;
      p1 = { x: p0.x + bend, y: p0.y };
      p2 = { x: p3.x - bend, y: p3.y };
    } else {
      const up = e.route === 'above';
      p0 = { x: a.x + NODE_WIDTH * 0.7, y: up ? a.y : a.y + NODE_HEIGHT };
      p3 = { x: b.x + NODE_WIDTH * 0.3, y: up ? b.y : b.y + NODE_HEIGHT };
      const edgeY = up
        ? Math.min(0, p0.y, p3.y) - e.lane * ARC_STEP
        : Math.max(bodyHeight, p0.y, p3.y) + e.lane * ARC_STEP;
      // A cubic reaches 3/4 of the way to its control points.
      const controlY = (edgeY - (p0.y + p3.y) / 8) / 0.75;
      p1 = { x: p0.x, y: controlY };
      p2 = { x: p3.x, y: controlY };
    }
    const mid = bezierPoint(p0, p1, p2, p3, 0.5);
    const triggers = [...new Set(e.list.map((t) => t.trigger_event))];
    return {
      key: `${e.from}->${e.to}`,
      from: e.from,
      to: e.to,
      route: e.route,
      transitions: e.list,
      triggers,
      guarded: e.list.some((t) => t.guard),
      points: [p0, p1, p2, p3],
      label: mid,
    };
  });

  const nodes = states.map((s) => ({
    id: s.id,
    name: s.name || s.id,
    description: s.description || '',
    kind: stateKind(s, def),
    reachable: reachable.has(s.id),
    selfLoops: selfLoops.get(s.id),
    ...position.get(s.id),
  }));

  // Shift everything so the arcs and labels sit inside the viewBox.
  let minY = 0;
  let maxY = bodyHeight;
  for (const edge of edges) {
    minY = Math.min(minY, edge.label.y - 34);
    maxY = Math.max(maxY, edge.label.y + 34);
  }
  const dy = PADDING - minY;
  for (const node of nodes) node.y += dy;
  for (const edge of edges) {
    edge.points = edge.points.map((p) => ({ x: p.x, y: p.y + dy }));
    edge.label = { x: edge.label.x, y: edge.label.y + dy };
    const [p0, p1, p2, p3] = edge.points;
    edge.path = `M ${p0.x} ${p0.y} C ${p1.x} ${p1.y}, ${p2.x} ${p2.y}, ${p3.x} ${p3.y}`;
  }

  return {
    nodes,
    edges,
    width: PADDING * 2 + columns.length * NODE_WIDTH + (columns.length - 1) * COLUMN_GAP,
    height: maxY - minY + PADDING * 2,
  };
}
