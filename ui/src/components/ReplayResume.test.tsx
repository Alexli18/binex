import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { toast } from 'sonner';
import { ReplayModal } from './ReplayModal';
import { ResumeButton } from './ResumeButton';
import { isResumable } from '../lib/resumable';
import type { RunSummary } from '../lib/types';

vi.mock('./editor/ModelSelect', () => ({
  ModelSelect: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
    <input aria-label="model" value={value} onChange={(e) => onChange(e.target.value)} />
  ),
}));

type Reply = { status: number; body: object };
let replies: Reply[];
let sent: { url: string; body: Record<string, unknown> }[];

beforeEach(() => {
  sent = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    sent.push({ url, body: JSON.parse(init.body as string) });
    const reply = replies.shift()!;
    return new Response(JSON.stringify(reply.body), { status: reply.status });
  }));
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const OK: Reply = { status: 201, body: { run_id: 'new', status: 'running', warnings: [] } };
const conflict = (code: string, nodes?: string[]): Reply =>
  ({ status: 409, body: { error: 'server text', error_code: code, details: nodes && { nodes } } });

function show(element: React.ReactElement) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route path="/" element={element} />
          <Route path="/runs/new/live" element={<div>live page</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const modal = (agent = 'llm://m', prompt: string | undefined = 'old') => (
  <ReplayModal runId="r1" nodeId="b" currentAgent={agent} currentPrompt={prompt} workflowPath="w.yaml" onClose={() => {}} />
);
const run = (extra: Partial<RunSummary> = {}) =>
  ({ run_id: 'r1', status: 'failed', workflow_path: 'w.yaml', ...extra }) as RunSummary;

describe('ReplayModal (#183)', () => {
  it('sends the edited prompt', async () => {
    replies = [OK];
    show(modal());
    fireEvent.change(screen.getByLabelText(/System Prompt/), { target: { value: 'new' } });
    fireEvent.click(screen.getByRole('button', { name: 'Replay from this node' }));
    expect(await screen.findByText('live page')).toBeInTheDocument();
    expect(sent[0].body).toMatchObject({ prompt_swaps: { b: 'new' }, agent_swaps: {}, allow_drift: false });
  });

  it('names the changed node, and replays anyway only when asked', async () => {
    replies = [conflict('workflow_drift', ['a']), OK];
    show(modal());
    fireEvent.click(screen.getByRole('button', { name: 'Replay from this node' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Changed in the workflow file since this run: a.');
    expect(sent).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Replay anyway' }));
    expect(await screen.findByText('live page')).toBeInTheDocument();
    expect(sent[1].body.allow_drift).toBe(true);
  });

  it('sends no prompt for a node that has none', async () => {
    replies = [OK];
    show(modal('local://echo', undefined));
    fireEvent.click(screen.getByRole('button', { name: 'Replay from this node' }));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].body.prompt_swaps).toEqual({});
  });
});

describe('ResumeButton (#183)', () => {
  it.each([
    [{}, true],
    [{ status: 'cancelled' }, true],
    [{ status: 'over_budget' }, true],
    [{ status: 'completed' }, false],
    [{ status: 'running', owned: true }, false],
    [{ status: 'running', owned: false }, true],
    [{ source: 'otel-import' }, false],
    [{ workflow_path: null }, false],
  ])('%o resumable: %s', (extra, expected) => {
    expect(isResumable(run(extra))).toBe(expected);
  });

  it('resumes a failed run at once and shows the warnings', async () => {
    const warning = vi.spyOn(toast, 'warning');
    replies = [{ status: 201, body: { run_id: 'new', warnings: ["Node 'b' differs"] } }];
    show(<ResumeButton run={run()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Resume' }));
    expect(await screen.findByText('live page')).toBeInTheDocument();
    expect(sent[0]).toEqual({ url: '/api/v1/runs/r1/resume', body: {} });
    expect(warning).toHaveBeenCalledWith("Node 'b' differs");
  });

  it('asks before resuming a run marked running, and again about removed nodes', async () => {
    replies = [conflict('topology_changed', ['old_node']), OK];
    show(<ResumeButton run={run({ status: 'running', owned: false })} />);
    fireEvent.click(screen.getByRole('button', { name: 'Resume' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('you pay twice');
    expect(sent).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Resume anyway' }));
    await waitFor(() => expect(screen.getByRole('dialog')).toHaveTextContent('old_node'));
    fireEvent.click(screen.getByRole('button', { name: 'Resume anyway' }));
    expect(await screen.findByText('live page')).toBeInTheDocument();
    expect(sent.map((s) => s.body)).toEqual([{ accept_running: true }, { accept_running: true, force: true }]);
  });

  it('shows a refusal as it is', async () => {
    const error = vi.spyOn(toast, 'error');
    replies = [{ status: 422, body: { error: 'Unknown value of x', error_code: 'resume_refused' } }];
    show(<ResumeButton run={run()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Resume' }));
    await waitFor(() => expect(error).toHaveBeenCalledWith('Could not resume: Unknown value of x'));
  });
});
