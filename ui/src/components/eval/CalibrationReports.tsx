import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '@/lib/api';
import { CalibrationDetail } from './CalibrationDetail';
import { CalibrationRunner } from './CalibrationRunner';
import { LoadError } from './LoadError';
import { percent } from './format';

interface CalibrationRow {
  id: string;
  name: string;
  executed_at: string;
  /** false: the stored report is damaged, so there are no figures. */
  readable: boolean;
  model: string | null;
  split: string | null;
  total: number | null;
  decided: number | null;
  agreement: number | null;
}

/** Saved judge calibrations (#180), and starting a new one (#201). */
export function CalibrationReports() {
  const [picked, setPicked] = useState<string | null>(null);
  return (
    <>
      <CalibrationRunner onReport={setPicked} />
      <Reports picked={picked} onPick={setPicked} />
    </>
  );
}

function Reports({ picked, onPick }: { picked: string | null; onPick: (id: string) => void }) {
  const { data: rows, error, refetch, isFetching } = useQuery({
    queryKey: ['calibrations'],
    queryFn: () => api.get<{ calibrations: CalibrationRow[] }>('/eval/calibrations'),
    select: (d) => d.calibrations,
    refetchInterval: 10000,
  });

  if (!rows) {
    return error
      ? <LoadError title="Could not load calibration reports" error={error} onRetry={() => void refetch()} retrying={isFetching} />
      : <p className="text-sm text-[#80808a]">Loading…</p>;
  }
  if (rows.length === 0) {
    return (
      <p className="py-16 text-center text-sm text-[#80808a]">
        No calibration reports yet. Start one above or run{' '}
        <code className="text-amber-400">binex eval calibrate your-judge.yaml</code> to compare a judge with people.
      </p>
    );
  }
  const active = picked ?? rows[0].id;
  return (
    <div className="grid grid-cols-[280px_1fr] gap-6">
      <ul className="space-y-2">
        {rows.map((row) => (
          <li key={row.id}>
            <button
              type="button"
              aria-pressed={row.id === active}
              onClick={() => onPick(row.id)}
              className={`w-full text-left p-3 rounded-[8px] border bg-[#1a1a1d] ${row.id === active ? 'border-amber-500' : 'border-[#252528]'}`}
            >
              <span className="block text-[13px] font-semibold text-[#f0f0f0] break-words">{row.name}</span>
              <span className="block mt-1 text-[11px] text-[#80808a]">{new Date(row.executed_at).toLocaleString()}</span>
              <span className="block mt-1 text-xs text-[#80808a] break-words">
                {row.readable
                  ? `${row.model} · ${row.split} · ${row.agreement == null ? 'nothing decided' : `${percent(row.agreement)} agreement`}`
                  : <span className="text-red-400">unreadable</span>}
              </span>
            </button>
          </li>
        ))}
      </ul>
      <div className="min-w-0"><CalibrationDetail key={active} id={active} /></div>
    </div>
  );
}
