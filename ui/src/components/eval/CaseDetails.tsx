import { Link } from 'react-router-dom';
import { VerdictBadge } from '@/components/common/VerdictBadge';
import { BlessRun } from './BlessRun';
import { money } from './format';
import { useBaselines } from './hooks';
import type { CaseResult, RunOutcome } from './types';

function RunBlock({ run, suite, result }: { run: RunOutcome; suite: string; result: CaseResult }) {
  const baselineRunId = result.baseline_run_id;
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
        {run.run_id && <BlessRun suite={suite} caseId={result.case_id} runId={run.run_id} />}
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
              <span className="w-16 shrink-0"><VerdictBadge value={a.status} /></span>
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
export function CaseDetails({ result, suite }: { result: CaseResult; suite: string }) {
  const trials = result.trials ?? [];
  const now = useBaselines(suite).data?.get(result.case_id);
  return (
    <div className="space-y-4">
      {now && now !== result.baseline_run_id && (
        <p className="text-xs text-[#80808a]">
          {result.baseline_run_id ? 'The baseline has changed since this execution: ' : 'Baseline set after this execution: '}
          <Link className="text-amber-400 hover:underline" to={`/runs/${now}`}>{now}</Link>
        </p>
      )}
      {trials.length <= 1 && <RunBlock run={result} suite={suite} result={result} />}
      {trials.length > 1 && trials.map((t) => (
        <section key={t.trial} aria-label={`Trial ${t.trial}`} className="border-l-2 border-[#333338] pl-3">
          <div className="flex items-center gap-2 mb-1.5 text-xs text-[#f0f0f0]">
            Trial {t.trial} <VerdictBadge value={t.outcome} />
          </div>
          <RunBlock run={t} suite={suite} result={result} />
        </section>
      ))}
    </div>
  );
}
