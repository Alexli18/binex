import { Link } from 'react-router-dom';

/** Names the run that a reused result really comes from (#181, #223). */
export function ReusedFrom({ text, runId }: { text: string; runId: string }) {
  return (
    <p className="text-[#80808a]">
      {text}{' '}
      <Link className="text-amber-400 hover:underline" to={`/runs/${runId}`}>
        {runId}
      </Link>
    </p>
  );
}
