import { Link } from 'react-router-dom';
import { VerdictBadge } from '@/components/common/VerdictBadge';
import type { ToolCall } from '@/hooks/useAnalysis';

/** Every tool call the node made, in order (#179). Nothing when none are stored. */
export function ToolCalls({ calls }: { calls?: ToolCall[] | null }) {
  if (!calls?.length) return null;
  const failed = calls.filter((call) => call.error != null).length;
  return (
    <section className="border-t border-[#252528] pt-3" data-testid="tool-calls">
      <div className="flex items-baseline gap-3 text-sm">
        <span className="text-[#4a4a52]">Tool calls ({calls.length})</span>
        {failed > 0 && <span className="text-xs text-[#80808a]">{failed} with an error</span>}
      </div>
      <ol className="mt-2 space-y-2">
        {calls.map((call, i) => <Call key={i} call={call} />)}
      </ol>
    </section>
  );
}

function Call({ call }: { call: ToolCall }) {
  return (
    <li className="min-w-0 space-y-2 rounded-md border border-[#252528] bg-[#1a1a1d]/50 p-3 text-xs">
      <div className="flex items-start gap-2">
        <span className="shrink-0 text-[#80808a]">Round {call.round}</span>
        <span className="min-w-0 break-all font-mono font-semibold">{call.name}</span>
        {call.error != null && <VerdictBadge value="error" />}
      </div>
      {call.error != null && (
        <p className="whitespace-pre-wrap break-words font-mono text-red-400">{call.error}</p>
      )}
      {call.arguments == null ? (
        <p className="text-[#80808a]">Arguments: not a valid JSON object</p>
      ) : (
        <Block label="Arguments" text={JSON.stringify(call.arguments, null, 2)} />
      )}
      {call.result === '' ? (
        <p className="text-[#80808a]">Result: empty</p>
      ) : (
        <Block label="Result" text={call.result} />
      )}
      {call.result_truncated && (
        <p className="text-[#80808a]">
          Only the first {call.result.length} characters of the result were stored.
        </p>
      )}
      {call.reused_from && (
        <p className="text-[#80808a]">
          Not called again: the call is from{' '}
          <Link className="text-amber-400 hover:underline" to={`/runs/${call.reused_from}`}>
            {call.reused_from}
          </Link>
        </p>
      )}
    </li>
  );
}

/** Wraps long lines and scrolls inside itself, so a big value cannot stretch the panel. */
function Block({ label, text }: { label: string; text: string }) {
  return (
    <div>
      <span className="text-[#4a4a52]">{label}</span>
      <pre
        aria-label={label}
        className="mt-1 max-h-48 overflow-y-auto whitespace-pre-wrap break-words rounded-lg border border-[#252528] bg-[#131315] p-3 text-[#80808a]"
      >
        {text}
      </pre>
    </div>
  );
}
