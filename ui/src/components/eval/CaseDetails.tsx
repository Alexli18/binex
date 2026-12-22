import { Link } from 'react-router-dom';
import { money } from './format';
import type { AssertStatus, CaseResult, RunOutcome, TrialResult } from './types';

// unknown and error are not rejections, so they do not look like one
const STATUS_STYLE: Record<AssertStatus | TrialResult['outcome'], string> = {
  passed: 'text-green-400 border-green-400/40',
  pass: 'text-green-400 border-green-400/40',
  failed: 'text-red-400 border-red-400/40',
  fail: 'text-red-400 border-red-400/40',
  unknown: 'text-amber-400 border-amber-400/40',
  error: 'text-purple-400 border-purple-400/40',
};

function Status({ value }: { value: AssertStatus | TrialResult['outcome'] }) {
  return (
    <span className={`inline-block px-1.5 py-0.5 rounded border text-[11px] ${STATUS_STYLE[value] ?? ''}`}>
      {value}
    </span>
  );
}

function RunBlock({ run, baselineRunId }: { run: RunOutcome; baselineRunId: string | null }) {
  const asserts = run.assert_results ?? [];
  const problems = [...(run.violated_thresholds ?? []), ...(run.error ? [run.error] : [])];
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-4 text-xs">
        {run.run_id
          ? <Link className="text-amber-400 hover:underline" to={`/runs/${run.run_id}`}>Open run</Link>
          : <span className="text-[#80808a]">No run was recorded</span>}
        {run.run_id && baselineRunId && (
          <Link className="text-amber-400 hover:underline" to={`/diff?runA=${baselineRunId}&runB=${run.run_id}`}>
            Compare with baseline
          </Link>
        )}
        {run.cost != null && (
          <span className="text-[#80808a]">
            Cost {money(run.cost)}{!!run.judge_cost && `, of which judges ${money(run.judge_cost)}`}
          </span>
        )}
      </div>
      {problems.map((text) => (
        <p key={text} className="text-xs text-red-400 whitespace-pre-wrap break-words">{text}</p>
      ))}
      {asserts.length > 0 && (
        <ul className="space-y-1.5">
          {asserts.map((a) => (
            <li key={a.assert_index} className="flex items-baseline gap-3 text-xs">
              <span className="w-16 shrink-0"><Status value={a.status} /></span>
              <span className="w-28 shrink-0 text-[#f0f0f0]">{a.type}</span>
              <span className="text-[#b0b0b8] whitespace-pre-wrap break-words min-w-0">{a.reason}</span>
            </li>
          ))}
        </ul>
      )}
      {asserts.length === 0 && problems.length === 0 && (
        <p className="text-xs text-[#80808a]">No asserts or threshold violations.</p>
      )}
    </div>
  );
}

/** Asserts with reasons, and every trial with its own run, for one case. */
export function CaseDetails({ result }: { result: CaseResult }) {
  const trials = result.trials ?? [];
  if (trials.length <= 1) return <RunBlock run={result} baselineRunId={result.baseline_run_id} />;
  return (
    <div className="space-y-4">
      {trials.map((t) => (
        <section key={t.trial} aria-label={`Trial ${t.trial}`} className="border-l-2 border-[#333338] pl-3">
          <div className="flex items-center gap-2 mb-1.5 text-xs text-[#f0f0f0]">
            Trial {t.trial} <Status value={t.outcome} />
          </div>
          <RunBlock run={t} baselineRunId={result.baseline_run_id} />
        </section>
      ))}
    </div>
  );
}
