import { render, screen, fireEvent } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import GatewayPage from './GatewayPage';

type Reply = { status?: number; body: unknown };

function renderPage(replies: Record<string, Reply>) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const { status = 200, body } = replies[url];
    return new Response(JSON.stringify(body), { status });
  }));
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter><GatewayPage /></MemoryRouter>
    </QueryClientProvider>,
  );
}

const STATUS = '/api/v1/system/gateway';

afterEach(() => vi.unstubAllGlobals());

describe('GatewayPage (#250)', () => {
  it('lists the agents of a running gateway', async () => {
    renderPage({ [STATUS]: { body: {
      status: 'online', message: 'Gateway running at http://127.0.0.1:8421',
      agents: [{ name: 'writer', url: 'http://a:1', status: 'alive', skills: ['write'] }],
    } } });
    const row = await screen.findByTestId('gateway-agent-row-writer');
    expect(row).toHaveTextContent('http://a:1');
    expect(row).toHaveTextContent('alive');
    expect(row).toHaveTextContent('write');
  });

  it('says why the gateway cannot be used or started', async () => {
    renderPage({
      [STATUS]: { body: { status: 'error', message: 'Invalid gateway config: port', agents: [] } },
      '/api/v1/gateway/start': { status: 502, body: { error: 'The gateway stopped: port taken' } },
    });
    expect(await screen.findByText('Invalid gateway config: port')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('gateway-start-btn'));
    expect(await screen.findByRole('alert')).toHaveTextContent('The gateway stopped: port taken');
  });

  it('shows a gateway.yaml with the fields that the gateway reads', async () => {
    renderPage({ [STATUS]: { body: { status: 'offline', message: 'No gateway', agents: [] } } });
    expect(await screen.findByText(/endpoint: http.*8001/)).toHaveTextContent('capabilities: [research');
  });
});
