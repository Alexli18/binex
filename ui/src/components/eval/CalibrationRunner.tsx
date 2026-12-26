import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Button } from '@/components/ui/button';
import { api } from '@/lib/api';
import { LoadError } from './LoadError';
import { SELECT } from './SuiteSelect';
import { money } from './format';

const SPLITS = ['dev', 'test', 'all'] as const;
type Split = (typeof SPLITS)[number];

interface CalibrationFile {
  file: string;
  name?: string;
  items?: { dev: number; test: number };
  /** The file cannot be used, and why. */
  error?: string;
}

interface Estimate {
  calls: number;
  model: string;
  total_tokens: number;
  /** null: the model has no known price. */
  cost: number | null;
  rpm: number | null;
  min_minutes: number | null;
  reasoning: boolean;
  file_hash: string;
}

export interface CalibrationJob {
  id: string;
  file: string;
  split: Split;
  name: string;
  model: string;
  total: number;
  judged: number;
  status: 'running' | 'stopping' | 'completed' | 'stopped' | 'failed';
  error: string | null;
  report_id: string | null;
}

const isActive = (job: CalibrationJob) => job.status === 'running' || job.status === 'stopping';
const JOBS = ['calibration-jobs'];

/** Starts `binex eval calibrate` on the server and follows it (#201). */
export function CalibrationRunner({ onReport }: { onReport: (id: string) => void }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const { data: jobs = [] } = useQuery({
    queryKey: JOBS,
    queryFn: () => api.get<{ jobs: CalibrationJob[] }>('/eval/calibration-jobs'),
    select: (d) => d.jobs,
    refetchInterval: (query) => (query.state.data?.jobs.some(isActive) ? 1000 : 10000),
  });

  // A job that ends while the page is open: show its report.
  const watched = useRef(new Set<string>());
  useEffect(() => {
    for (const job of jobs) {
      if (isActive(job)) {
        watched.current.add(job.id);
      } else if (watched.current.delete(job.id) && job.report_id) {
        void client.invalidateQueries({ queryKey: ['calibrations'] });
        onReport(job.report_id);
      }
    }
  }, [jobs, client, onReport]);

  // The newest job explains itself when it left no report.
  const shown = jobs.filter((job, i) => isActive(job) || (i === 0 && !job.report_id));
  return (
    <div className="mb-6 space-y-3">
      {shown.map((job) => <JobStatus key={job.id} job={job} />)}
      {open
        ? <NewCalibration onClose={() => setOpen(false)} />
        : <Button variant="outline" size="sm" onClick={() => setOpen(true)}>New calibration</Button>}
    </div>
  );
}

function JobStatus({ job }: { job: CalibrationJob }) {
  const client = useQueryClient();
  const stop = useMutation({
    mutationFn: () => api.post(`/eval/calibration-jobs/${job.id}/stop`),
    onSuccess: () => client.invalidateQueries({ queryKey: JOBS }),
  });
  return (
    <section aria-label={`Calibration ${job.name}`} className="p-4 bg-[#1a1a1d] border border-[#252528] rounded-[8px]">
      <div className="flex flex-wrap items-center gap-3 text-xs">
        <span className="text-[13px] font-semibold text-[#f0f0f0]">{job.name}</span>
        <span className="text-[#80808a]">{job.model} · {job.split}</span>
        <span className="text-[#f0f0f0]">{job.judged} of {job.total} judged</span>
        {job.status === 'stopping' && <span className="text-amber-400">Stopping…</span>}
        {job.status === 'stopped' && <span className="text-[#80808a]">Stopped before anything was judged</span>}
        {job.status === 'running' && (
          <Button variant="outline" size="sm" className="ml-auto" disabled={stop.isPending} onClick={() => stop.mutate()}>
            Stop
          </Button>
        )}
      </div>
      {isActive(job) && (
        <progress className="block w-full h-1.5 mt-3 accent-amber-500" value={job.judged} max={job.total} aria-label="Judged items" />
      )}
      {job.status === 'running' && (
        <p className="mt-2 text-xs text-[#80808a]">
          You can leave this page. If you stop, what is judged already is kept as a report.
        </p>
      )}
      {(job.error ?? stop.error) && (
        <p role="alert" className="mt-2 text-xs text-red-400 [overflow-wrap:anywhere]">{job.error ?? stop.error?.message}</p>
      )}
    </section>
  );
}

