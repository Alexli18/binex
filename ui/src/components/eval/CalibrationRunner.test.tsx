import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { CalibrationRunner, type CalibrationJob } from './CalibrationRunner';

const API = '/api/v1/eval';
const job = (over: Partial<CalibrationJob> = {}): CalibrationJob => ({
  id: 'j1', file: 'polite.yaml', split: 'dev', name: 'polite', model: 'm', total: 4, judged: 1,
  status: 'running', error: null, report_id: null, ...over,
});
const estimate = (over: object = {}) => ({
  calls: 4, model: 'gpt-4o-mini', total_tokens: 900, cost: 0.0012, rpm: null, min_minutes: null,
  reasoning: false, file_hash: 'h1', ...over,
});

type Reply = { status?: number; body: unknown };

/** Replies by "METHOD path"; tests change them between requests. */
function show(replies: Record<string, Reply>) {
  const all: Record<string, Reply> = {
    [`GET ${API}/calibration-jobs`]: { body: { jobs: [] } },
    [`GET ${API}/calibration-files`]: { body: { files: [
      { file: 'polite.yaml', name: 'polite', items: { dev: 4, test: 2 } },
      { file: 'broken.yaml', error: 'judge must be a mapping' },
    ] } },
    ...replies,
  };
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    const { status = 200, body } = all[`${options?.method ?? 'GET'} ${url}`];
    return new Response(JSON.stringify(body), { status });
  }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onReport = vi.fn();
  render(<QueryClientProvider client={client}><CalibrationRunner onReport={onReport} /></QueryClientProvider>);
  return { all, client, onReport };
}
const sent = (path: string) => vi.mocked(fetch).mock.calls
  .filter(([url, options]) => url === `${API}${path}` && options?.method === 'POST')
  .map(([, options]) => JSON.parse((options!.body as string | undefined) ?? 'null'));

async function chooseFile() {
  fireEvent.click(screen.getByRole('button', { name: 'New calibration' }));
  fireEvent.change(await screen.findByLabelText('Calibration file'), { target: { value: 'polite.yaml' } });
}

afterEach(() => vi.unstubAllGlobals());

describe('CalibrationRunner (#201)', () => {
  it('shows the price and the minimum duration before it can be started', async () => {
    show({
      [`POST ${API}/calibration-estimate`]: { body: estimate({ rpm: 10, min_minutes: 0.3 }) },
      [`POST ${API}/calibration-jobs`]: { status: 202, body: job() },
    });
    fireEvent.click(screen.getByRole('button', { name: 'New calibration' }));
    expect(await screen.findByText('broken.yaml: judge must be a mapping')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Start and pay/ })).toBeDisabled();

    fireEvent.change(screen.getByLabelText('Calibration file'), { target: { value: 'polite.yaml' } });
    expect(await screen.findByText(/4 judge calls on gpt-4o-mini.*\$0\.0012.*at least 0\.3 min/)).toBeInTheDocument();
    expect(sent('/calibration-jobs')).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: /Start and pay/ }));
    await vi.waitFor(() => expect(sent('/calibration-jobs'))
      .toEqual([{ file: 'polite.yaml', split: 'dev', file_hash: 'h1' }]));
  });

  it('says that the cost is unknown instead of showing $0', async () => {
    show({ [`POST ${API}/calibration-estimate`]: { body: estimate({ cost: null }) } });
    await chooseFile();
    expect(await screen.findByText(/cost unknown/)).not.toHaveTextContent('$');
  });

  it('estimates again when the file changed before the start', async () => {
    const { all } = show({
      [`POST ${API}/calibration-estimate`]: { body: estimate() },
      [`POST ${API}/calibration-jobs`]: { status: 409, body: { error: 'has changed since the estimate' } },
    });
    await chooseFile();
    await screen.findByText(/\$0\.0012/);
    all[`POST ${API}/calibration-estimate`] = { body: estimate({ cost: 0.5, file_hash: 'h2' }) };
    fireEvent.click(screen.getByRole('button', { name: /Start and pay/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent('has changed since the estimate');
    expect(await screen.findByText(/\$0\.5000/)).toBeInTheDocument();
  });

  it('follows a running job, stops it, and opens its report', async () => {
    const { all, client, onReport } = show({
      [`GET ${API}/calibration-jobs`]: { body: { jobs: [job()] } },
      [`POST ${API}/calibration-jobs/j1/stop`]: { body: job({ status: 'stopping' }) },
    });
    expect(await screen.findByText('1 of 4 judged')).toBeInTheDocument();
    all[`GET ${API}/calibration-jobs`] = { body: { jobs: [job({ status: 'stopping', judged: 2 })] } };
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(await screen.findByText('Stopping…')).toBeInTheDocument();
    expect(onReport).not.toHaveBeenCalled();

    all[`GET ${API}/calibration-jobs`] = { body: { jobs: [job({ status: 'stopped', judged: 2, report_id: 'cal_9' })] } };
    await client.invalidateQueries({ queryKey: ['calibration-jobs'] });
    await vi.waitFor(() => expect(onReport).toHaveBeenCalledWith('cal_9'));
    expect(screen.queryByText('2 of 4 judged')).toBeNull();
  });

  it('shows why a job failed', async () => {
    show({ [`GET ${API}/calibration-jobs`]: { body: { jobs: [job({ status: 'failed', error: 'disk full' })] } } });
    expect(await screen.findByRole('alert')).toHaveTextContent('disk full');
  });
});
