import type { Verdict } from '@/components/common/VerdictBadge';
import type { AssertionResult } from '@/hooks/useAnalysis';

// Worst first, in the order the engine uses to name a node's error
const ORDER: Verdict[] = ['failed', 'error', 'unknown', 'passed'];

/** "1 failed, 2 passed": statuses that did not occur are left out. */
export function countVerdicts(results: AssertionResult[]): string {
  return ORDER
    .map((status) => [results.filter((r) => r.status === status).length, status] as const)
    .filter(([n]) => n > 0)
    .map(([n, status]) => `${n} ${status}`)
    .join(', ');
}

export function worstVerdict(results: AssertionResult[]): Verdict | null {
  return ORDER.find((status) => results.some((r) => r.status === status)) ?? null;
}
