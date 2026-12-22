import { useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation } from '@tanstack/react-query';
import { VariablesDialog, type Variable } from '@/components/common/VariablesDialog';
import { api } from '../lib/api';
import { useCreateRun } from './useRuns';

interface Target {
  workflowPath: string;
  title: string;
  /** Run whose variable values are offered (Re-run). */
  runId?: string;
}

interface Options {
  onError: (message: string) => void;
  /** The workflow has variables and the dialog is about to open. */
  onAsk?: () => void;
  onStarted?: () => void;
}

/**
 * Start a workflow and open its live page, asking for its variables first.
 * Without variables it starts at once. Render `dialog` somewhere on the page.
 */
export function useStartRun({ onError, onAsk, onStarted }: Options): {
  begin: (target: Target) => void;
  isPending: boolean;
  dialog: ReactNode;
} {
  const navigate = useNavigate();
  const createRun = useCreateRun();
  const [asking, setAsking] = useState<{ target: Target; variables: Variable[] } | null>(null);

  const start = (target: Target, variables: Record<string, string>) =>
    createRun.mutate(
      { workflow_path: target.workflowPath, variables },
      {
        onSuccess: (data) => {
          setAsking(null);
          onStarted?.();
          navigate(`/runs/${data.run_id}/live`);
        },
        onError: (err) => onError(err.message),
      },
    );

  const prepare = useMutation({
    mutationFn: ({ workflowPath, runId }: Target) =>
      api.get<{ variables: Variable[] }>(
        runId
          ? `/runs/${runId}/variables`
          : `/runs/variables?workflow_path=${encodeURIComponent(workflowPath)}`,
      ),
    onSuccess: ({ variables }, target) => {
      if (variables.length === 0) {
        start(target, {});
        return;
      }
      onAsk?.();
      setAsking({ target, variables });
    },
    onError: (err) => onError(err.message),
  });

  const isPending = prepare.isPending || createRun.isPending;
  return {
    // The editor's shortcut also works while the dialog is open: keep what is typed.
    begin: (target) => { if (!isPending && !asking) prepare.mutate(target); },
    isPending,
    dialog: asking && (
      <VariablesDialog
        title={asking.target.title}
        description={asking.target.runId
          ? 'Variables, with the values of this run'
          : 'This workflow uses variables'}
        missingHint={asking.target.runId
          ? 'The value of this run is not known, fill it in'
          : 'Fill it in'}
        variables={asking.variables}
        busy={createRun.isPending}
        onRun={(values) => start(asking.target, values)}
        onClose={() => setAsking(null)}
      />
    ),
  };
}
