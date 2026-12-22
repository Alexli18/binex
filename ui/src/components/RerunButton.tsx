import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation } from '@tanstack/react-query';
import { RotateCcw } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { useCreateRun } from '../hooks/useRuns';
import { api } from '../lib/api';
import type { RunSummary } from '../lib/types';

interface Variable {
  name: string;
  /** What the original run was given; null if that cannot be determined. */
  value: string | null;
}

/** Start the workflow of a run again from the beginning, with its variables (#190). */
export function RerunButton({ run }: { run: RunSummary }) {
  const navigate = useNavigate();
  const createRun = useCreateRun();
  const [variables, setVariables] = useState<Variable[] | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});

  const start = (given: Record<string, string>) =>
    createRun.mutate(
      { workflow_path: run.workflow_path!, variables: given },
      {
        onSuccess: (data) => {
          setVariables(null);
          toast.success('Run started');
          navigate(`/runs/${data.run_id}/live`);
        },
        onError: (err) => toast.error(`Re-run failed: ${err.message}`),
      },
    );

  const prepare = useMutation({
    mutationFn: () => api.get<{ variables: Variable[] }>(`/runs/${run.run_id}/variables`),
    onSuccess: (data) => {
      if (data.variables.length === 0) {
        start({});
        return;
      }
      setValues(Object.fromEntries(data.variables.map((v) => [v.name, v.value ?? ''])));
      setVariables(data.variables);
    },
    onError: (err) => toast.error(`Re-run failed: ${err.message}`),
  });

  const missing = (v: Variable) => v.value === null && values[v.name] === '';

  return (
    <>
      <Button
        variant="outline"
        size="sm"
        onClick={() => prepare.mutate()}
        disabled={!run.workflow_path || prepare.isPending || createRun.isPending}
        title="Run the current workflow file from the beginning"
      >
        <RotateCcw className="w-3.5 h-3.5 mr-1" />
        Re-run
      </Button>
      {variables && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Re-run"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
        >
          <form
            className="w-full max-w-md max-h-[85vh] overflow-y-auto rounded-card border border-[#252528] bg-[#131316] p-5"
            onSubmit={(e) => { e.preventDefault(); start(values); }}
          >
            <h2 className="text-sm font-semibold text-[#f0f0f0] mb-1">Re-run {run.workflow_name}</h2>
            <p className="text-xs text-[#80808a] mb-4">Variables, with the values of this run</p>
            <div className="space-y-3 mb-5">
              {variables.map((v) => (
                <div key={v.name}>
                  <label htmlFor={`var-${v.name}`} className="block text-xs font-mono text-[#b0b0b8] mb-1">
                    {v.name}
                  </label>
                  <textarea
                    id={`var-${v.name}`}
                    rows={(values[v.name] ?? '').includes('\n') ? 4 : 1}
                    value={values[v.name] ?? ''}
                    onChange={(e) => setValues({ ...values, [v.name]: e.target.value })}
                    className="w-full bg-[#252528] border border-[#333338] rounded px-3 py-1.5 text-sm text-[#f0f0f0] focus:outline-none focus:border-amber-500"
                  />
                  {missing(v) && (
                    <p className="text-xs text-amber-400 mt-1">The value of this run is not known, fill it in</p>
                  )}
                </div>
              ))}
            </div>
            <div className="flex justify-end gap-2">
              <Button type="button" variant="ghost" size="sm" onClick={() => setVariables(null)}>Cancel</Button>
              <Button type="submit" size="sm" disabled={createRun.isPending || variables.some(missing)}>Run</Button>
            </div>
          </form>
        </div>
      )}
    </>
  );
}
