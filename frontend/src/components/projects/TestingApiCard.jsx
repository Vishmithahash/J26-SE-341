import React, { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, CheckCircle2, FlaskConical, Info } from 'lucide-react';
import { projectsApi } from '../../services/projects';

const fieldClass =
  'w-full px-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-slate-900 dark:text-white focus:ring-2 focus:ring-indigo-500 disabled:opacity-50';
const labelClass = 'block text-xs font-medium text-slate-700 dark:text-slate-300';

/**
 * Connects a project to its application's testing API, which is what the live test runs use.
 * With nothing saved, live tests run on NexaCart as configured in backend/.env.
 */
export const TestingApiCard = ({ projectId, suggestedUrl = '', disabled = false }) => {
  const [saved, setSaved] = useState(null);
  const [baseUrl, setBaseUrl] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [isBusy, setIsBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);

  const load = useCallback(async () => {
    setError('');
    try {
      const data = await projectsApi.getTestingApi(projectId);
      setSaved(data);
      setBaseUrl(data.configured ? data.base_url : suggestedUrl || '');
      setEmail(data.configured ? data.admin_email : '');
    } catch (err) {
      setError(err.message || 'Could not load the testing API settings.');
    }
  }, [projectId, suggestedUrl]);

  useEffect(() => {
    load();
  }, [load]);

  const handleSave = async (e) => {
    e.preventDefault();
    setIsBusy(true);
    setError('');
    setResult(null);
    try {
      const data = await projectsApi.saveTestingApi(projectId, {
        base_url: baseUrl.trim(),
        admin_email: email.trim(),
        admin_password: password || null,
      });
      setSaved(data);
      setResult(data);
      setBaseUrl(data.base_url);
      setPassword('');
    } catch (err) {
      setError(err.message || 'Could not connect to the testing API.');
    } finally {
      setIsBusy(false);
    }
  };

  const handleRemove = async () => {
    setIsBusy(true);
    setError('');
    setResult(null);
    try {
      setSaved(await projectsApi.deleteTestingApi(projectId));
      setBaseUrl(suggestedUrl || '');
      setEmail('');
      setPassword('');
    } catch (err) {
      setError(err.message || 'Could not remove the testing API settings.');
    } finally {
      setIsBusy(false);
    }
  };

  return (
    <div className="p-6 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 shadow-sm space-y-4">
      <div className="flex items-center gap-2 pb-3 border-b border-slate-100 dark:border-slate-800">
        <FlaskConical className="w-5 h-5 text-indigo-600 dark:text-indigo-400" />
        <div>
          <h2 className="text-base font-bold text-slate-900 dark:text-white">Testing API</h2>
          <p className="text-xs text-slate-400">
            The application that live tests of this project run against
          </p>
        </div>
      </div>

      {saved && (
        <div className="p-3.5 rounded-xl bg-slate-50 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 text-xs text-slate-600 dark:text-slate-300 flex items-start gap-2.5">
          {saved.configured ? (
            <>
              <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
              <span>
                Connected to <strong>{saved.app_name}</strong> at{' '}
                <span className="font-mono">{saved.base_url}</span>
              </span>
            </>
          ) : (
            <>
              <Info className="w-4 h-4 text-indigo-600 shrink-0" />
              <span>
                No app saved for this project. Live tests use NexaCart with the address and login
                from <span className="font-mono">backend/.env</span>.
              </span>
            </>
          )}
        </div>
      )}

      <form onSubmit={handleSave} className="space-y-3">
        <div className="space-y-1.5">
          <label className={labelClass} htmlFor="testing-api-url">Testing API address</label>
          <input
            id="testing-api-url"
            className={fieldClass}
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="http://localhost:3000/api/v1"
            disabled={disabled || isBusy}
            required
          />
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div className="space-y-1.5">
            <label className={labelClass} htmlFor="testing-api-email">QA admin email</label>
            <input
              id="testing-api-email"
              type="email"
              className={fieldClass}
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              autoComplete="off"
              disabled={disabled || isBusy}
              required
            />
          </div>
          <div className="space-y-1.5">
            <label className={labelClass} htmlFor="testing-api-password">QA admin password</label>
            <input
              id="testing-api-password"
              type="password"
              className={fieldClass}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={saved?.configured ? 'Leave empty to keep the saved password' : ''}
              autoComplete="new-password"
              disabled={disabled || isBusy}
              required={!saved?.configured}
            />
          </div>
        </div>
        <p className="text-[11px] text-slate-500">
          The login is stored on this computer only, in <span className="font-mono">backend/.local</span>.
          It is not saved in the database or pushed to Git.
        </p>

        {error && (
          <p role="alert" className="text-xs text-rose-600 dark:text-rose-400 flex items-start gap-1.5">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            {error}
          </p>
        )}
        {result && (
          <div className="text-xs space-y-1">
            <p className="text-emerald-700 dark:text-emerald-400 flex items-center gap-1.5">
              <CheckCircle2 className="w-4 h-4" />
              Connected to {result.app_name}. {result.tools?.length || 0} tools found.
            </p>
            {result.message && (
              <p className="text-amber-700 dark:text-amber-400">{result.message}</p>
            )}
          </div>
        )}

        <div className="flex items-center gap-2">
          <button
            type="submit"
            disabled={disabled || isBusy}
            className="px-3.5 py-2 text-xs font-semibold rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white disabled:opacity-50"
          >
            {isBusy ? 'Checking...' : 'Test and save'}
          </button>
          {saved?.configured && (
            <button
              type="button"
              onClick={handleRemove}
              disabled={disabled || isBusy}
              className="px-3.5 py-2 text-xs font-semibold rounded-xl border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50"
            >
              Remove
            </button>
          )}
        </div>
      </form>
    </div>
  );
};

export default TestingApiCard;
