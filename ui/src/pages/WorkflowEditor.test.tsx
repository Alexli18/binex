import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Toaster } from 'sonner';
import WorkflowEditor from './WorkflowEditor';

vi.mock('@/components/editor/monaco/MonacoEditor', () => ({
  default: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
    <textarea aria-label="yaml" value={value} onChange={(e) => onChange(e.target.value)} />
  ),
}));

const FILE = '/api/v1/workflows/flow.yaml';

/** *get* answers the request for the file, *put* the one that saves it. */
function show(get: () => Promise<Response>, put = () => new Response('{}')) {
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (options?.method === 'PUT') return put();
    return url === FILE ? get() : new Response(JSON.stringify({ workflows: ['flow.yaml'] }));
  }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/editor?file=flow.yaml']}><WorkflowEditor /><Toaster /></MemoryRouter>
    </QueryClientProvider>,
  );
}
const puts = () => vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PUT');
const pressSave = () => fireEvent.keyDown(document, { key: 's', metaKey: true });
const failed = (error: string) => new Response(JSON.stringify({ error }), { status: 422 });

afterEach(() => vi.unstubAllGlobals());

describe('WorkflowEditor: saving', () => {
  it('does not empty a file that is still loading', async () => {
    let arrive: (response: Response) => void = () => {};
    show(() => new Promise((resolve) => { arrive = resolve; }));
    expect(await screen.findByText('Loading workflow...')).toBeInTheDocument();
    pressSave();
    expect(await screen.findByText(/Not saved: flow\.yaml is not loaded/)).toBeInTheDocument();
    expect(puts()).toEqual([]);

    arrive(new Response(JSON.stringify({ path: 'flow.yaml', content: 'name: x' })));
    expect(await screen.findByLabelText('yaml')).toHaveValue('name: x');
    pressSave();
    await vi.waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]?.body).toBe(JSON.stringify({ content: 'name: x' }));
  });

  it('says why a file cannot be opened, and does not save over it', async () => {
    show(async () => failed('not a UTF-8 text file'));
    expect(await screen.findByText(/not a UTF-8 text file/)).toBeInTheDocument();
    pressSave();
    await screen.findByText(/Not saved/);
    expect(puts()).toEqual([]);
  });

  it('opens an empty file', async () => {
    show(async () => new Response(JSON.stringify({ path: 'flow.yaml', content: '' })));
    expect(await screen.findByLabelText('yaml')).toHaveValue('');
  });

  it('says that saving failed', async () => {
    show(async () => new Response(JSON.stringify({ content: 'name: x' })), () => failed('Permission denied'));
    await screen.findByLabelText('yaml');
    pressSave();
    expect(await screen.findByText(/Not saved: Permission denied/)).toBeInTheDocument();
  });
});
