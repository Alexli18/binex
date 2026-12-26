import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '@/lib/api';
import { VerdictBadge, type Verdict } from '@/components/common/VerdictBadge';
import { Figure } from './ExecutionSummary';
import { LoadError } from './LoadError';
import { percent, percentRange } from './format';

type Label = 'pass' | 'fail';

interface JudgedItem {
  id: string;
  split: string;
  output: string;
  label: Label;
  judge: Verdict;
  reason: string;
}

interface CalibrationReport {
  id: string;
  name: string;
  executed_at: string;
  judge_kind: string;
  model: string;
  split: string;
  total: number;
  /** Only after an early stop: how many items were to be judged. */
  planned?: number;
  decided: number;
  confusion: { tp: number; fn: number; tn: number; fp: number };
  tpr: number | null;
  tpr_ci: number[] | null;
  tnr: number | null;
  tnr_ci: number[] | null;
  agreement: number | null;
  agreement_ci: number[] | null;
  unknown: Record<Label, number>;
  error: Record<Label, number>;
  spend: { calls: number; retries: number; cost: number | null };
  rubric: string;
  options: Record<string, unknown>;
  max_chars: number | null;
  file: string;
  file_changed: boolean | null;
  items: JudgedItem[];
}

const isDecided = (item: JudgedItem) => item.judge === 'passed' || item.judge === 'failed';
const agrees = (item: JudgedItem) => (item.label === 'pass') === (item.judge === 'passed');

export function CalibrationDetail({ id }: { id: string }) {
  const { data: r, error, refetch, isFetching } = useQuery({
    queryKey: ['calibration', id],
    queryFn: () => api.get<CalibrationReport>(`/eval/calibrations/${id}`),
  });
  if (!r) {
    return error
      ? <LoadError title="Could not load this report" error={error} onRetry={() => void refetch()} retrying={isFetching} />
      : <p className="text-sm text-[#80808a]">Loading…</p>;
  }

  const { tp, fn, tn, fp } = r.confusion;
  const settings = { ...(r.max_chars ? { max_chars: r.max_chars } : {}), ...r.options };
  return (
    <div className="space-y-4 text-[#f0f0f0]">
      {r.split !== 'dev' && (
        <p role="note" className="p-3 text-xs text-amber-400 border border-amber-400/60 rounded-[8px]">
          Includes the test split. Do not tune the rubric on these results: that turns the test set into a dev set.
        </p>
      )}
      {r.planned != null && (
        <p className="p-3 text-xs text-amber-400 border border-amber-400/60 rounded-[8px]">
          Stopped early: {r.total} of {r.planned} items were judged. The figures cover only these.
        </p>
      )}
      <Panel>
        <div className="flex flex-wrap gap-x-10 gap-y-4">
          <Rate label="Passes what people pass (TPR)" value={r.tpr} ci={r.tpr_ci} n={tp + fn} />
          <Rate label="Fails what people fail (TNR)" value={r.tnr} ci={r.tnr_ci} n={tn + fp} />
          <Rate label="Agreement" value={r.agreement} ci={r.agreement_ci} n={r.decided} />
          <Figure
            label="Judge spend"
            value={r.spend.cost == null ? 'unknown' : `$${r.spend.cost.toFixed(6)}`}
            note={`${r.spend.calls} calls${r.spend.retries ? `, ${r.spend.retries} retried` : ''}`}
          />
        </div>
      </Panel>
      <Panel>
        <table className="text-xs" aria-label="Confusion matrix">
          <thead>
            <tr className="text-[#80808a]">
              <td />
              {['judge: pass', 'judge: fail', 'unknown', 'error'].map((h) => (
                <th key={h} scope="col" className="px-4 pb-2 font-normal text-right">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            <MatrixRow label="human: pass" agree={tp} differ={fn} first unknown={r.unknown.pass} error={r.error.pass} />
            <MatrixRow label="human: fail" agree={tn} differ={fp} unknown={r.unknown.fail} error={r.error.fail} />
          </tbody>
        </table>
        <p className="mt-3 text-xs text-[#80808a]">
          Coverage: {r.decided} of {r.total} decided. Unknown and error are not in the rates above.
        </p>
      </Panel>
      <Items title="Disagreements" items={r.items.filter((i) => isDecided(i) && !agrees(i))} empty="None" />
      <Items title="Not decided" items={r.items.filter((i) => !isDecided(i))} empty="None" />
      <Panel title="Judge">
        <p className="text-xs text-[#80808a]">
          {r.model} · {r.judge_kind === 'llm_judge' ? 'suite judge' : 'node judge'}
        </p>
        <p className="mt-2 text-sm whitespace-pre-wrap break-words">{r.rubric}</p>
        {Object.keys(settings).length > 0 && (
          <p className="mt-2 text-xs font-mono text-[#80808a] break-words">
            {Object.entries(settings).map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join(', ')}
          </p>
        )}
        <p className="mt-2 text-xs text-[#80808a] break-all">
          {r.file}
          {r.file_changed && <span className="text-amber-400"> · changed since this report</span>}
          {r.file_changed === null && ' · the file is no longer there'}
        </p>
      </Panel>
    </div>
  );
}

function Panel({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="p-4 bg-[#1a1a1d] border border-[#252528] rounded-[8px]">
      {title && <h2 className="mb-2 text-sm font-semibold">{title}</h2>}
      {children}
    </section>
  );
}

/** No decided items means there is no rate: "n/a", never 0%. */
function Rate({ label, value, ci, n }: { label: string; value: number | null; ci: number[] | null; n: number }) {
  return (
    <Figure
      label={label}
      value={value === null ? 'n/a' : percent(value)}
      note={value === null || !ci ? 'no such items were decided' : `95% CI ${percentRange(ci)}, n=${n}`}
    />
  );
}

function MatrixRow({ label, agree, differ, first = false, unknown, error }: {
  label: string; agree: number; differ: number; first?: boolean; unknown: number; error: number;
}) {
  const same = <td className="px-4 py-1 text-right text-green-400">{agree}</td>;
  const other = <td className={`px-4 py-1 text-right ${differ ? 'text-red-400' : ''}`}>{differ}</td>;
  return (
    <tr>
      <th scope="row" className="py-1 pr-4 text-left font-normal text-[#80808a]">{label}</th>
      {first ? <>{same}{other}</> : <>{other}{same}</>}
      <td className="px-4 py-1 text-right">{unknown}</td>
      <td className="px-4 py-1 text-right">{error}</td>
    </tr>
  );
}

function Items({ title, items, empty }: { title: string; items: JudgedItem[]; empty: string }) {
  return (
    <Panel title={title}>
      {items.length === 0 && <p className="text-xs text-[#80808a]">{empty}</p>}
      <ul className="space-y-4">
        {items.map((item) => (
          <li key={item.id} className="text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold">{item.id}</span>
              <span className="text-[#80808a]">human:</span> <VerdictBadge value={item.label} />
              <span className="text-[#80808a]">judge:</span> <VerdictBadge value={item.judge} />
            </div>
            <pre className="mt-2 p-3 max-h-64 overflow-y-auto whitespace-pre-wrap break-words bg-[#131315] border border-[#252528] rounded">{item.output}</pre>
            <p className="mt-1 text-[#80808a] whitespace-pre-wrap break-words">Judge: {item.reason}</p>
          </li>
        ))}
      </ul>
    </Panel>
  );
}
