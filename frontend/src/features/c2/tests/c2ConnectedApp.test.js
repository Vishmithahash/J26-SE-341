import { describe, it, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

import { projectsApi } from '../../../services/projects.js';
import { buildEnglishWorkflowInput } from '../utils/englishWorkflowInput.js';
import { PROVENANCE_CONFIG } from '../constants/resultsConfig.js';

const source = (path) => fs.readFileSync(new URL(path, import.meta.url), 'utf8');

describe('Component 2: testing an app other than NexaCart', () => {
  let captured;
  let originalFetch;

  beforeEach(() => {
    captured = [];
    originalFetch = globalThis.fetch;
    globalThis.sessionStorage = {
      getItem: () => 'token',
      setItem: () => {},
      removeItem: () => {},
    };
    globalThis.fetch = async (url, options) => {
      captured.push({ url, options });
      return {
        ok: true,
        status: 200,
        headers: new Map([['content-type', 'application/json']]),
        json: async () => ({ configured: true }),
        text: async () => '{"configured":true}',
      };
    };
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    delete globalThis.sessionStorage;
  });

  it('reads, saves and removes the testing API connection of a project', async () => {
    await projectsApi.getTestingApi('proj 1');
    await projectsApi.saveTestingApi('proj 1', { base_url: 'http://localhost:3001/api' });
    await projectsApi.deleteTestingApi('proj 1');
    assert.deepEqual(captured.map((c) => c.options.method), ['GET', 'PUT', 'DELETE']);
    for (const call of captured) {
      assert.match(call.url, /\/api\/v1\/projects\/proj%201\/testing-api$/);
    }
    assert.deepEqual(JSON.parse(captured[1].options.body), { base_url: 'http://localhost:3001/api' });
  });

  it('keeps the login out of the address', () => {
    const card = source('../../../components/projects/TestingApiCard.jsx');
    assert.match(card, /type="password"/);
    assert.equal(/\?.*password=/.test(card), false);
  });

  it('uses the domain and state fields the connected app reports', () => {
    const inputs = {
      domain: 'healthcare_booking',
      tool_specifications: [{ tool_name: 'cancel_appointment' }],
      observable_state_mappings: [{ entity_type: 'appointment' }],
      fixtures: [{ fixture_id: 'BOOKED', description: 'One booked appointment.' }],
    };
    const payload = buildEnglishWorkflowInput({
      projectId: 'p1', name: 'Cancel', task: 'Cancel it', rulesText: 'Only if booked',
      fixtureId: 'BOOKED', inputs,
    });
    assert.equal(payload.domain, 'healthcare_booking');
    assert.deepEqual(payload.observable_state_mappings, inputs.observable_state_mappings);
  });

  it('labels a run on another app as live without calling it NexaCart', () => {
    assert.equal(PROVENANCE_CONFIG.live_app_agent.isLive, true);
    assert.equal(PROVENANCE_CONFIG.live_app_agent.label.includes('NexaCart'), false);
  });

  it('shows the connected app name on the live page', () => {
    const panel = source('../components/C2LiveNexaCartPanel.jsx');
    assert.match(panel, /readiness\?\.application/);
    const form = source('../components/EnglishRulesModelForm.jsx');
    assert.match(form, /inputs\?\.application/);
  });
});
