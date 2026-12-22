import { ArrowLeftRight } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Figure } from './ExecutionSummary';
import { LoadError } from './LoadError';
import { SELECT, SuiteSelect } from './SuiteSelect';
import { percent, percentRange } from './format';
import { useEvalComparison, useEvalExecutions } from './hooks';
import type { ComparedSide, EvalComparison, EvalExecution } from './types';

export interface ComparisonChoice {
  suite: string | null;
  a: string | null;
  b: string | null;
}

const when = (iso: string) => new Date(iso).toLocaleString();

function optionLabel(e: EvalExecution): string {
  if (!e.readable) return `${when(e.executed_at)} · unreadable`;
  const total = e.total ?? 0;
  return `${when(e.executed_at)} · ${total - (e.failed ?? 0)}/${total} passed · ${e.id}`;
}

function ExecutionSelect({ label, value, other, executions, onChange }: {
  label: string;
  value: string | null;
  /** The execution on the other side: it cannot be compared with itself. */
  other: string | null;
  executions: EvalExecution[];
  onChange: (id: string | null) => void;
}) {
  const listed = executions.some((e) => e.id === value);
  return (
    <label className="block flex-1 min-w-[240px] text-xs text-[#80808a]">
      {label}
      <select value={value ?? ''} onChange={(e) => onChange(e.target.value || null)} className={`${SELECT} mt-1`}>
        <option value="">Choose an execution</option>
        {value && !listed && <option value={value}>{value}</option>}
        {executions.map((e) => (
          <option key={e.id} value={e.id} disabled={!e.readable || e.id === other}>{optionLabel(e)}</option>
        ))}
      </select>
    </label>
  );
}

/** What the paired test says. A side is called better only when that is shown. */
function verdict(c: EvalComparison): string {
  if (c.paired === 0) return 'The executions have no cases in common, so there is nothing to test.';
  const p = `exact McNemar p = ${Number((c.p_value ?? 1).toPrecision(3))}`;
  const regressed = c.pass_to_fail.length;
  const improved = c.fail_to_pass.length;
  if (c.significant) {
    return `B passes ${regressed > improved ? 'fewer' : 'more'} cases than A, `
      + `and the difference is statistically significant (${p}, below ${c.alpha}).`;
  }
  if (regressed + improved === 0) {
    return `No shared case changed its outcome, so no difference is shown (${p}).`;
  }
  return `The difference is not statistically shown (${p}, not below ${c.alpha}): `
    + 'changes like these can be chance. This does not prove that A and B are equal.';
}

function Side({ label, side }: { label: string; side: ComparedSide }) {
  return (
    <div>
      <Figure
        label={label}
        value={side.total > 0
          ? `${percent(side.passed / side.total)} (${side.passed}/${side.total} cases)`
          : 'no cases'}
        note={side.pass_rate_ci ? `95% CI ${percentRange(side.pass_rate_ci)}` : undefined}
      />
      <div className="mt-0.5 text-xs text-[#80808a]">{when(side.executed_at)} · {side.id}</div>
    </div>
  );
}

function CaseList({ title, cases, tone }: { title: string; cases: string[]; tone: string }) {
  if (cases.length === 0) return null;
  return (
    <section aria-label={title}>
      <h3 className={`text-[13px] font-semibold ${tone}`}>{title}: {cases.length}</h3>
      <ul className="mt-1 space-y-0.5 text-[13px] text-[#f0f0f0]">
        {cases.map((id) => <li key={id} className="break-words">{id}</li>)}
      </ul>
    </section>
  );
}

