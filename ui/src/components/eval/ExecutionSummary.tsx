import { countByStatus, money, percent, percentRange } from './format';
import type { EvalExecutionDetail } from './types';

export function Figure({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div>
      <div className="text-[11px] uppercase tracking-wider text-[#80808a]">{label}</div>
      <div className="text-sm font-semibold text-[#f0f0f0] mt-1">{value}</div>
      {note && <div className="text-xs text-[#80808a] mt-0.5">{note}</div>}
    </div>
  );
}

const ci = (interval?: number[] | null) =>
  interval ? `95% CI ${percentRange(interval)}` : undefined;

/** Suite-level figures, the same as `binex eval run` prints. */
export function ExecutionSummary({ result }: { result: EvalExecutionDetail }) {
  const trials = result.trials ?? 1;
  // A case passes unless its verdict is fail: no baseline is not a failure.
  const passing = result.total - result.failed;
  const asserts = (result.cases ?? []).flatMap((c) => c.assert_results ?? []);

  return (
    <section aria-label="Execution summary" className="bg-[#1a1a1d] border border-[#252528] rounded-[8px] p-4 mb-4">
      <div className="flex flex-wrap gap-x-10 gap-y-4">
        {result.total > 0 && (
          <Figure
            label="Pass rate"
            value={`${percent(passing / result.total)} (${passing}/${result.total} cases)`}
            note={ci(result.pass_rate_ci)}
          />
        )}
        {trials > 1 && !!result.total_trials && (
          <Figure
            label="Trials"
            value={`${result.trials_passed ?? 0}/${result.total_trials} passed`}
            note={ci(result.trials_pass_rate_ci)}
          />
        )}
        {asserts.length > 0 && (
          <Figure label="Asserts" value={countByStatus(asserts)} note={trials > 1 ? 'last trial of each case' : undefined} />
        )}
        {result.total_cost != null && (
          <Figure
            label="Cost"
            value={money(result.total_cost)}
            note={result.judge_cost ? `of which judges ${money(result.judge_cost)}` : undefined}
          />
        )}
      </div>

      {trials > 1 && !!result.reliability?.length && (
        <div className="mt-4 pt-4 border-t border-[#252528]">
          <table className="text-xs text-[#f0f0f0]" aria-label="Reliability">
            <tbody>
              <tr>
                <th scope="row" className="pr-6 text-left font-normal text-[#80808a]">k</th>
                {result.reliability.map((r) => <td key={r.k} className="pr-5">{r.k}</td>)}
              </tr>
              <tr title="Chance that at least one of k trials passes">
                <th scope="row" className="pr-6 text-left font-normal text-[#80808a]">pass@k</th>
                {result.reliability.map((r) => <td key={r.k} className="pr-5">{r.pass_at_k.toFixed(2)}</td>)}
              </tr>
              <tr title="Chance that all k trials pass">
                <th scope="row" className="pr-6 text-left font-normal text-[#80808a]">pass^k</th>
                {result.reliability.map((r) => <td key={r.k} className="pr-5">{r.pass_hat_k.toFixed(2)}</td>)}
              </tr>
            </tbody>
          </table>
          <div className="text-xs text-[#80808a] mt-2">
            {trials} trials per case, a case needs {percent(result.min_pass_rate ?? 1)} to pass
            {!!result.error_trials && `; trials that ended in an error, counted as not passed: ${result.error_trials}`}
          </div>
        </div>
      )}
    </section>
  );
}
