/**
 * Turns the "Describe it in English" form into the WorkflowInputContract the backend builder expects.
 */
export const parseRules = (text) =>
  (text || '')
    .split('\n')
    .map((line) => line.replace(/^\s*(?:[-*•]|\d+[.)])\s*/, '').trim())
    .filter(Boolean);

export const workflowIdFromName = (name, now = Date.now()) => {
  const slug = (name || '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 48);
  return `${slug || 'workflow'}_${now.toString(36)}`;
};

export const buildEnglishWorkflowInput = ({
  projectId,
  name,
  task,
  rulesText,
  fixtureId,
  inputs,
  now = Date.now(),
}) => {
  const fixture = inputs.fixtures.find((f) => f.fixture_id === fixtureId);
  return {
    schema_version: '2026.1',
    project_id: projectId,
    domain: inputs.domain || 'ecommerce',
    workflow_id: workflowIdFromName(name, now),
    name: name.trim(),
    version: '1.0.0',
    task: task.trim(),
    business_rules: parseRules(rulesText).map((description, i) => ({
      rule_id: `RULE_${i + 1}`,
      name: `Rule ${i + 1}`,
      description,
      category: 'eligibility',
      priority: 1,
    })),
    tool_specifications: inputs.tool_specifications,
    observable_state_mappings: inputs.observable_state_mappings,
    synthetic_fixture: {
      fixture_id: fixtureId,
      description: fixture ? fixture.description : '',
      initial_entities: {},
      protected_state: {},
    },
    assumptions: [],
  };
};
