import { useEvalSuites } from './hooks';

export const SELECT = 'w-full rounded-[8px] border border-[#252528] bg-[#1a1a1d] px-2 py-1.5 text-[13px] text-[#f0f0f0]';

export function SuiteSelect({ value, emptyLabel, onChange }: {
  value: string | null;
  /** What it means that no suite is chosen. */
  emptyLabel: string;
  onChange: (suite: string | null) => void;
}) {
  const { data: suites = [], error } = useEvalSuites();
  // A linked suite stays selectable when the list lacks it or did not load.
  const names = value && !suites.includes(value) ? [value, ...suites] : suites;
  return (
    <div className="max-w-[320px]">
      <label className="block text-xs text-[#80808a]">
        Suite
        <select value={value ?? ''} onChange={(e) => onChange(e.target.value || null)} className={`${SELECT} mt-1`}>
          <option value="">{emptyLabel}</option>
          {names.map((name) => <option key={name} value={name}>{name}</option>)}
        </select>
      </label>
      {error && <p className="mt-1 text-xs text-red-400">Could not load the suites: {error.message}</p>}
    </div>
  );
}
