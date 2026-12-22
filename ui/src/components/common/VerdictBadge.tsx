export type Verdict = 'passed' | 'failed' | 'unknown' | 'error';

// unknown and error are not rejections, so they do not look like one
const STYLE: Record<Verdict | 'pass' | 'fail', string> = {
  passed: 'text-green-400 border-green-400/40',
  pass: 'text-green-400 border-green-400/40',
  failed: 'text-red-400 border-red-400/40',
  fail: 'text-red-400 border-red-400/40',
  unknown: 'text-amber-400 border-amber-400/40',
  error: 'text-purple-400 border-purple-400/40',
};

/** Outcome of an assert or a judge. */
export function VerdictBadge({ value }: { value: keyof typeof STYLE }) {
  return (
    <span className={`inline-block px-1.5 py-0.5 rounded border text-[11px] ${STYLE[value] ?? ''}`}>
      {value}
    </span>
  );
}
