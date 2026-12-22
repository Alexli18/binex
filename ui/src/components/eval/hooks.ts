import { useQuery } from '@tanstack/react-query';
import { api } from '@/lib/api';
import type { EvalComparison, EvalExecution, EvalExecutionDetail } from './types';

/** Recent executions, newest first; of one suite when it is given. */
export function useEvalExecutions(suite: string | null = null, enabled = true) {
  return useQuery({
    queryKey: ['eval-executions', suite],
    queryFn: () => api.get<{ executions: EvalExecution[] }>(
      `/eval/executions${suite ? `?suite=${encodeURIComponent(suite)}` : ''}`,
    ),
    select: (d) => d.executions,
    refetchInterval: 10000,
    enabled,
  });
}

/**
 * Suite names, the most recently run first. Reads further back than the list
 * does, so that a suite which runs rarely can still be chosen.
 */
export function useEvalSuites() {
  return useQuery({
    queryKey: ['eval-suites'],
    queryFn: () => api.get<{ executions: EvalExecution[] }>('/eval/executions?limit=500'),
    select: (d) => [...new Set(d.executions.map((e) => e.suite_name))],
    staleTime: 60000,
  });
}

export function useEvalDetail(id: string | null) {
  return useQuery({
    queryKey: ['eval-execution', id],
    queryFn: () => api.get<EvalExecutionDetail>(`/eval/executions/${id}`),
    enabled: !!id,
  });
}

/** Stored executions do not change, so a comparison is loaded once. */
export function useEvalComparison(a: string | null, b: string | null) {
  return useQuery({
    queryKey: ['eval-compare', a, b],
    queryFn: () => api.get<EvalComparison>(
      `/eval/compare?a=${encodeURIComponent(a ?? '')}&b=${encodeURIComponent(b ?? '')}`,
    ),
    enabled: !!a && !!b && a !== b,
    staleTime: Infinity,
  });
}
