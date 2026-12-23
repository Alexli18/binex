import { useQuery } from '@tanstack/react-query';
import { api } from '../lib/api';

// Debug types
export interface DebugArtifact {
  id: string;
  type: string;
  content: string | Record<string, unknown> | null;
  // Binary artifacts (#76): a content-addressed payload served via blob_url.
  binary?: boolean;
  mime?: string;
  size?: number;
  blob_url?: string;
}

/** How one assertion of a node turned out (#181). */
export interface AssertionResult {
  name: string | null;
  checks: string[];
  status: 'passed' | 'failed' | 'unknown' | 'error';
  detail: string | null;
  rubric: string | null;
  judge_model: string | null;
  judge_asked: boolean | null;
  judge_cost: number | null;
  reused_from: string | null;
}

/** One tool call an LLM node made (#155). */
export interface ToolCall {
  round: number;
  name: string;
  /** null: the model's arguments were not a valid JSON object. */
  arguments: Record<string, unknown> | null;
  result: string;
  /** Set when the stored result was cut. */
  result_truncated?: boolean;
  /** Set when the call failed. */
  error?: string;
  /** The run that really made the call, when the node reused its output (#223). */
  reused_from?: string;
  /** Number of the attempt that made the call, when the node was retried after it (#224). */
  discarded_attempt?: number;
}

export interface DebugNode {
  node_id: string;
  status: string;
  started_at: string | null;
  completed_at: string | null;
  duration_s: number | null;
  error: string | null;
  agent?: string;
  system_prompt?: string;
  model?: string;
  input_artifacts?: DebugArtifact[];
  artifacts: DebugArtifact[];
  assertions_declared?: boolean;
  /** null while declared: the run did not record the results. */
  assertions?: AssertionResult[] | null;
  /** null: no calls stored; the reason is not known. */
  tool_calls?: ToolCall[] | null;
}

export interface DebugData {
  run_id: string;
  status: string;
  workflow_name: string | null;
  workflow_path: string | null;
  nodes: DebugNode[];
  observed?: boolean; // captured via observe() rather than orchestrated (#73)
}

// Trace types
export interface TraceEntry {
  node_id: string;
  status: string;
  started_at: string | null;
  completed_at: string | null;
  duration_s: number | null;
  offset_s: number | null;
  error: string | null;
}

export interface Anomaly {
  node_id: string;
  duration_s: number;
  ratio: number;
}

export interface TraceData {
  run_id: string;
  status: string;
  total_duration_s: number;
  timeline: TraceEntry[];
  anomalies: Anomaly[];
}

// Diagnose types
export interface RootCause {
  node_id: string;
  error: string;
  status: string;
}

export interface LatencyAnomaly {
  node_id: string;
  duration_s: number;
  expected_s: number;
  ratio: number;
}

export interface DiagnoseData {
  run_id: string;
  status: string;
  severity: string;
  root_causes: RootCause[];
  latency_anomalies: LatencyAnomaly[];
  recommendations: string[];
  total_cost: number;
}

// Lineage types
export interface LineageNode {
  id: string;
  type: string;
  content: string | Record<string, unknown>;
  produced_by: string;
  // Binary artifacts (#76): thumbnail via blob_url.
  binary?: boolean;
  mime?: string;
  blob_url?: string;
}

export interface LineageEdge {
  source: string;
  target: string;
}

export interface LineageData {
  run_id: string;
  nodes: LineageNode[];
  edges: LineageEdge[];
}

// Hooks
export function useDebug(runId: string | undefined, errorsOnly = false) {
  return useQuery<DebugData>({
    queryKey: ['debug', runId, errorsOnly],
    queryFn: () => api.get<DebugData>(`/runs/${runId}/debug?errors_only=${errorsOnly}`),
    enabled: !!runId,
  });
}

export interface FilesChangedData {
  run_id: string;
  has_workspace: boolean;
  nodes: Record<string, string[]>;
}

export function useFilesChanged(runId: string | undefined) {
  return useQuery<FilesChangedData>({
    queryKey: ['files-changed', runId],
    queryFn: () => api.get<FilesChangedData>(`/runs/${runId}/files-changed`),
    enabled: !!runId,
  });
}

export function useTrace(runId: string | undefined) {
  return useQuery<TraceData>({
    queryKey: ['trace', runId],
    queryFn: () => api.get<TraceData>(`/runs/${runId}/trace`),
    enabled: !!runId,
  });
}

export function useDiagnose(runId: string | undefined) {
  return useQuery<DiagnoseData>({
    queryKey: ['diagnose', runId],
    queryFn: () => api.get<DiagnoseData>(`/runs/${runId}/diagnose`),
    enabled: !!runId,
  });
}

export function useLineage(runId: string | undefined) {
  return useQuery<LineageData>({
    queryKey: ['lineage', runId],
    queryFn: () => api.get<LineageData>(`/runs/${runId}/lineage`),
    enabled: !!runId,
  });
}
