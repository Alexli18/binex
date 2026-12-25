import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, it, expect, vi } from 'vitest';
import { DebugNodeDetail } from './DebugNodeDetail';
import type { DebugNode, ToolCall } from '@/hooks/useAnalysis';

const call = (over: Partial<ToolCall> = {}): ToolCall => ({
  round: 1, name: 'calculator', arguments: { expression: '2+3' }, result: '5', ...over,
});

// Through the node panel: the section must be where the user looks for it.
const show = (tool_calls: DebugNode['tool_calls']) => {
  const node: DebugNode = {
    node_id: 'n1', status: 'completed', started_at: null, completed_at: null,
    duration_s: 1, error: null, artifacts: [], tool_calls,
  };
  render(<MemoryRouter><DebugNodeDetail node={node} onReplay={vi.fn()} /></MemoryRouter>);
};

describe('ToolCalls', () => {
  it('shows round, name, arguments and result of every call, in order', () => {
    show([call(), call({ round: 2, name: 'fetch_url', arguments: { url: 'http://x' }, result: 'page' })]);
    expect(screen.getByText('Tool calls (2)')).toBeInTheDocument();
    const [first, second] = within(screen.getByTestId('tool-calls')).getAllByRole('listitem');
    expect(within(first).getByText('Round 1')).toBeInTheDocument();
    expect(within(first).getByText('calculator')).toBeInTheDocument();
    expect(within(first).getByLabelText('Arguments')).toHaveTextContent('{ "expression": "2+3" }');
    expect(within(first).getByLabelText('Result')).toHaveTextContent('5');
    expect(within(second).getByText('Round 2')).toBeInTheDocument();
    expect(within(second).getByText('fetch_url')).toBeInTheDocument();
    expect(within(second).getByLabelText('Result')).toHaveTextContent('page');
    expect(screen.queryByText('error')).not.toBeInTheDocument();
    expect(screen.queryByText(/with an error/)).not.toBeInTheDocument();
  });

  it('marks only the failed call and shows its error next to the result', () => {
    show([call(), call({ name: 'nope', result: "Error: Unknown tool 'nope'", error: 'unknown tool' })]);
    expect(screen.getByText('1 with an error')).toBeInTheDocument();
    const [ok, failed] = within(screen.getByTestId('tool-calls')).getAllByRole('listitem');
    expect(within(ok).queryByText('error')).not.toBeInTheDocument();
    expect(within(failed).getByText('error')).toBeInTheDocument();
    expect(within(failed).getByText('unknown tool')).toBeInTheDocument();
    expect(within(failed).getByLabelText('Result')).toHaveTextContent("Error: Unknown tool 'nope'");
  });

  it('tells invalid arguments from empty ones', () => {
    show([call({ arguments: null, error: 'invalid JSON arguments: x' }), call({ arguments: {} })]);
    expect(screen.getByText('Arguments: not a valid JSON object')).toBeInTheDocument();
    expect(screen.getAllByLabelText('Arguments')).toHaveLength(1);
    expect(screen.getByLabelText('Arguments')).toHaveTextContent('{}');
  });

  it('says when the result is empty or was cut', () => {
    show([call({ result: '' }), call({ result: 'x'.repeat(2000), result_truncated: true })]);
    expect(screen.getByText('Result: empty')).toBeInTheDocument();
    expect(screen.getAllByText(/characters of the result were stored/)).toHaveLength(1);
    expect(screen.getByText(/Only the first 2000 characters/)).toBeInTheDocument();
  });

  it('marks the calls of a discarded attempt', () => {
    show([call({ discarded_attempt: 1 }), call()]);
    const [discarded, final] = within(screen.getByTestId('tool-calls')).getAllByRole('listitem');
    expect(within(discarded).getByText('Attempt 1, discarded')).toBeInTheDocument();
    expect(within(final).queryByText(/discarded/)).not.toBeInTheDocument();
  });

  it('links a reused call to the run that made it', () => {
    show([call({ reused_from: 'run_1' }), call()]);
    expect(screen.getAllByText(/Not called again/)).toHaveLength(1);
    expect(screen.getByRole('link', { name: 'run_1' })).toHaveAttribute('href', '/runs/run_1');
  });

  it.each([null, undefined, []])('shows no section for %s', (calls) => {
    show(calls);
    expect(screen.getByText('n1')).toBeInTheDocument();
    expect(screen.queryByTestId('tool-calls')).not.toBeInTheDocument();
  });
});
