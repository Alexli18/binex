import { XCircle } from 'lucide-react';
import { Button } from '@/components/ui/button';

export function LoadError({ title, error, onRetry, retrying }: {
  title: string; error: Error; onRetry: () => void; retrying: boolean;
}) {
  return (
    <div role="alert" className="flex items-center gap-3 p-4 bg-[#1a1a1d] border border-red-400 rounded-[8px]">
      <XCircle size={18} className="text-red-400 shrink-0" />
      <div className="flex-1 min-w-0">
        <div className="text-[13px] font-semibold text-[#f0f0f0]">{title}</div>
        <div className="text-xs text-red-400 mt-0.5 [overflow-wrap:anywhere]">{error.message}</div>
      </div>
      <Button variant="outline" size="sm" onClick={onRetry} disabled={retrying}>
        {retrying ? 'Retrying…' : 'Retry'}
      </Button>
    </div>
  );
}
