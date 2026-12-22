/** A stored eval execution. Optional fields are absent in results written by older versions. */

export type AssertStatus = 'passed' | 'failed' | 'unknown' | 'error';

export interface AssertResult {
  assert_index: number;
  type: string;
  status: AssertStatus;
  reason: string;
}

/** What one run of a case left behind: the case itself, or one of its trials. */
export interface RunOutcome {
  run_id: string | null;
  similarity: number | null;
  cost?: number | null;
  judge_cost?: number | null;
  cost_delta: number | null;
  latency_delta_ms: number | null;
  violated_thresholds?: string[];
  assert_results?: AssertResult[];
  error: string | null;
}

export interface TrialResult extends RunOutcome {
  trial: number;
  outcome: 'pass' | 'fail' | 'error' | 'unknown';
}

export interface CaseResult extends RunOutcome {
  case_id: string;
  verdict: 'pass' | 'fail' | 'no_baseline';
  baseline_run_id: string | null;
  trials?: TrialResult[];
  pass_rate?: number | null;
  pass_rate_ci?: number[] | null;
}

export interface EvalExecutionDetail {
  id: string;
  suite_name: string;
  total: number;
  failed: number;
  total_cost?: number;
  judge_cost?: number;
  cases?: CaseResult[];
  trials?: number;
  min_pass_rate?: number;
  total_trials?: number;
  error_trials?: number;
  trials_passed?: number;
  trials_pass_rate_ci?: number[] | null;
  pass_rate_ci?: number[] | null;
  reliability?: { k: number; pass_at_k: number; pass_hat_k: number }[];
}
