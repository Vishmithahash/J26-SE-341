import React, { useCallback, useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2, RefreshCw, Sparkles } from 'lucide-react';
import { c2Api } from '../api/c2Api';
import { buildEnglishWorkflowInput, parseRules } from '../utils/englishWorkflowInput';

const fieldClass =
  'w-full px-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-slate-900 dark:text-white focus:ring-2 focus:ring-indigo-500';
const labelClass = 'block text-xs font-medium text-slate-700 dark:text-slate-300';

export const EnglishRulesModelForm = ({ projectId, onBuildCandidate, isSubmitting = false }) => {
  const [inputs, setInputs] = useState(null);
  const appName = inputs?.application || 'the app';
  const [loadError, setLoadError] = useState('');
  const [isLoading, setIsLoading] = useState(true);

  const [name, setName] = useState('');
  const [task, setTask] = useState('');
  const [rulesText, setRulesText] = useState('');
  const [fixtureId, setFixtureId] = useState('');
  const [error, setError] = useState('');
  const [diagnostics, setDiagnostics] = useState([]);

  const loadInputs = useCallback(async () => {
    setIsLoading(true);
    setLoadError('');
    try {
      const data = await c2Api.getLiveBuilderInputs(projectId);
      setInputs(data);
      setFixtureId((current) => current || data.fixtures[0]?.fixture_id || '');
    } catch (err) {
      setInputs(null);
      setLoadError(err.message || 'Could not read the tools from the app.');
    } finally {
      setIsLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    loadInputs();
  }, [loadInputs]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    setDiagnostics([]);
    if (!inputs) {
      setError('Load the tools from the app first.');
      return;
    }
    if (!name.trim() || !task.trim() || parseRules(rulesText).length === 0) {
      setError('Fill in the name, the request and at least one rule.');
      return;
    }
    try {
      const payload = buildEnglishWorkflowInput({
        projectId,
        name,
        task,
        rulesText,
        fixtureId,
        inputs,
      });
      await onBuildCandidate(payload, true, 'llm');
    } catch (err) {
      const detail = err.data?.detail;
      if (detail?.diagnostics) {
        setError(detail.message || 'The model could not be built.');
        setDiagnostics(detail.diagnostics);
      } else {
        setError(err.message || 'The model could not be built.');
      }
    }
  };

  const fixture = inputs?.fixtures.find((f) => f.fixture_id === fixtureId);

  return (
    <form onSubmit={handleSubmit} className="space-y-5">
      <p className="text-xs text-slate-500 dark:text-slate-400">
        Write the rules in normal English. Your selected AI model drafts the states, steps and
        conditions, the validator checks the draft, and nothing is used for testing until you
        review and approve it.
      </p>

      <div className="p-3.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900/50">
        <div className="flex items-center justify-between gap-3">
          <span className="text-xs font-semibold text-slate-900 dark:text-white">
            Tools read from {appName}
          </span>
          <button
            type="button"
            onClick={loadInputs}
            disabled={isLoading}
            className="text-xs font-medium text-indigo-600 dark:text-indigo-400 hover:underline flex items-center gap-1 disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin' : ''}`} />
            {isLoading ? 'Reading...' : 'Read again'}
          </button>
        </div>
        {loadError && (
          <p className="mt-2 text-xs text-rose-600 dark:text-rose-400">{loadError}</p>
        )}
        {inputs && (
          <>
            <p className="mt-1 text-[11px] text-emerald-700 dark:text-emerald-400 flex items-center gap-1">
              <CheckCircle2 className="w-3.5 h-3.5" />
              {inputs.tool_specifications.length} tools found. Nothing to type here.
            </p>
            <div className="mt-2 flex flex-wrap gap-1.5">
              {inputs.tool_specifications.map((tool) => (
                <span
                  key={tool.tool_name}
                  title={tool.description}
                  className={`px-2 py-0.5 rounded-md text-[11px] font-mono ${
                    tool.has_side_effects
                      ? 'bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300'
                      : 'bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-300'
                  }`}
                >
                  {tool.tool_name}
                </span>
              ))}
            </div>
            <p className="mt-2 text-[10px] text-slate-500">
              Yellow tools change data. Grey tools only read it.
            </p>
          </>
        )}
      </div>

      <div className="space-y-1.5">
        <label className={labelClass} htmlFor="c2-english-name">Name</label>
        <input
          id="c2-english-name"
          className={fieldClass}
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Refund a cancelled order"
        />
      </div>

      <div className="space-y-1.5">
        <label className={labelClass} htmlFor="c2-english-task">
          What will the customer ask the agent?
        </label>
        <textarea
          id="c2-english-task"
          rows={2}
          className={fieldClass}
          value={task}
          onChange={(e) => setTask(e.target.value)}
          placeholder="Please refund the full amount of my cancelled order."
        />
      </div>

      <div className="space-y-1.5">
        <label className={labelClass} htmlFor="c2-english-rules">
          Business rules, one per line
        </label>
        <textarea
          id="c2-english-rules"
          rows={4}
          className={fieldClass}
          value={rulesText}
          onChange={(e) => setRulesText(e.target.value)}
          placeholder={'Only refund an order if it is cancelled and paid.\nNever refund the same order twice.'}
        />
      </div>

      <div className="space-y-1.5">
        <label className={labelClass} htmlFor="c2-english-fixture">
          Test data each run starts from
        </label>
        <select
          id="c2-english-fixture"
          className={fieldClass}
          value={fixtureId}
          onChange={(e) => setFixtureId(e.target.value)}
          disabled={!inputs}
        >
          {(inputs?.fixtures || []).map((f) => (
            <option key={f.fixture_id} value={f.fixture_id}>
              {f.description}
            </option>
          ))}
        </select>
        {fixture && <p className="text-[10px] font-mono text-slate-500">{fixture.fixture_id}</p>}
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-900/60 text-xs text-rose-800 dark:text-rose-200 space-y-2">
          <div className="font-semibold flex items-center gap-1.5">
            <AlertCircle className="w-4 h-4 text-rose-600 shrink-0" />
            {error}
          </div>
          {diagnostics.length > 0 && (
            <ul className="list-disc list-inside space-y-1 pl-1 text-[11px] text-rose-700 dark:text-rose-300">
              {diagnostics.map((d, i) => (
                <li key={i}>{d}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="pt-4 border-t border-slate-200 dark:border-slate-800 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <span className="text-[11px] text-slate-500">
          {isSubmitting ? 'This can take a minute or two with a local model.' : ''}
        </span>
        <button
          type="submit"
          disabled={isSubmitting || isLoading || !inputs}
          className="px-5 py-2.5 text-xs font-semibold rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white flex items-center justify-center gap-2 transition-colors disabled:opacity-50 shadow-sm"
        >
          {isSubmitting ? (
            <>
              <div className="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin" />
              Building the model...
            </>
          ) : (
            <>
              <Sparkles className="w-4 h-4" />
              Build model
            </>
          )}
        </button>
      </div>
    </form>
  );
};
