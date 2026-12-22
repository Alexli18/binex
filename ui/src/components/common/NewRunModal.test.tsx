import { useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { NewRunModal } from './NewRunModal';

let variables: { name: string; value: null }[] | null;
let started: object[];

beforeEach(() => {
  started = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/v1/workflows') return new Response(JSON.stringify({ workflows: ['a b.yaml'] }));
    if (url === '/api/v1/runs/variables?workflow_path=a%20b.yaml') {
      return variables
        ? new Response(JSON.stringify({ variables }))
        : new Response(JSON.stringify({ error: 'cannot be loaded' }), { status: 422 });
    }
    started.push(JSON.parse(init!.body as string));
    return new Response(JSON.stringify({ run_id: 'new', status: 'running' }), { status: 201 });
  }));
});
afterEach(() => vi.unstubAllGlobals());

function Page() {
  const [open, setOpen] = useState(true);
  return <NewRunModal open={open} onClose={() => setOpen(false)} />;
}

async function startRun() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <Routes>
          <Route path="/" element={<Page />} />
          <Route path="/runs/new/live" element={<div>live page</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await screen.findByRole('option', { name: 'a b.yaml' });
  fireEvent.change(screen.getByLabelText('Workflow'), { target: { value: 'a b.yaml' } });
  fireEvent.click(screen.getByRole('button', { name: 'Start Run' }));
}

describe('NewRunModal (#193)', () => {
  it('starts at once when the workflow has no variables', async () => {
    variables = [];
    await startRun();
    expect(await screen.findByText('live page')).toBeInTheDocument();
    expect(started).toEqual([{ workflow_path: 'a b.yaml', variables: {} }]);
  });

  it('asks for the variables first', async () => {
    variables = [{ name: 'topic', value: null }];
    await startRun();
    const topic = await screen.findByLabelText('topic');
    const run = screen.getByRole('button', { name: 'Run' });
    expect(run).toBeDisabled();
    expect(started).toEqual([]);
    fireEvent.change(topic, { target: { value: 'cats' } });
    fireEvent.click(run);
    await waitFor(() => expect(started).toEqual([
      { workflow_path: 'a b.yaml', variables: { topic: 'cats' } },
    ]));
  });

  it('shows why a workflow cannot be started', async () => {
    variables = null;
    await startRun();
    expect(await screen.findByRole('alert')).toHaveTextContent('cannot be loaded');
    expect(started).toEqual([]);
  });
});
