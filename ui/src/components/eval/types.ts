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

/** A row of the executions list. */
export interface EvalExecution {
  id: string;
  suite_name: string;
  executed_at: string;
  /** false: the stored result is damaged, so there are no counts. */
  readable: boolean;
  total: number | null;
  passed: number | null;
  failed: number | null;
  no_baseline: number | null;
  total_cost: number | null;
}

export interface ComparedSide {
  id: string;
  executed_at: string;
  passed: number;
  total: number;
  /** null: the execution has no cases. */
  pass_rate_ci: number[] | null;
}

/** `binex eval compare A B --json`: A is the base, B is compared with it. */
export interface EvalComparison {
  suite_name: string;
  a: ComparedSide;
  b: ComparedSide;
  /** Cases present in both executions; only these are tested. */
  paired: number;
  both_pass: number;
  both_fail: number;
  pass_to_fail: string[];
  fail_to_pass: string[];
  only_in_a: string[];
  only_in_b: string[];
  p_value: number;
  alpha: number;
  significant: boolean;
}
