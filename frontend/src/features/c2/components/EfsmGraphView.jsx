import React, { useMemo, useState } from 'react';
import { ZoomIn, ZoomOut, Maximize2, X } from 'lucide-react';
import { PredicateViewer } from './PredicateViewer';
import { buildGraphLayout, NODE_WIDTH, NODE_HEIGHT } from '../utils/efsmGraphLayout';

const KIND_STYLES = {
  initial: {
    label: 'Initial',
    box: 'fill-indigo-50 stroke-indigo-500 dark:fill-indigo-950 dark:stroke-indigo-400',
    dot: 'bg-indigo-500',
  },
  intermediate: {
    label: 'Intermediate',
    box: 'fill-slate-50 stroke-slate-400 dark:fill-slate-900 dark:stroke-slate-500',
    dot: 'bg-slate-400',
  },
  accepting: {
    label: 'Accepting',
    box: 'fill-emerald-50 stroke-emerald-500 dark:fill-emerald-950 dark:stroke-emerald-400',
    dot: 'bg-emerald-500',
  },
  rejection: {
    label: 'Rejection',
    box: 'fill-rose-50 stroke-rose-500 dark:fill-rose-950 dark:stroke-rose-400',
    dot: 'bg-rose-500',
  },
};

const ZOOM_LEVELS = [0.5, 0.65, 0.8, 1, 1.25, 1.5];
const MAX_LABEL_LINES = 3;

const truncate = (text, max) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);

const activateOnKey = (handler) => (event) => {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    handler();
  }
};

function edgeLabelLines(edge) {
  if (edge.triggers.length <= MAX_LABEL_LINES) return edge.triggers;
  const shown = edge.triggers.slice(0, MAX_LABEL_LINES - 1);
  return [...shown, `+${edge.triggers.length - shown.length} more`];
}

function describeUpdate(action) {
  if (action.source_ref) return `${action.target_var} ← ${action.source_ref.scope}.${action.source_ref.path}`;
  if (action.literal_value !== undefined && action.literal_value !== null) {
    return `${action.target_var} ← ${JSON.stringify(action.literal_value)}`;
  }
  return `${action.op || 'UPDATE'} ${action.target_var}`;
}

const TransitionCard = ({ transition }) => (
  <div className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#131A26] space-y-2">
    <div className="flex items-center gap-2 flex-wrap">
      <span className="px-2 py-0.5 rounded font-mono text-[11px] bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800">
        {transition.trigger_event}
      </span>
      <code className="text-[10px] text-slate-400 break-all">{transition.id}</code>
    </div>
    {transition.description && (
      <p className="text-[11px] text-slate-600 dark:text-slate-400">{transition.description}</p>
    )}
    <div className="space-y-1">
      <div className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Guard</div>
      <PredicateViewer predicate={transition.guard} label={`Guard (${transition.id})`} />
    </div>
    {transition.actions?.length > 0 && (
      <div className="space-y-1">
        <div className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Variable updates</div>
        {transition.actions.map((action, i) => (
          <code key={i} className="block text-[11px] text-slate-700 dark:text-slate-300">
            {describeUpdate(action)}
          </code>
        ))}
      </div>
    )}
    {transition.expected_effects?.length > 0 && (
      <div className="space-y-1">
        <div className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Expected state effects</div>
        {transition.expected_effects.map((effect, i) => (
          <PredicateViewer key={i} predicate={effect} label={`Effect #${i + 1}`} showBadge={false} />
        ))}
      </div>
    )}
    {transition.deferred_effects?.length > 0 && (
      <div className="space-y-1">
        <div className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Deferred effects</div>
        {transition.deferred_effects.map((effect, i) => (
          <div key={i} className="text-[11px]">
            <span className="text-slate-500">Checked at {effect.checkpoint_state_id}: </span>
            <PredicateViewer predicate={effect.predicate} label={`Deferred #${i + 1}`} showBadge={false} />
          </div>
        ))}
      </div>
    )}
  </div>
);

