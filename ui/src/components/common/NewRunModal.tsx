import { useState } from 'react';
import { useStartRun } from '@/hooks/useStartRun';
import { useWorkflows } from '@/hooks/useWorkflows';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
  DialogDescription,
} from '@/components/ui/dialog';

interface NewRunModalProps {
  open: boolean;
  onClose: () => void;
}

export function NewRunModal({ open, onClose }: NewRunModalProps) {
  const { data: workflows, isLoading: loadingWorkflows } = useWorkflows();
  const [selectedWorkflow, setSelectedWorkflow] = useState('');
  const [errorMsg, setErrorMsg] = useState('');

  const handleOpenChange = (isOpen: boolean) => {
    if (!isOpen) {
      setSelectedWorkflow('');
      setErrorMsg('');
      onClose();
    }
  };

  const { begin, isPending, dialog } = useStartRun({
    onError: (message) => {
      setErrorMsg(message);
      if (!open) toast.error(`Run failed: ${message}`);
    },
    onAsk: () => handleOpenChange(false),
    onStarted: () => handleOpenChange(false),
  });

  const handleSubmit = () => {
    if (!selectedWorkflow) {
      setErrorMsg('Please select a workflow');
      return;
    }
    setErrorMsg('');

    begin({ workflowPath: selectedWorkflow, title: `Run ${selectedWorkflow}` });
  };

  return (
    <>
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>New Run</DialogTitle>
          <DialogDescription>
            Select a workflow. If it uses variables, you are asked for them next.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div>
            <label
              htmlFor="workflow-select"
              className="block text-sm font-medium text-[#80808a] mb-1"
            >
              Workflow
            </label>
            {loadingWorkflows ? (
              <p className="text-sm text-[#4a4a52]">Loading workflows...</p>
            ) : (
              <select
                id="workflow-select"
                value={selectedWorkflow}
                onChange={(e) => setSelectedWorkflow(e.target.value)}
                className="w-full border border-[#333338] rounded-md px-3 py-1.5 text-sm bg-[#252528] text-[#f0f0f0] focus:outline-none focus:border-amber-500"
              >
                <option value="">-- Select a workflow --</option>
                {(workflows ?? []).map((w) => (
                  <option key={w} value={w}>
                    {w}
                  </option>
                ))}
              </select>
            )}
          </div>

          {errorMsg && (
            <p className="text-red-400 text-sm" role="alert">
              {errorMsg}
            </p>
          )}
        </div>

        <DialogFooter>
          <Button onClick={() => handleOpenChange(false)} variant="outline" size="sm">
            Cancel
          </Button>
          <Button
            onClick={handleSubmit}
            disabled={isPending}
            size="sm"
          >
            {isPending ? 'Starting...' : 'Start Run'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    {dialog}
    </>
  );
}
