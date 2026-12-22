import { useState } from 'react';
import { Button } from '@/components/ui/button';
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog';

export interface Variable {
  name: string;
  /** What the original run was given; null if unknown, or if there is no original run. */
  value: string | null;
}

interface Props {
  title: string;
  description: string;
  /** Shown under a variable that must be filled in. */
  missingHint: string;
  variables: Variable[];
  busy: boolean;
  onRun: (values: Record<string, string>) => void;
  onClose: () => void;
}

/** Asks for the variables of a workflow before it runs (#190, #193). */
export function VariablesDialog({
  title, description, missingHint, variables, busy, onRun, onClose,
}: Props) {
  const [values, setValues] = useState<Record<string, string>>(
    () => Object.fromEntries(variables.map((v) => [v.name, v.value ?? ''])),
  );
  const missing = (v: Variable) => v.value === null && values[v.name] === '';

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="max-w-md max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); onRun(values); }}>
          {variables.map((v) => (
            <div key={v.name}>
              <label htmlFor={`var-${v.name}`} className="block text-xs font-mono text-[#b0b0b8] mb-1">
                {v.name}
              </label>
              <textarea
                id={`var-${v.name}`}
                rows={values[v.name].includes('\n') ? 4 : 1}
                value={values[v.name]}
                onChange={(e) => setValues({ ...values, [v.name]: e.target.value })}
                className="w-full bg-[#252528] border border-[#333338] rounded px-3 py-1.5 text-sm text-[#f0f0f0] focus:outline-none focus:border-amber-500"
              />
              {missing(v) && <p className="text-xs text-amber-400 mt-1">{missingHint}</p>}
            </div>
          ))}
          <DialogFooter>
            <Button type="button" variant="ghost" size="sm" onClick={onClose}>Cancel</Button>
            <Button type="submit" size="sm" disabled={busy || variables.some(missing)}>Run</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