export const EfsmGraphView = ({ definition, version }) => {
  const layout = useMemo(() => buildGraphLayout(definition), [definition]);
  const [zoomIndex, setZoomIndex] = useState(null);
  const [selection, setSelection] = useState(null);

  if (layout.nodes.length === 0) {
    return <p className="text-xs text-slate-400 italic">This model version has no states to draw.</p>;
  }

  const zoom = zoomIndex === null ? null : ZOOM_LEVELS[zoomIndex];
  const stepZoom = (delta) =>
    setZoomIndex((current) => Math.min(ZOOM_LEVELS.length - 1, Math.max(0, (current ?? 3) + delta)));

  const selectedNode = selection?.type === 'state' ? layout.nodes.find((n) => n.id === selection.key) : null;
  const selectedEdge = selection?.type === 'edge' ? layout.edges.find((e) => e.key === selection.key) : null;
  const toggle = (type, key) =>
    setSelection((current) => (current?.type === type && current.key === key ? null : { type, key }));

  const isEdgeActive = (edge) =>
    selectedEdge ? selectedEdge.key === edge.key : selectedNode ? edge.from === selectedNode.id || edge.to === selectedNode.id : true;

  const zoomButton =
    'p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors';

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div className="flex items-center gap-4 flex-wrap text-[11px] text-slate-500 dark:text-slate-400">
          {Object.entries(KIND_STYLES).map(([kind, style]) => (
            <span key={kind} className="flex items-center gap-1.5">
              <span className={`w-2.5 h-2.5 rounded-full ${style.dot}`} />
              {style.label}
            </span>
          ))}
          <span>Dashed arrow = guarded transition</span>
          <span>↻ = transitions that stay in the same state</span>
        </div>
        <div className="flex items-center gap-1.5">
          {version && <span className="text-[11px] font-mono text-slate-500 mr-1">v{version}</span>}
          <button type="button" className={zoomButton} onClick={() => stepZoom(-1)} aria-label="Zoom out" title="Zoom out">
            <ZoomOut className="w-3.5 h-3.5" />
          </button>
          <button type="button" className={zoomButton} onClick={() => stepZoom(1)} aria-label="Zoom in" title="Zoom in">
            <ZoomIn className="w-3.5 h-3.5" />
          </button>
          <button type="button" className={zoomButton} onClick={() => setZoomIndex(null)} aria-label="Fit to width" title="Fit to width">
            <Maximize2 className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <div className="overflow-auto rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-950/40 max-h-[640px]">
        <svg
          viewBox={`0 0 ${layout.width} ${layout.height}`}
          style={
            zoom === null
              ? { width: '100%', maxWidth: layout.width, height: 'auto' }
              : { width: layout.width * zoom, height: layout.height * zoom, maxWidth: 'none' }
          }
          className="block mx-auto"
          role="group"
          aria-label="State machine graph"
        >
          <defs>
            <marker id="efsm-arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="9" markerHeight="9" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" className="fill-slate-400 dark:fill-slate-500" />
            </marker>
          </defs>

          {layout.edges.map((edge) => (
            <path
              key={`path-${edge.key}`}
              d={edge.path}
              fill="none"
              strokeWidth={selectedEdge?.key === edge.key ? 2.5 : 1.5}
              strokeDasharray={edge.guarded ? '6 4' : undefined}
              markerEnd="url(#efsm-arrow)"
              opacity={isEdgeActive(edge) ? 1 : 0.15}
              className={selectedEdge?.key === edge.key ? 'stroke-indigo-500' : 'stroke-slate-400 dark:stroke-slate-500'}
            />
          ))}

          {layout.nodes.map((node) => {
            const select = () => toggle('state', node.id);
            const loops = node.selfLoops.length;
            return (
              <g
                key={node.id}
                role="button"
                tabIndex={0}
                aria-label={`State ${node.name}, ${KIND_STYLES[node.kind].label}`}
                onClick={select}
                onKeyDown={activateOnKey(select)}
                className="cursor-pointer"
              >
                <title>{node.description || node.name}</title>
                <rect
                  x={node.x}
                  y={node.y}
                  width={NODE_WIDTH}
                  height={NODE_HEIGHT}
                  rx={14}
                  strokeWidth={selectedNode?.id === node.id ? 3 : 1.5}
                  strokeDasharray={node.reachable ? undefined : '4 3'}
                  className={KIND_STYLES[node.kind].box}
                />
                {(node.kind === 'accepting' || node.kind === 'rejection') && (
                  <rect
                    x={node.x + 4}
                    y={node.y + 4}
                    width={NODE_WIDTH - 8}
                    height={NODE_HEIGHT - 8}
                    rx={11}
                    fill="none"
                    strokeWidth={1}
                    className={KIND_STYLES[node.kind].box.replace(/(^|\s)(dark:)?fill-\S+/g, '')}
                  />
                )}
                <text x={node.x + NODE_WIDTH / 2} y={node.y + 29} textAnchor="middle" fontSize={12} fontWeight={600} className="fill-slate-900 dark:fill-slate-100">
                  {truncate(node.name, 30)}
                </text>
                <text x={node.x + NODE_WIDTH / 2} y={node.y + 47} textAnchor="middle" fontSize={9.5} fontFamily="ui-monospace, monospace" className="fill-slate-500 dark:fill-slate-400">
                  {truncate(node.id, 32)}
                </text>
                {loops > 0 && (
                  <g>
                    <rect x={node.x + NODE_WIDTH - 40} y={node.y - 11} width={46} height={22} rx={11} className="fill-white stroke-slate-300 dark:fill-slate-800 dark:stroke-slate-600" />
                    <text x={node.x + NODE_WIDTH - 17} y={node.y + 4} textAnchor="middle" fontSize={11} fontWeight={600} className="fill-slate-600 dark:fill-slate-300">
                      ↻ {loops}
                    </text>
                  </g>
                )}
              </g>
            );
          })}

          {layout.edges.map((edge) => {
            const select = () => toggle('edge', edge.key);
            const lines = edgeLabelLines(edge);
            const text = lines.map((line) => truncate(line, 28));
            const width = Math.max(...text.map((line) => line.length)) * 6.1 + 18;
            const height = lines.length * 14 + 10;
            return (
              <g
                key={`label-${edge.key}`}
                role="button"
                tabIndex={0}
                aria-label={`Transition from ${edge.from} to ${edge.to} on ${edge.triggers.join(', ')}`}
                onClick={select}
                onKeyDown={activateOnKey(select)}
                opacity={isEdgeActive(edge) ? 1 : 0.15}
                className="cursor-pointer"
              >
                <title>{edge.triggers.join('\n')}</title>
                <rect
                  x={edge.label.x - width / 2}
                  y={edge.label.y - height / 2}
                  width={width}
                  height={height}
                  rx={9}
                  className={
                    selectedEdge?.key === edge.key
                      ? 'fill-indigo-50 stroke-indigo-500 dark:fill-indigo-950'
                      : 'fill-white stroke-slate-200 dark:fill-slate-900 dark:stroke-slate-700'
                  }
                />
                {text.map((line, i) => (
                  <text
                    key={i}
                    x={edge.label.x}
                    y={edge.label.y - height / 2 + 16 + i * 14}
                    textAnchor="middle"
                    fontSize={10}
                    fontFamily="ui-monospace, monospace"
                    className="fill-indigo-700 dark:fill-indigo-300"
                  >
                    {line}
                  </text>
                ))}
              </g>
            );
          })}
        </svg>
      </div>

      {selectedNode || selectedEdge ? (
        <div className="p-4 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/40 space-y-3" aria-live="polite">
          <div className="flex items-start justify-between gap-3">
            {selectedNode ? (
              <div>
                <div className="text-xs font-semibold text-slate-900 dark:text-white">
                  {selectedNode.name}
                  <span className="ml-2 font-normal text-slate-500">{KIND_STYLES[selectedNode.kind].label} state</span>
                </div>
                <code className="text-[11px] text-slate-500">{selectedNode.id}</code>
                {selectedNode.description && (
                  <p className="text-[11px] text-slate-600 dark:text-slate-400 mt-1">{selectedNode.description}</p>
                )}
                {!selectedNode.reachable && (
                  <p className="text-[11px] text-amber-700 dark:text-amber-400 mt-1">This state cannot be reached from the initial state.</p>
                )}
              </div>
            ) : (
              <div className="text-xs font-semibold text-slate-900 dark:text-white font-mono">
                {selectedEdge.from} → {selectedEdge.to}
                <span className="ml-2 font-sans font-normal text-slate-500">
                  {selectedEdge.transitions.length} transition{selectedEdge.transitions.length === 1 ? '' : 's'}
                </span>
              </div>
            )}
            <button type="button" className={zoomButton} onClick={() => setSelection(null)} aria-label="Close details">
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
          {selectedNode && selectedNode.selfLoops.length > 0 && (
            <div className="text-[11px] font-semibold text-slate-700 dark:text-slate-300">
              Transitions that stay in this state ({selectedNode.selfLoops.length})
            </div>
          )}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 max-h-96 overflow-y-auto">
            {(selectedNode ? selectedNode.selfLoops : selectedEdge.transitions).map((t) => (
              <TransitionCard key={t.id} transition={t} />
            ))}
          </div>
        </div>
      ) : (
        <p className="text-[11px] text-slate-400 text-center">
          Click a state or a transition label to see its guards and expected effects.
        </p>
      )}
    </div>
  );
};
