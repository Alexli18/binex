import { Trash2 } from 'lucide-react';
import { Input } from '@/components/ui/input';
import {
  FORM_CHECKS, assertionToYaml, isNumberCheck, yamlOnlyFields, type AssertionItem, type FormCheck,
} from '@/lib/assertion-form';
import { CollapsibleSection } from './CollapsibleSection';
import { ModelSelect } from './ModelSelect';

type Dict = Record<string, unknown>;

const CHECK_LABELS: Record<FormCheck, string> = {
  contains: 'contains',
  lacks: 'does not contain',
  matches: 'matches regex',
  min_length: 'min length',
  max_length: 'max length',
};
const FIELD = 'bg-slate-700 border border-slate-600 text-slate-200 text-xs';

interface Props {
  items: AssertionItem[];
  onChange: (items: AssertionItem[]) => void;
  /** A pattern: what is checked is the output of its last step (#197). */
  onLastStep?: boolean;
}

/** Checks the node's output must pass, a judge model included (#181). */
export function AssertionsForm({ items, onChange, onLastStep = false }: Props) {
  const update = (index: number, spec: Dict) =>
    onChange(items.map((item, i) => (i === index ? { ...item, spec } : item)));
  const add = (spec: Dict) => onChange([...items, { spec }]);

  return (
    <CollapsibleSection
      title="Assertions"
      badge={items.length > 0 ? (
        <span className="text-[9px] px-1.5 py-0.5 font-medium" style={{ color: '#e8a020', background: 'rgba(232,160,32,0.12)' }}>
          {items.length}
        </span>
      ) : undefined}
    >
      <div className="space-y-2" onClick={(e) => e.stopPropagation()}>
        <p className="text-slate-400">
          Every one must pass, otherwise the node fails.
          {onLastStep && ' The output of the last step is checked.'}
        </p>
        {items.map((item, i) => (
          <AssertionCard
            key={i}
            number={i + 1}
            spec={item.spec}
            onChange={(spec) => update(i, spec)}
            onRemove={() => onChange(items.filter((_, other) => other !== i))}
          />
        ))}
        <div className="flex gap-3" style={{ color: '#e8a020' }}>
          <button type="button" onClick={() => add({ contains: '' })}>+ Check</button>
          <button type="button" onClick={() => add({ judge: '' })}>+ Judge</button>
        </div>
      </div>
    </CollapsibleSection>
  );
}

function AssertionCard({ number, spec, onChange, onRemove }: {
  number: number;
  spec: Dict;
  onChange: (spec: Dict) => void;
  onRemove: () => void;
}) {
  const checks = FORM_CHECKS.filter((check) => check in spec);
  const hidden = yamlOnlyFields(spec);
  const set = (key: string, value: unknown) => onChange({ ...spec, [key]: value });
  return (
    <div className="border border-slate-600 rounded p-1.5 space-y-1.5" role="group" aria-label={`Assertion ${number}`}>
      <div className="flex items-center justify-between text-slate-400">
        <span className="truncate">{String(spec.name ?? ('judge' in spec ? 'Judge' : 'Check'))}</span>
        <button type="button" onClick={onRemove} title="Remove assertion" aria-label="Remove assertion">
          <Trash2 size={11} />
        </button>
      </div>
      {checks.map((check) => (
        <CheckRow key={check} check={check} used={checks} spec={spec} onChange={onChange} />
      ))}
      {'judge' in spec && <JudgeFields spec={spec} set={set} />}
      {hidden.length > 0 && (
        <p className="text-slate-400">Also set in the YAML: {hidden.join(', ')}</p>
      )}
      {assertionToYaml(spec) === null && (
        <p className="text-amber-400">
          Not in the file until {'judge' in spec ? 'the rubric' : 'the value'} is filled in
        </p>
      )}
    </div>
  );
}

function CheckRow({ check, used, spec, onChange }: {
  check: FormCheck;
  used: FormCheck[];
  spec: Dict;
  onChange: (spec: Dict) => void;
}) {
  const numeric = isNumberCheck(check);
  const switchTo = (next: FormCheck) => {
    const { [check]: value, ...rest } = spec;
    onChange({ ...rest, [next]: isNumberCheck(next) === numeric ? value : '' });
  };
  return (
    <div className="flex gap-1">
      <select
        aria-label="Check"
        value={check}
        onChange={(e) => switchTo(e.target.value as FormCheck)}
        className={`${FIELD} rounded px-1 w-[104px] shrink-0`}
      >
        {FORM_CHECKS.filter((c) => c === check || !used.includes(c)).map((c) => (
          <option key={c} value={c}>{CHECK_LABELS[c]}</option>
        ))}
      </select>
      <Input
        aria-label={CHECK_LABELS[check]}
        type={numeric ? 'number' : 'text'}
        min={numeric ? 0 : undefined}
        value={String(spec[check] ?? '')}
        onChange={(e) => onChange({
          ...spec, [check]: numeric ? wholeNumber(e.target.value, 0) ?? '' : e.target.value,
        })}
        className={`${FIELD} h-7`}
      />
    </div>
  );
}

function JudgeFields({ spec, set }: { spec: Dict; set: (key: string, value: unknown) => void }) {
  const options = (spec.judge_options ?? {}) as Dict;
  const setOption = (key: string, value: unknown) => set('judge_options', { ...options, [key]: value });
  return (
    <>
      <label className="block text-slate-400">
        Rubric
        <textarea
          value={String(spec.judge ?? '')}
          onChange={(e) => set('judge', e.target.value)}
          placeholder="Every claim must cite a source"
          rows={3}
          className={`${FIELD} mt-0.5 w-full rounded px-2 py-1 resize-none`}
        />
      </label>
      <div>
        <span className="text-slate-400 block mb-0.5">Judge model (each check is a paid call)</span>
        <ModelSelect value={String(spec.judge_model ?? '')} onChange={(m) => set('judge_model', m)} inheritOption />
      </div>
      <label className="block text-slate-400">
        Verdict
        <select
          value={String(options.verdict ?? 'first')}
          onChange={(e) => setOption('verdict', e.target.value === 'last' ? 'last' : undefined)}
          className={`${FIELD} mt-0.5 w-full rounded px-1 py-1`}
        >
          <option value="first">first, then the reason</option>
          <option value="last">last, after reasoning</option>
        </select>
      </label>
      <div className="flex gap-1">
        <label className="flex-1 text-slate-400">
          Max characters
          <Input
            type="number" min={1} placeholder="8000"
            value={String(spec.judge_max_chars ?? '')}
            onChange={(e) => set('judge_max_chars', wholeNumber(e.target.value, 1))}
            className={`${FIELD} mt-0.5 h-7`}
          />
        </label>
        <label className="flex-1 text-slate-400">
          Max tokens
          <Input
            type="number" min={1} placeholder="default"
            value={String(options.max_tokens ?? '')}
            onChange={(e) => setOption('max_tokens', wholeNumber(e.target.value, 1))}
            className={`${FIELD} mt-0.5 h-7`}
          />
        </label>
      </div>
    </>
  );
}

/** The number typed, or undefined if the backend would refuse it. */
function wholeNumber(text: string, min: number): number | undefined {
  const value = Number(text);
  return text !== '' && Number.isInteger(value) && value >= min ? value : undefined;
}
