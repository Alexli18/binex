/** Node assertions as the visual editor holds them (#181). */

type Dict = Record<string, unknown>;

export interface AssertionItem {
  /** Position in the file; absent for one added in the form. */
  from?: number;
  /** The assertion as in the YAML, fields the form does not show included. */
  spec: Dict;
}

/** Plain checks the form can edit. The others stay in the YAML. */
export const FORM_CHECKS = ['contains', 'lacks', 'matches', 'min_length', 'max_length'] as const;
export type FormCheck = (typeof FORM_CHECKS)[number];
export const isNumberCheck = (check: string) => check.endsWith('_length');

const YAML_CHECKS = ['equals', 'cost_max', 'latency_max_ms'];
const JUDGE_SETTINGS = ['judge_model', 'judge_max_chars', 'judge_options'];
const FORM_OPTIONS = ['verdict', 'max_tokens'];

const isUnset = (v: unknown) => v === undefined || v === null || v === '';

/** What to write to the file, or null while the assertion checks nothing: the backend refuses that. */
export function assertionToYaml(spec: Dict): Dict | null {
  const out = Object.fromEntries(Object.entries(spec).filter(([, v]) => !isUnset(v)));
  if (out.judge_options) {
    // Elsewhere null is a value: `temperature: null` means "do not send it" (#176).
    const options = Object.entries(out.judge_options as Dict)
      .filter(([key, v]) => !(FORM_OPTIONS.includes(key) && isUnset(v)));
    if (options.length) out.judge_options = Object.fromEntries(options);
    else delete out.judge_options;
  }
  if (isUnset(out.judge)) for (const key of JUDGE_SETTINGS) delete out[key];
  return ['judge', ...FORM_CHECKS, ...YAML_CHECKS].some((key) => key in out) ? out : null;
}

/** Fields that are set but have no form. */
export function yamlOnlyFields(spec: Dict): string[] {
  return [
    ...YAML_CHECKS.filter((key) => key in spec),
    ...Object.keys((spec.judge_options ?? {}) as Dict).filter((key) => !FORM_OPTIONS.includes(key)),
  ];
}
