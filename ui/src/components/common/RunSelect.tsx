import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select';
import type { RunSummary } from '@/lib/types';

export function RunSelect({ label, value, onChange, testId, runs, loading, className }: {
  label: string;
  value: string;
  onChange: (runId: string) => void;
  testId: string;
  runs: RunSummary[] | undefined;
  loading: boolean;
  className: string;
}) {
  return (
    <div className={className}>
      <label className="block text-sm font-medium text-[#80808a] mb-1">{label}</label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger className="w-full" data-testid={testId}>
          <SelectValue placeholder="Select a run..." />
        </SelectTrigger>
        <SelectContent>
          {loading && (
            <SelectItem value="__loading" disabled>Loading...</SelectItem>
          )}
          {runs?.map((r) => (
            <SelectItem key={r.run_id} value={r.run_id}>
              {r.workflow_name} — {r.run_id.slice(0, 8)} ({r.status})
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
