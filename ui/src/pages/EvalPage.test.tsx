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
const detail = (id: string, caseId: string) => ({
  id, suite_name: 's',
  cases: [{
    case_id: caseId, verdict: 'pass', run_id: 'r', baseline_run_id: null, similarity: null,
    cost_delta: null, latency_delta_ms: null, violated_thresholds: [], error: null,
  }],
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
