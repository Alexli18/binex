import { useState } from 'react';
import { useBaselines, useBless } from './hooks';

const LINK = 'text-amber-400 hover:underline disabled:opacity-50';

/** Makes a run the baseline of its case (#179). Asks first: it replaces the old one. */
export function BlessRun({ suite, caseId, runId }: { suite: string; caseId: string; runId: string }) {
  const { data: baselines } = useBaselines(suite);
  const bless = useBless(suite, caseId);
  const [asking, setAsking] = useState(false);

  if (!baselines) return null;
  const current = baselines.get(caseId);
  if (current === runId) return <span className="text-green-400">Current baseline</span>;
  if (!asking) {
    return <button type="button" className={LINK} onClick={() => setAsking(true)}>Make baseline</button>;
  }
  return (
    <span className="inline-flex flex-wrap gap-3">
      <span className="text-[#f0f0f0]">
        {current
          ? `Compare future runs with this one instead of ${current}?`
          : 'Compare future runs of this case with this one?'}
      </span>
      <button
        type="button"
        className={LINK}
        disabled={bless.isPending}
        onClick={() => bless.mutate(runId, { onSuccess: () => setAsking(false) })}
      >
        Confirm
      </button>
      <button type="button" className="text-[#80808a] hover:underline" onClick={() => { setAsking(false); bless.reset(); }}>
        Cancel
      </button>
      {bless.error && <span role="alert" className="text-red-400">{bless.error.message}</span>}
    </span>
  );
}