function NewCalibration({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const files = useQuery({
    queryKey: ['calibration-files'],
    queryFn: () => api.get<{ files: CalibrationFile[] }>('/eval/calibration-files'),
    select: (d) => d.files,
  });
  const [file, setFile] = useState('');
  const [split, setSplit] = useState<Split>('dev');
  const estimate = useQuery({
    queryKey: ['calibration-estimate', file, split],
    queryFn: () => api.post<Estimate>('/eval/calibration-estimate', { file, split }),
    enabled: !!file,
    retry: false,
    gcTime: 0, // the file may be edited: ask again each time
  });
  const start = useMutation({
    mutationFn: (file_hash: string) => api.post('/eval/calibration-jobs', { file, split, file_hash }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: JOBS });
      onClose();
    },
    onError: () => void estimate.refetch(),
  });
  const choose = (change: () => void) => { start.reset(); change(); };

  const usable = files.data?.filter((f) => !f.error) ?? [];
  const broken = files.data?.filter((f) => f.error) ?? [];
  const est = estimate.data;
  return (
    <section aria-label="New calibration" className="p-4 space-y-3 bg-[#1a1a1d] border border-[#252528] rounded-[8px]">
      {files.error && (
        <LoadError title="Could not look for calibration files" error={files.error} onRetry={() => void files.refetch()} retrying={files.isFetching} />
      )}
      {files.data && usable.length === 0 && (
        <p className="text-xs text-[#80808a]">
          No calibration files here. A calibration file is a YAML file with <code>judge:</code> and labelled <code>items:</code>.
        </p>
      )}
      {usable.length > 0 && (
        <div className="flex flex-wrap gap-4">
          <label className="block w-80 text-xs text-[#80808a]">
            Calibration file
            <select value={file} onChange={(e) => choose(() => setFile(e.target.value))} className={`${SELECT} mt-1`}>
              <option value="">Choose a file</option>
              {usable.map((f) => (
                <option key={f.file} value={f.file}>{f.file} ({f.items?.dev ?? 0} dev, {f.items?.test ?? 0} test)</option>
              ))}
            </select>
          </label>
          <label className="block w-32 text-xs text-[#80808a]">
            Items
            <select value={split} onChange={(e) => choose(() => setSplit(e.target.value as Split))} className={`${SELECT} mt-1`}>
              {SPLITS.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </label>
        </div>
      )}
      {broken.map((f) => (
        <p key={f.file} className="text-xs text-red-400 whitespace-pre-wrap [overflow-wrap:anywhere]">{f.file}: {f.error}</p>
      ))}
      {file && split !== 'dev' && (
        <p role="note" className="text-xs text-amber-400">
          Do not tune the rubric on the test split: that turns the test set into a dev set.
        </p>
      )}
      {file && estimate.isFetching && <p className="text-xs text-[#80808a]">Estimating…</p>}
      {file && estimate.error && <p role="alert" className="text-xs text-red-400 [overflow-wrap:anywhere]">{estimate.error.message}</p>}
      {est && (
        <p className="text-xs text-[#f0f0f0]">
          {est.calls} judge calls on {est.model}{est.reasoning && ' (reasoning model)'}, about {est.total_tokens} tokens,{' '}
          {est.cost == null ? 'cost unknown: the model has no known price' : `estimated cost ${money(est.cost)}`}
          {est.min_minutes != null && `. Limited to ${est.rpm} requests a minute, so at least ${est.min_minutes.toFixed(1)} min`}.
        </p>
      )}
      {start.error && <p role="alert" className="text-xs text-red-400">{start.error.message}</p>}
      <div className="flex gap-3">
        <Button size="sm" disabled={!est || estimate.isFetching || start.isPending} onClick={() => est && start.mutate(est.file_hash)}>
          Start and pay for the calls
        </Button>
        <Button variant="outline" size="sm" onClick={onClose}>Close</Button>
      </div>
    </section>
  );
}
