import { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AssertionsForm } from './AssertionsForm';
import type { AssertionItem } from '@/lib/assertion-form';

vi.mock('./ModelSelect', () => ({
  ModelSelect: ({ value, onChange }: { value: string; onChange: (m: string) => void }) => (
    <input aria-label="Judge model" value={value} onChange={(e) => onChange(e.target.value)} />
  ),
}));

let current: AssertionItem[];

function show(initial: AssertionItem[]) {
  function Form() {
    const [items, setItems] = useState(initial);
    current = items;
    return <AssertionsForm items={items} onChange={setItems} />;
  }
  render(<Form />);
}
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('AssertionsForm', () => {
  it('sets up a judge', () => {
    show([]);
    fireEvent.click(screen.getByText('+ Judge'));
    expect(screen.getByText(/Not in the file until the rubric/)).toBeInTheDocument();
    type('Rubric', 'Must be polite');
    type('Judge model', 'gpt-4o');
    type('Verdict', 'last');
    type('Max characters', '500');
    type('Max tokens', '900');
    expect(current).toEqual([{ spec: {
      judge: 'Must be polite', judge_model: 'gpt-4o', judge_max_chars: 500,
      judge_options: { verdict: 'last', max_tokens: 900 },
    } }]);
    expect(screen.queryByText(/Not in the file/)).not.toBeInTheDocument();
  });

  it('sets up a plain check, and numbers stay numbers', () => {
    show([]);
    fireEvent.click(screen.getByText('+ Check'));
    type('contains', 'Sources');
    type('Check', 'lacks');
    expect(current[0].spec).toEqual({ lacks: 'Sources' });
    type('Check', 'min_length');
    expect(current[0].spec).toEqual({ min_length: '' });
    type('min length', '20');
    expect(current[0].spec).toEqual({ min_length: 20 });
    type('min length', '-1');
    expect(current[0].spec).toEqual({ min_length: '' });
  });

  it('names the fields it does not show, and keeps them', () => {
    show([{ from: 0, spec: { judge: 'r', cost_max: 1, judge_options: { rpm: 10, max_tokens: 5 } } }]);
    expect(screen.getByText('Also set in the YAML: cost_max, rpm')).toBeInTheDocument();
    type('Max tokens', '');
    expect(current[0].spec).toMatchObject({ cost_max: 1, judge_options: { rpm: 10 } });
  });

  it('says what is checked on a pattern', () => {
    render(<AssertionsForm items={[]} onChange={vi.fn()} onLastStep />);
    expect(screen.getByText(/The output of the last step is checked/)).toBeInTheDocument();
  });

  it('removes the right one', () => {
    show([{ from: 0, spec: { contains: 'a' } }, { from: 1, spec: { contains: 'b' } }]);
    const first = screen.getByRole('group', { name: 'Assertion 1' });
    fireEvent.click(within(first).getByRole('button', { name: 'Remove assertion' }));
    expect(current).toEqual([{ from: 1, spec: { contains: 'b' } }]);
  });
});
