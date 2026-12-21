import type { SemanticSpend } from '@/hooks/useComparison';

function formatActualCost(cost: number | null | undefined): string {
  // An unpriced model must not read as free.
  if (cost === null || cost === undefined) return 'cost unknown (unpriced model)';
  return `$${cost.toFixed(6)}`;
}

/**
 * What a semantic analysis actually spent (#147), shown after it ran — the
 * counterpart of the estimate the user confirmed in SemanticConfirm.
 */
export function SemanticSpendLine({ spend }: { spend: SemanticSpend | null | undefined }) {
  if (!spend) return null;
  const calls = `${spend.calls} judge call${spend.calls === 1 ? '' : 's'}`;
  return (
    <p data-testid="semantic-spend" className="text-xs text-[#80808a]">
      Actual: {calls} on <span className="font-mono">{spend.model}</span>
      {' · '}{(spend.total_tokens ?? 0).toLocaleString()} tokens
      {' · '}<span className="font-mono">{formatActualCost(spend.cost)}</span>
    </p>
  );
}
