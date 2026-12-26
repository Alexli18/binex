import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { CalibrationReports } from './CalibrationReports';

const row = (over: object = {}) => ({
  id: 'cal_1', name: 'polite', executed_at: '2026-12-22T12:00:00Z', readable: true,
  model: 'gpt-4o-mini', split: 'dev', total: 4, decided: 2, agreement: 0.5, ...over,
});
const report = (over: object = {}) => ({
  id: 'cal_1', name: 'polite', executed_at: '2026-12-22T12:00:00Z', judge_kind: 'node_judge',
  model: 'gpt-4o-mini', split: 'dev', total: 4, decided: 2,
  confusion: { tp: 1, fn: 1, tn: 0, fp: 0 },
  tpr: 0.5, tpr_ci: [0.09, 0.91], tnr: null, tnr_ci: null, agreement: 0.5, agreement_ci: [0.09, 0.91],
  unknown: { pass: 0, fail: 1 }, error: { pass: 1, fail: 0 },
  spend: { calls: 4, retries: 2, cost: null },
  rubric: 'Must be polite', options: { rpm: 10 }, max_chars: null, file: '/x/polite.yaml', file_changed: false,
  items: [
    { id: 'ok', split: 'dev', output: 'Thanks', label: 'pass', judge: 'passed', reason: 'polite' },
    { id: 'differs', split: 'dev', output: 'Sure thing', label: 'pass', judge: 'failed', reason: 'curt' },
    { id: 'odd', split: 'dev', output: 'zzz', label: 'fail', judge: 'unknown', reason: 'unreadable' },
    { id: 'down', split: 'dev', output: 'Hi', label: 'pass', judge: 'error', reason: 'timeout' },
  ],
  ...over,
});

function show(rows: object[], detail: object = report()) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
    url.endsWith('/eval/calibration-jobs') ? { jobs: [] } : url.endsWith('/eval/calibrations') ? { calibrations: rows } : { ...detail, id: url.split('/').pop() },
  ))));
  render(<QueryClientProvider client={new QueryClient()}><CalibrationReports /></QueryClientProvider>);
}
afterEach(() => vi.unstubAllGlobals());

describe('CalibrationReports (#180)', () => {
  it('shows "n/a", not 0%, when no such items were decided', async () => {
    show([row()]);
    const tnr = (await screen.findByText(/TNR/)).parentElement!;
    expect(tnr).toHaveTextContent('n/a');
    expect(tnr).toHaveTextContent('no such items were decided');
    expect(tnr).not.toHaveTextContent('0%');
    expect(screen.getByText(/TPR/).parentElement).toHaveTextContent('50%95% CI 9–91%, n=2');
  });

  it('keeps undecided items apart from disagreements, with the outputs', async () => {
    show([row()]);
    const differ = within(await screen.findByRole('region', { name: 'Disagreements' }));
    expect(differ.getAllByRole('listitem')).toHaveLength(1);
    expect(differ.getByText('Sure thing')).toBeInTheDocument();
    expect(differ.getByText('Judge: curt')).toBeInTheDocument();
    const undecided = within(screen.getByRole('region', { name: 'Not decided' }));
    expect(undecided.getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      expect.stringContaining('odd'), expect.stringContaining('down'),
    ]);
    const cells = within(screen.getByRole('table')).getAllByRole('row').slice(1)
      .map((tr) => within(tr).getAllByRole('cell').map((td) => td.textContent));
    expect(cells).toEqual([['1', '1', '0', '1'], ['0', '0', '1', '0']]);
  });

  it('says what the figures were made with', async () => {
    show([row()], report({ split: 'test', file_changed: true }));
    expect(await screen.findByRole('note')).toHaveTextContent('Do not tune the rubric');
    expect(screen.getByText('Must be polite')).toBeInTheDocument();
    expect(screen.getByText('rpm: 10')).toBeInTheDocument();
    expect(screen.getByText(/changed since this report/)).toBeInTheDocument();
    expect(screen.getByText('unknown', { selector: 'div' })).toBeInTheDocument(); // cost, not $0
  });

  it('opens another report; a damaged one is marked', async () => {
    show([row(), row({ id: 'cal_2', name: 'broken', readable: false })]);
    expect(await screen.findByText('unreadable', { selector: 'span' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /broken/ }));
    expect(screen.getByRole('button', { name: /broken/ })).toHaveAttribute('aria-pressed', 'true');
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/v1/eval/calibrations/cal_2', expect.anything()));
  });

  it('explains how to make the first report', async () => {
    show([]);
    expect(await screen.findByText(/binex eval calibrate/)).toBeInTheDocument();
  });
});
