import { RotateCcw } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { useStartRun } from '../hooks/useStartRun';
import type { RunSummary } from '../lib/types';

/** Start the workflow of a run again from the beginning, with its variables (#190). */
export function RerunButton({ run }: { run: RunSummary }) {
  const { begin, isPending, dialog } = useStartRun({
    onError: (message) => toast.error(`Re-run failed: ${message}`),
    onStarted: () => toast.success('Run started'),
  });
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        onClick={() => begin({
          workflowPath: run.workflow_path!, runId: run.run_id, title: `Re-run ${run.workflow_name}`,
        })}
        disabled={!run.workflow_path || isPending}
        title="Run the current workflow file from the beginning"
      >
        <RotateCcw className="w-3.5 h-3.5 mr-1" />
        Re-run
      </Button>
      {dialog}
    </>
  );
}
