import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  buildEnglishWorkflowInput,
  parseRules,
  workflowIdFromName,
} from '../utils/englishWorkflowInput.js';

const inputs = {
  tool_specifications: [{ tool_name: 'refund_order', has_side_effects: true }],
  observable_state_mappings: [{ entity_type: 'refunds', observable_fields: ['count'] }],
  fixtures: [{ fixture_id: 'CANCELLED_PAID_ORDER_FIXTURE', description: 'Cancelled, paid.' }],
};

describe('C2 describe-it-in-English model builder', () => {
  it('reads one rule per line and drops bullets, numbering and blank lines', () => {
    assert.deepEqual(
      parseRules('1. Only refund if cancelled.\n\n- Never refund twice.\n   Refund the full amount.'),
      ['Only refund if cancelled.', 'Never refund twice.', 'Refund the full amount.']
    );
  });

  it('makes a safe, unique workflow id from the name', () => {
    assert.match(workflowIdFromName('Refund a cancelled order!', 1000), /^refund_a_cancelled_order_[a-z0-9]+$/);
    assert.notEqual(workflowIdFromName('Same', 1000), workflowIdFromName('Same', 2000));
    assert.match(workflowIdFromName('!!!', 1000), /^workflow_/);
  });

  it('sends the tools and state fields read from NexaCart without changing them', () => {
    const payload = buildEnglishWorkflowInput({
      projectId: 'p1',
      name: ' Refund ',
      task: ' Refund my order. ',
      rulesText: 'Only refund if cancelled.\nNever refund twice.',
      fixtureId: 'CANCELLED_PAID_ORDER_FIXTURE',
      inputs,
    });
    assert.equal(payload.name, 'Refund');
    assert.equal(payload.task, 'Refund my order.');
    assert.deepEqual(payload.business_rules.map((r) => r.rule_id), ['RULE_1', 'RULE_2']);
    assert.equal(payload.tool_specifications, inputs.tool_specifications);
    assert.equal(payload.observable_state_mappings, inputs.observable_state_mappings);
    assert.equal(payload.synthetic_fixture.fixture_id, 'CANCELLED_PAID_ORDER_FIXTURE');
    assert.equal(payload.synthetic_fixture.description, 'Cancelled, paid.');
  });

  it('is the first tab of the preparation form and uses the llm build mode', () => {
    const form = readFileSync(new URL('../components/ModelPreparationForm.jsx', import.meta.url), 'utf8');
    const english = readFileSync(new URL('../components/EnglishRulesModelForm.jsx', import.meta.url), 'utf8');
    const api = readFileSync(new URL('../api/c2Api.js', import.meta.url), 'utf8');
    assert.match(form, /useState\('english'\)/);
    assert.match(form, /Describe it in English/);
    assert.match(english, /onBuildCandidate\(payload, true, 'llm'\)/);
    assert.match(api, /live\/nexacart\/builder-inputs/);
  });
});
