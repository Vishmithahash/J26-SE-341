/** Human-readable form of a VariableUpdate from an EFSM transition's `actions`. */
export function describeVariableUpdate(action) {
  const target = action.target_var;
  const ref = action.source_ref;
  const value = ref
    ? [ref.scope, ref.path].filter(Boolean).join('.')
    : JSON.stringify(action.literal_value ?? null);

  switch (action.op || 'SET') {
    case 'SET':
      return `${target} = ${value}`;
    case 'INCREMENT':
      return `${target} += ${value}`;
    case 'APPEND':
      return `append ${value} to ${target}`;
    case 'DELETE':
      return `delete ${target}`;
    default:
      return `${action.op} ${target}`;
  }
}