function Result({ comparison: c }: { comparison: EvalComparison }) {
  const reversed = Date.parse(c.a.executed_at) > Date.parse(c.b.executed_at);
  return (
    <div className="space-y-4">
      {reversed && (
        <p role="note" className="rounded-[8px] border border-amber-500 px-3 py-2 text-xs text-amber-400">
          A ran after B, so the changes below read backwards in time. Swap them to see what changed since.
        </p>
      )}
      <section aria-label="Comparison" className="rounded-[8px] border border-[#252528] bg-[#1a1a1d] p-4">
        <div className="flex flex-wrap gap-x-10 gap-y-4">
          <Side label={`A · base (${reversed ? 'newer' : 'older'})`} side={c.a} />
          <Side label={`B · compared with A (${reversed ? 'older' : 'newer'})`} side={c.b} />
        </div>
        <p className="mt-4 text-[13px] text-[#f0f0f0]">{verdict(c)}</p>
        <p className="mt-1 text-xs text-[#80808a]">
          Tested on the {c.paired} cases in both executions: {c.both_pass} pass in both, {c.both_fail} fail in both,{' '}
          {c.pass_to_fail.length + c.fail_to_pass.length} changed. A case without a baseline counts as passing.
        </p>
      </section>
      <div className="grid gap-4 sm:grid-cols-2">
        <CaseList title="Regressed (passed in A, fails in B)" cases={c.pass_to_fail} tone="text-red-400" />
        <CaseList title="Improved (failed in A, passes in B)" cases={c.fail_to_pass} tone="text-green-400" />
        <CaseList title="Only in A, not tested" cases={c.only_in_a} tone="text-[#80808a]" />
        <CaseList title="Only in B, not tested" cases={c.only_in_b} tone="text-[#80808a]" />
      </div>
    </div>
  );
}

/** `binex eval compare` in the browser (#179). The choice lives in the URL. */
export function ExecutionComparison({ suite: chosen, a, b, onChange }: ComparisonChoice & {
  onChange: (next: ComparisonChoice) => void;
}) {
  const comparison = useEvalComparison(a, b);
  // A link may carry only the two ids.
  const suite = chosen ?? comparison.data?.suite_name ?? null;
  const list = useEvalExecutions(suite, !!suite);
  const executions = list.data ?? [];
  const [latest, previous] = executions.filter((e) => e.readable);

  return (
    <div className="space-y-4">
      <SuiteSelect
        value={suite}
        emptyLabel="Choose a suite"
        onChange={(next) => onChange({ suite: next, a: null, b: null })}
      />

      {suite && list.isLoading && <p className="text-sm text-[#80808a]">Loading executions…</p>}
      {suite && list.error && !list.data && (
        <LoadError
          title="Could not load the executions of this suite"
          error={list.error}
          onRetry={() => void list.refetch()}
          retrying={list.isFetching}
        />
      )}
      {list.data && !previous && !(a && b) && (
        <p className="text-sm text-[#80808a]">
          A comparison needs two readable executions of a suite; “{suite}” has {latest ? 'one' : 'none'}. Run{' '}
          <code className="text-amber-400">binex eval run</code> on it again.
        </p>
      )}
      {((list.data && previous) || (a && b)) && (
        <div className="flex flex-wrap items-end gap-3">
          <ExecutionSelect
            label="A: base (normally the older)" value={a} other={b} executions={executions}
            onChange={(id) => onChange({ suite, a: id, b })}
          />
          <Button
            variant="outline" size="sm" aria-label="Swap A and B" disabled={!a && !b}
            onClick={() => onChange({ suite, a: b, b: a })}
          >
            <ArrowLeftRight /> Swap
          </Button>
          <ExecutionSelect
            label="B: compared with A (normally the newer)" value={b} other={a} executions={executions}
            onChange={(id) => onChange({ suite, a, b: id })}
          />
          {previous && (
            <Button variant="outline" size="sm" onClick={() => onChange({ suite, a: previous.id, b: latest.id })}>
              Last two
            </Button>
          )}
        </div>
      )}

      {a && a === b && (
        <p className="text-sm text-[#80808a]">A and B are the same execution. Choose another one to compare.</p>
      )}
      {comparison.isLoading && <p className="text-sm text-[#80808a]">Comparing…</p>}
      {comparison.error && (
        <LoadError
          title="Could not compare these executions"
          error={comparison.error}
          onRetry={() => void comparison.refetch()}
          retrying={comparison.isFetching}
        />
      )}
      {comparison.data && <Result comparison={comparison.data} />}
    </div>
  );
}
