import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation } from '@tanstack/react-query';
import { Play } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { api, ApiError } from '../lib/api';
import type { RunSummary } from '../lib/types';

interface ResumeOptions {
  accept_running?: boolean;
  force?: boolean;
}

interface Confirmation {
  text: string;
  options: ResumeOptions;
}

const RUNNING_TEXT =
  'This run is marked as running, but not by this server. If its process is still alive, ' +
  'both runs will do the same work and you pay twice. Resume only if you know that the process is gone.';

/** Continue an unfinished run in a new one, without paying for finished nodes again (#183). */
export function ResumeButton({ run }: { run: RunSummary }) {
  const navigate = useNavigate();
  const [confirm, setConfirm] = useState<Confirmation | null>(null);

  const resume = useMutation({
    mutationFn: (options: ResumeOptions) =>
      api.post<{ run_id: string; warnings: string[] }>(`/runs/${run.run_id}/resume`, options),
    onSuccess: (data) => {
      setConfirm(null);
      data.warnings.forEach((w) => toast.warning(w));
      navigate(`/runs/${data.run_id}/live`);
    },
    onError: (err, options) => {
      if (err instanceof ApiError && err.code === 'run_still_running') {
        setConfirm({ text: RUNNING_TEXT, options: { ...options, accept_running: true } });
      } else if (err instanceof ApiError && err.code === 'topology_changed') {
        setConfirm({
          text: `Nodes of this run are no longer in the workflow file: ${err.nodes.join(', ')}. ` +
            'Their results will not be used.',
          options: { ...options, force: true },
        });
      } else {
        setConfirm(null);
        toast.error(`Could not resume: ${err.message}`);
      }
    },
  });

  const start = () => {
    if (run.status === 'running') setConfirm({ text: RUNNING_TEXT, options: { accept_running: true } });
    else resume.mutate({});
  };

  return (
    <>
      <Button
        variant="outline"
        size="sm"
        onClick={start}
        disabled={resume.isPending}
        title="Continue in a new run; finished nodes are not executed again"
      >
        <Play className="w-3.5 h-3.5 mr-1" />
        Resume
      </Button>
      {confirm && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Confirm resume"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
        >
          <div className="w-full max-w-md rounded-card border border-[#252528] bg-[#131316] p-5">
            <h2 className="text-sm font-semibold text-[#f0f0f0] mb-2">Resume this run?</h2>
            <p className="text-sm text-[#b0b0b8] mb-4">{confirm.text}</p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" size="sm" onClick={() => setConfirm(null)}>Cancel</Button>
              <Button size="sm" onClick={() => resume.mutate(confirm.options)} disabled={resume.isPending}>
                Resume anyway
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
