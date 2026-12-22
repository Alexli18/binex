import { Link } from 'react-router-dom';
import { VerdictBadge } from '@/components/common/VerdictBadge';
import type { AssertionResult, DebugNode } from '@/hooks/useAnalysis';
import { countVerdicts } from './assertion-summary';

/** What the node's assertions, judges included, said about its output (#181). */
export function AssertionResults({ node }: { node: DebugNode }) {
  if (!node.assertions_declared) return null;
  const results = node.assertions;
  return (
    <section className="border-t border-[#252528] pt-3" data-testid="assertion-results">
      <div className="flex items-baseline gap-3 text-sm">
        <span className="text-[#4a4a52]">Assertions</span>
        {!!results?.length && (
          <span className="text-xs text-[#80808a]">{countVerdicts(results)}</span>
        )}
      </div>
      {results == null && (
        <p className="mt-1 text-xs text-[#80808a]">
          Not recorded: this run was made before Binex stored assertion results.
        </p>
      )}
      {results?.length === 0 && (
        <p className="mt-1 text-xs text-[#80808a]">Not checked: the node failed before.</p>
      )}
      {!!results?.length && (
        <ul className="mt-2 space-y-3">
          {results.map((result, i) => <Result key={i} result={result} />)}
        </ul>
      )}
    </section>
  );
}

function Result({ result }: { result: AssertionResult }) {
  return (
    <li className="flex items-start gap-2 text-xs">
      <VerdictBadge value={result.status} />
      <div className="min-w-0 space-y-1 break-words">
        {result.name && <p className="font-semibold">{result.name}</p>}
        {result.checks.map((check) => <p key={check} className="font-mono">{check}</p>)}
        {result.rubric && <p className="whitespace-pre-wrap">judge: {result.rubric}</p>}
        {result.detail && (
          <p className="whitespace-pre-wrap text-[#80808a]">{result.detail}</p>
        )}
        {result.rubric && (
          <p className="text-[#80808a]">
            {result.judge_asked
              ? `${result.judge_model} · ${judgeCost(result.judge_cost)}`
              : 'Judge not asked: another check of this assertion had already failed'}
          </p>
        )}
        {result.reused_from && (
          <p className="text-[#80808a]">
            Not checked again: the result is from{' '}
            <Link className="text-amber-400 hover:underline" to={`/runs/${result.reused_from}`}>
              {result.reused_from}
            </Link>
          </p>
        )}
      </div>
    </li>
  );
}

const judgeCost = (cost: number | null) => (cost == null ? 'no cost recorded' : `$${cost.toFixed(6)}`);
