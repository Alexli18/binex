import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { EvalPage } from '@/pages/EvalPage';

const exec = (id: string, day: number, over: object = {}) => ({
  id, suite_name: 'nightly', executed_at: `2026-12-${day}T10:00:00+00:00`, readable: true,
  total: 6, passed: 5, failed: 1, no_baseline: 0, total_cost: 0, ...over,
});
const NEW = exec('eval_new', 22);
const OLD = exec('eval_old', 20);
const OTHER = exec('eval_other', 10, { suite_name: 'weekly' });

const comparison = (over: object = {}) => ({
  suite_name: 'nightly',
  a: { id: 'eval_old', executed_at: OLD.executed_at, passed: 5, total: 6, pass_rate_ci: [0.4365, 0.9699] },
  b: { id: 'eval_new', executed_at: NEW.executed_at, passed: 3, total: 6, pass_rate_ci: [0.1876, 0.8124] },
  paired: 5, both_pass: 1, both_fail: 0, pass_to_fail: ['c3', 'c4', 'c5'], fail_to_pass: ['c6'],
  only_in_a: ['gone'], only_in_b: ['added'], p_value: 0.625, alpha: 0.05, significant: false, ...over,
});

function Where() {
  return <output data-testid="query">{useLocation().search}</output>;
}

