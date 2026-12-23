import type { AssertResult, AssertStatus, RunOutcome } from './types';

export const percent = (value: number) => `${Math.round(value * 100)}%`;

/** "19–81%", the same form as in the CLI. */
export function percentRange(ci: number[]): string {
  return `${Math.round(ci[0] * 100)}–${percent(ci[1])}`;
}

/** "75% (3/4 cases)" */
export const passRate = (passed: number, total: number) =>
  `${percent(passed / total)} (${passed}/${total} cases)`;

export const ci = (interval?: number[] | null) =>
  interval ? `95% CI ${percentRange(interval)}` : undefined;

export const money = (value: number) => `$${value.toFixed(4)}`;

export const ASSERT_STATUSES: AssertStatus[] = ['passed', 'failed', 'error', 'unknown'];

/** "3 passed, 1 failed": statuses that did not occur are left out. */
export function countByStatus(asserts: AssertResult[]): string {
  return ASSERT_STATUSES
    .map((status) => [asserts.filter((a) => a.status === status).length, status] as const)
    .filter(([n]) => n > 0)
    .map(([n, status]) => `${n} ${status}`)
    .join(', ');
}

/** Why a run did not pass, one line per reason. */
export function issuesOf(run: RunOutcome): string[] {
  return [
    ...(run.violated_thresholds ?? []),
    ...(run.assert_results ?? [])
      .filter((a) => a.status !== 'passed')
      .map((a) => `${a.type} ${a.status}: ${a.reason}`),
    ...(run.error ? [run.error] : []),
  ];
}
