import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { toast } from 'sonner';
import RunLive from './RunLive';

class FakeEventSource {
  static last: FakeEventSource;
  listeners: Record<string, (e: MessageEvent) => void> = {};
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() { FakeEventSource.last = this; }
  addEventListener(type: string, fn: (e: MessageEvent) => void) { this.listeners[type] = fn; }
  close() {}
  emit(type: string, data: object, id: string) {
    act(() => this.listeners[type]({ data: JSON.stringify({ type, ...data }), lastEventId: id } as MessageEvent));
  }
}

let runStatus: string;
let cancelReply: { status: number; body: object };
const requests: string[] = [];

beforeEach(() => {
  runStatus = 'running';
  cancelReply = { status: 200, body: { run_id: 'r1', status: 'cancelled' } };
  requests.length = 0;
  vi.stubGlobal('EventSource', FakeEventSource);
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    requests.push(`${init?.method ?? 'GET'} ${url}`);
    if (url.endsWith('/cancel')) return new Response(JSON.stringify(cancelReply.body), { status: cancelReply.status });
    return new Response(JSON.stringify({ run_id: 'r1', status: runStatus }), { status: 200 });
  }));
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

async function renderLive() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={['/runs/r1/live']}>
        <Routes>
          <Route path="/runs/:runId/live" element={<RunLive />} />
          <Route path="/runs/:runId" element={<div>run details</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await screen.findByText('Live: r1');
}

const PROMPT = {
  prompt_id: 'p1', prompt_type: 'input', node_id: 'ask', message: 'What next?', artifacts: [],
};

describe('RunLive (#182)', () => {
  it('cancels from the question dialog, closes it and opens the run', async () => {
    const warning = vi.spyOn(toast, 'warning');
    await renderLive();
    FakeEventSource.last.emit('human:prompt_needed', PROMPT, '1');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel run' }));
    await waitFor(() => expect(requests).toContain('POST /api/v1/runs/r1/cancel'));

    FakeEventSource.last.emit('run:cancelled', { status: 'cancelled' }, '2');
    expect(screen.queryByText('Input Required')).toBeNull();
    expect(warning).toHaveBeenCalledWith('Run cancelled');
    expect(await screen.findByText('run details', {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it('shows why a run cannot be cancelled and stays on the page', async () => {
    const error = vi.spyOn(toast, 'error');
    cancelReply = { status: 409, body: { error: 'not started by this server' } };
    await renderLive();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel Run' }));
    await waitFor(() => expect(error).toHaveBeenCalledWith('Could not cancel: not started by this server'));
    expect(screen.getByRole('button', { name: 'Cancel Run' })).toBeEnabled();
  });

  it('refetches the run when it ends, so that the run page does not send the user back', async () => {
    await renderLive();
    const before = requests.length;
    runStatus = 'failed';
    FakeEventSource.last.emit('run:completed', { status: 'failed' }, '1');
    await waitFor(() => expect(requests.slice(before)).toContain('GET /api/v1/runs/r1'), { timeout: 1000 });
  });

  it('does not reopen an answered question when events are replayed', async () => {
    await renderLive();
    FakeEventSource.last.emit('human:prompt_needed', PROMPT, '1');
    fireEvent.change(screen.getByPlaceholderText('Type your response...'), { target: { value: 'go' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    await waitFor(() => expect(screen.queryByText('Input Required')).toBeNull());
    FakeEventSource.last.emit('human:prompt_needed', PROMPT, '1');
    expect(screen.queryByText('Input Required')).toBeNull();
  });

  it('opens a run that ended without sending events here', async () => {
    runStatus = 'failed';
    await renderLive();
    expect(await screen.findByText('run details', {}, { timeout: 3000 })).toBeInTheDocument();
  });
});
