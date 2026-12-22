import type { RunSummary } from './types';

/** Can this run be continued from where it stopped? */
export function isResumable(run: RunSummary): boolean {
  if (!run.workflow_path || run.source?.startsWith('otel')) return false;
  if (run.status === 'running') return run.owned === false;
  return run.status !== 'completed';
}
