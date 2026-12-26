import { render, screen, fireEvent } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { EvalPage } from './EvalPage';

const LIST = '/api/v1/eval/executions';

const exec = (id: string, suite: string, extra = {}) => ({
  id, suite_name: suite, executed_at: '2026-12-22T10:00:00+00:00', readable: true,
  total: 1, passed: 1, failed: 0, no_baseline: 0, total_cost: 0, ...extra,
});
const caseResult = (caseId: string, extra = {}) => ({
  case_id: caseId, verdict: 'pass', run_id: 'r', baseline_run_id: null, similarity: null,
  cost_delta: null, latency_delta_ms: null, violated_thresholds: [], assert_results: [], error: null,
  ...extra,
});
const detail = (id: string, caseId: string) => ({
  id, suite_name: 's', total: 1, failed: 0, cases: [caseResult(caseId)],
});

type Reply = { status?: number; body: unknown };

/** Serves `replies` at the HTTP boundary; tests change it between requests. */
function renderPage(replies: Record<string, Reply>) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const { status = 200, body } = replies[url] ?? { status: 404, body: { error: `no reply for ${url}` } };
    return new Response(JSON.stringify(body), { status });
  }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter><EvalPage /></MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

afterEach(() => vi.unstubAllGlobals());

describe('EvalPage (#177)', () => {
  it('says there are no executions only when the server says so', async () => {
    renderPage({ [LIST]: { body: { executions: [] } } });
    expect(await screen.findByText('No eval executions yet.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows a failed list as an error, and Retry loads it', async () => {
    const replies: Record<string, Reply> = { [LIST]: { status: 500, body: { error: 'store is locked' } } };
    renderPage(replies);
    expect(await screen.findByRole('alert')).toHaveTextContent('store is locked');
    expect(screen.queryByText('No eval executions yet.')).toBeNull();

    replies[LIST] = { body: { executions: [exec('e1', 'nightly')] } };
    replies[`${LIST}/e1`] = { body: detail('e1', 'case-one') };
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('case-one')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('keeps the list and warns when a refresh fails', async () => {
    const replies: Record<string, Reply> = {
      [LIST]: { body: { executions: [exec('e1', 'nightly')] } },
      [`${LIST}/e1`]: { body: detail('e1', 'case-one') },
    };
    const client = renderPage(replies);
    await screen.findByText('case-one');

    replies[LIST] = { status: 500, body: { error: 'store is locked' } };
    void client.refetchQueries({ queryKey: ['eval-executions'] });
    expect(await screen.findByRole('status')).toHaveTextContent(/may be out of date: store is locked/);
    expect(screen.getByText('nightly')).toBeInTheDocument();
    expect(screen.getByText('case-one')).toBeInTheDocument();
  });

  it('marks an unreadable execution and leaves the others usable', async () => {
    renderPage({
      [LIST]: { body: { executions: [
        exec('bad', 'broken-suite', { readable: false, total: null, passed: null, failed: null, no_baseline: null }),
        exec('e1', 'nightly'),
      ] } },
      [`${LIST}/bad`]: { status: 500, body: { error: "Eval result 'bad' cannot be read" } },
      [`${LIST}/e1`]: { body: detail('e1', 'case-one') },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent("Eval result 'bad' cannot be read");
    expect(screen.getByText('unreadable')).toBeInTheDocument();

    fireEvent.click(screen.getByText('nightly'));
    expect(await screen.findByText('case-one')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('EvalPage baselines (#179)', () => {
  const BASELINES = '/api/v1/eval/baselines?suite=nightly';
  const setup = () => {
    const replies: Record<string, Reply> = {
      [LIST]: { body: { executions: [exec('e1', 'nightly')] } },
      [`${LIST}/e1`]: { body: {
        id: 'e1', suite_name: 'nightly', total: 1, failed: 0,
        cases: [caseResult('c1', { run_id: 'run_new', baseline_run_id: 'run_old' })],
      } },
      [BASELINES]: { body: { baselines: [{ case_id: 'c1', run_id: 'run_old' }] } },
      '/api/v1/eval/baselines': { status: 422, body: { error: 'Run is not tagged' } },
    };
    renderPage(replies);
    return replies;
  };
  const posts = () => vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'POST');

  it('blesses a run only after a confirmation, and shows a refusal', async () => {
    const replies = setup();
    fireEvent.click(await screen.findByRole('button', { name: 'c1' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Make baseline' }));
    expect(screen.getByText('Compare future runs with this one instead of run_old?')).toBeInTheDocument();
    expect(posts()).toHaveLength(0);

    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Run is not tagged');

    replies['/api/v1/eval/baselines'] = { body: {} };
    replies[BASELINES] = { body: { baselines: [{ case_id: 'c1', run_id: 'run_new' }] } };
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByText('Current baseline')).toBeInTheDocument();
    expect(screen.getByText(/baseline has changed since this execution/)).toHaveTextContent('run_new');
    expect(JSON.parse(posts()[1][1]!.body as string))
      .toEqual({ suite: 'nightly', case_id: 'c1', run_id: 'run_new' });
  });
});

describe('EvalPage details (#179)', () => {
  const show = async (result: object, listed = {}) => {
    renderPage({
      [LIST]: { body: { executions: [exec('e1', 'nightly', listed)] } },
      [`${LIST}/e1`]: { body: { id: 'e1', suite_name: 'nightly', ...result } },
    });
    return screen.findByRole('region', { name: 'Execution summary' });
  };
  const assertResult = (i: number, type: string, status: string, reason: string) =>
    ({ assert_index: i, type, status, reason });

  it('says why a case failed only on its judge, and tells unknown from failed', async () => {
    const summary = await show({
      total: 1, failed: 1, total_cost: 0.02, judge_cost: 0.005, pass_rate_ci: [0, 0.79],
      cases: [caseResult('c1', {
        verdict: 'fail', run_id: 'run_b', baseline_run_id: 'run_a', cost: 0.02, judge_cost: 0.005,
        assert_results: [
          assertResult(0, 'contains', 'passed', 'found'),
          assertResult(1, 'llm_judge', 'failed', 'No sources are cited'),
          assertResult(2, 'llm_judge', 'unknown', 'Not enough evidence'),
        ],
      })],
    });
    expect(summary).toHaveTextContent('0% (0/1 cases)');
    expect(summary).toHaveTextContent('95% CI 0–79%');
    expect(summary).toHaveTextContent('1 passed, 1 failed, 1 unknown');
    expect(summary).toHaveTextContent('of which judges $0.0050');
    expect(screen.getByText('llm_judge failed: No sources are cited')).toBeInTheDocument();
    expect(screen.getByText('+1 more')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'c1' }));
    expect(screen.getByText('No sources are cited')).toBeInTheDocument();
    expect(screen.getByText('Not enough evidence')).toBeInTheDocument();
    expect(screen.getByText('failed').className).not.toBe(screen.getByText('unknown').className);
    expect(screen.getByRole('link', { name: 'Open run' })).toHaveAttribute('href', '/runs/run_b');
    expect(screen.getByRole('link', { name: 'Compare with baseline' }))
      .toHaveAttribute('href', '/diff?runA=run_a&runB=run_b');

    fireEvent.click(screen.getByRole('button', { name: 'c1' }));
    expect(screen.queryByText('Not enough evidence')).toBeNull();
  });

  it('shows every trial with its own run, and the reliability table', async () => {
    const trial = (n: number, outcome: string, extra = {}) =>
      ({ ...caseResult(''), trial: n, outcome, run_id: `run_${n}`, ...extra });
    const summary = await show({
      total: 1, failed: 1, trials: 2, min_pass_rate: 1, total_trials: 2, trials_passed: 1,
      error_trials: 1, trials_pass_rate_ci: [0.0945, 0.9055],
      reliability: [{ k: 1, pass_at_k: 0.5, pass_hat_k: 0.5 }, { k: 2, pass_at_k: 1, pass_hat_k: 0 }],
      cases: [caseResult('c1', {
        verdict: 'fail', pass_rate: 0.5, pass_rate_ci: [0.0945, 0.9055],
        trials: [trial(1, 'pass'), trial(2, 'error', { run_id: null, error: 'workflow crashed' })],
      })],
    });
    expect(summary).toHaveTextContent('1/2 passed');
    expect(summary).toHaveTextContent('ended in an error, counted as not passed: 1');
    expect(screen.getByRole('table', { name: 'Reliability' })).toHaveTextContent('pass^k0.500.00');
    expect(screen.getByText('1/2 trials passed (50%, 95% CI 9–91%)')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'c1' }));
    expect(screen.getByRole('region', { name: 'Trial 1' }).querySelector('a')).toHaveAttribute('href', '/runs/run_1');
    expect(screen.getByRole('region', { name: 'Trial 2' })).toHaveTextContent('workflow crashed');
    expect(screen.getByRole('region', { name: 'Trial 2' })).toHaveTextContent('No run was recorded');
  });

  it('does not count a missing baseline as a failure, like the CLI', async () => {
    const summary = await show(
      { total: 3, failed: 0, cases: [caseResult('c1', { verdict: 'no_baseline' })] },
      { total: 3, passed: 0, failed: 0, no_baseline: 3 },
    );
    expect(summary).toHaveTextContent('100% (3/3 cases)');
    expect(screen.getByText('100%')).toBeInTheDocument();
  });

  it('shows a result of an old version, without the newer fields', async () => {
    const summary = await show({
      total: 1, failed: 0, total_cost: 0,
      cases: [{
        case_id: 'c1', verdict: 'pass', run_id: 'r', baseline_run_id: null, similarity: null,
        cost_delta: null, latency_delta_ms: null, error: null,
      }],
    });
    expect(summary).not.toHaveTextContent('Trials');
    expect(summary).not.toHaveTextContent('Asserts');
    expect(screen.queryByRole('table', { name: 'Reliability' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'c1' }));
    expect(screen.getByText('No asserts or threshold violations.')).toBeInTheDocument();
  });
});
