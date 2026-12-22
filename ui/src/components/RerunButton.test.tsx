import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { RerunButton } from './RerunButton';
import type { RunSummary } from '../lib/types';

let variables: { name: string; value: string | null }[];
let started: object[];

beforeEach(() => {
  started = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/v1/runs/r1/variables') return new Response(JSON.stringify({ variables }));
    started.push(JSON.parse(init!.body as string));
    return new Response(JSON.stringify({ run_id: 'new', status: 'running' }), { status: 201 });
  }));
});
afterEach(() => vi.unstubAllGlobals());

function click() {
  const run = { run_id: 'r1', workflow_name: 'w', workflow_path: 'w.yaml', status: 'completed' } as RunSummary;
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route path="/" element={<RerunButton run={run} />} />
          <Route path="/runs/new/live" element={<div>live page</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Re-run' }));
}

describe('RerunButton (#190)', () => {
  it('starts at once when the workflow has no variables', async () => {
    variables = [];
    click();
    expect(await screen.findByText('live page')).toBeInTheDocument();
    expect(started).toEqual([{ workflow_path: 'w.yaml', variables: {} }]);
  });

  it('shows the values of the run, and needs the unknown ones', async () => {
    variables = [{ name: 'topic', value: 'cats' }, { name: 'note', value: '' }, { name: 'lang', value: null }];
    click();
    expect(await screen.findByLabelText('topic')).toHaveValue('cats');
    const run = screen.getByRole('button', { name: 'Run' });
    expect(run).toBeDisabled();
    expect(screen.getAllByText(/is not known/)).toHaveLength(1); // an empty value is a value
    fireEvent.change(screen.getByLabelText('topic'), { target: { value: 'dogs' } });
    fireEvent.change(screen.getByLabelText('lang'), { target: { value: 'en' } });
    fireEvent.click(run);
    await waitFor(() => expect(started).toEqual([
      { workflow_path: 'w.yaml', variables: { topic: 'dogs', note: '', lang: 'en' } },
    ]));
  });
});