/** The page over a fake server: executions by suite, and one reply to /compare. */
function open(query: string, { rows = [NEW, OLD, OTHER], status = 200, compared = comparison() as object } = {}) {
  vi.stubGlobal('fetch', vi.fn(async (raw: string) => {
    const url = new URL(raw, 'http://test');
    if (url.pathname.endsWith('/eval/compare')) {
      return new Response(JSON.stringify(compared), { status });
    }
    if (url.pathname.endsWith('/eval/executions')) {
      const suite = url.searchParams.get('suite');
      const executions = rows.filter((r) => !suite || r.suite_name === suite);
      return new Response(JSON.stringify({ executions }));
    }
    return new Response(JSON.stringify({ id: 'x', suite_name: 's', total: 0, failed: 0, cases: [] }));
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[`/eval${query}`]}><EvalPage /><Where /></MemoryRouter>
    </QueryClientProvider>,
  );
}
const requested = () => vi.mocked(fetch).mock.calls.map(([url]) => String(url));
const compareCalls = () => requested().filter((url) => url.includes('/eval/compare'));
const PAIR = '?tab=compare&a=eval_old&b=eval_new';

afterEach(() => vi.unstubAllGlobals());

describe('ExecutionComparison (#179)', () => {
  it('shows the changed cases and both pass rates for a link with two ids', async () => {
    open(PAIR);
    const summary = await screen.findByRole('region', { name: 'Comparison' });
    expect(compareCalls()).toEqual(['/api/v1/eval/compare?a=eval_old&b=eval_new']);
    expect(summary).toHaveTextContent('A · base (older)83% (5/6 cases)95% CI 44–97%');
    expect(summary).toHaveTextContent('B · compared with A (newer)50% (3/6 cases)95% CI 19–81%');
    const cases = (name: RegExp) =>
      within(screen.getByRole('region', { name })).getAllByRole('listitem').map((li) => li.textContent);
    expect(cases(/^Regressed/)).toEqual(['c3', 'c4', 'c5']);
    expect(cases(/^Improved/)).toEqual(['c6']);
    expect(cases(/^Only in A/)).toEqual(['gone']);
    expect(cases(/^Only in B/)).toEqual(['added']);
    expect(await screen.findByLabelText('Suite')).toHaveValue('nightly');
  });

  it('names no winner when the difference is not shown', async () => {
    open(PAIR);
    const summary = await screen.findByRole('region', { name: 'Comparison' });
    expect(summary).toHaveTextContent('not statistically shown (exact McNemar p = 0.625, not below 0.05)');
    expect(summary).not.toHaveTextContent(/B passes (fewer|more)/);
  });

  it.each([
    [{ pass_to_fail: ['1', '2', '3', '4', '5', '6'], fail_to_pass: [] }, 'B passes fewer cases than A'],
    [{ pass_to_fail: [], fail_to_pass: ['1', '2', '3', '4', '5', '6'] }, 'B passes more cases than A'],
  ])('gives the direction of a significant difference', async (over, text) => {
    open(PAIR, { compared: comparison({ ...over, p_value: 0.03125, significant: true }) });
    const summary = await screen.findByRole('region', { name: 'Comparison' });
    expect(summary).toHaveTextContent(text);
    expect(summary).toHaveTextContent('p = 0.0313, below 0.05');
  });

  it('says so when no case is shared', async () => {
    open(PAIR, { compared: comparison({ paired: 0, pass_to_fail: [], fail_to_pass: [], p_value: 1 }) });
    expect(await screen.findByText(/no cases in common/)).toBeInTheDocument();
  });

  it('warns when A is the newer one, and Swap puts it right', async () => {
    const { a, b } = comparison();
    open('?tab=compare&a=eval_new&b=eval_old', { compared: comparison({ a: b, b: a }) });
    expect(await screen.findByRole('note')).toHaveTextContent('A ran after B');
    expect(screen.getByRole('region', { name: 'Comparison' })).toHaveTextContent('A · base (newer)');
    fireEvent.click(screen.getByRole('button', { name: 'Swap A and B' }));
    expect(screen.getByTestId('query')).toHaveTextContent('a=eval_old&b=eval_new');
  });

  it('shows why the server refused, not an empty comparison', async () => {
    open(PAIR, { status: 422, compared: { error: "cannot compare different suites: 's' vs 'other'" } });
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Could not compare these executions');
    expect(alert).toHaveTextContent("'s' vs 'other'");
    expect(screen.queryByRole('region', { name: 'Comparison' })).toBeNull();
  });

  it('picks two executions of one suite, keeping the choice in the URL', async () => {
    open('?tab=compare');
    await screen.findByRole('option', { name: 'nightly' });
    fireEvent.change(screen.getByLabelText('Suite'), { target: { value: 'nightly' } });
    const a = await screen.findByLabelText(/^A: base/);
    expect(within(a).queryByRole('option', { name: /eval_other/ })).toBeNull();
    fireEvent.change(a, { target: { value: 'eval_old' } });
    const b = screen.getByLabelText(/^B: compared with A/);
    expect(within(b).getByRole('option', { name: /eval_old/ })).toBeDisabled();
    expect(compareCalls()).toEqual([]);
    fireEvent.change(b, { target: { value: 'eval_new' } });
    expect(await screen.findByRole('region', { name: 'Comparison' })).toBeInTheDocument();
    expect(screen.getByTestId('query')).toHaveTextContent('?tab=compare&suite=nightly&a=eval_old&b=eval_new');
  });

  it('takes the older of the last two as A', async () => {
    open('?tab=compare&suite=nightly');
    fireEvent.click(await screen.findByRole('button', { name: 'Last two' }));
    expect(screen.getByTestId('query')).toHaveTextContent('a=eval_old&b=eval_new');
  });

  it('does not offer a comparison with fewer than two readable executions', async () => {
    open('?tab=compare&suite=nightly', { rows: [NEW, { ...OLD, readable: false }] });
    expect(await screen.findByText(/needs two readable executions/)).toHaveTextContent('“nightly” has one');
    expect(screen.queryByLabelText(/^A: base/)).toBeNull();
  });
});

describe('Suite filter (#179)', () => {
  it('lists only the executions of the chosen suite', async () => {
    open('');
    await screen.findByRole('option', { name: 'weekly' });
    expect(screen.getAllByText('nightly', { selector: 'div' })).toHaveLength(2);
    fireEvent.change(screen.getByLabelText('Suite'), { target: { value: 'weekly' } });
    expect(await screen.findByText('weekly', { selector: 'div' })).toBeInTheDocument();
    expect(screen.queryByText('nightly', { selector: 'div' })).toBeNull();
    expect(requested()).toContain('/api/v1/eval/executions?suite=weekly');
    expect(screen.getByTestId('query')).toHaveTextContent('?suite=weekly');
  });
});
