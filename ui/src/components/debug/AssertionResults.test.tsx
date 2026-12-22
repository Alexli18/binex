import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, it, expect, vi } from 'vitest';
import { AssertionResults } from './AssertionResults';
import { DebugNodeList } from './DebugNodeList';
import type { AssertionResult, DebugNode } from '@/hooks/useAnalysis';

const result = (over: Partial<AssertionResult> = {}): AssertionResult => ({
  name: null, checks: [], status: 'passed', detail: null, rubric: null,
  judge_model: null, judge_asked: null, judge_cost: null, reused_from: null, ...over,
});

const node = (over: Partial<DebugNode> = {}): DebugNode => ({
  node_id: 'n1', status: 'completed', started_at: null, completed_at: null,
  duration_s: 1, error: null, artifacts: [], assertions_declared: true, assertions: [], ...over,
});

const show = (over: Partial<DebugNode>) =>
  render(<MemoryRouter><AssertionResults node={node(over)} /></MemoryRouter>);

describe('AssertionResults', () => {
  it('tells the four statuses apart', () => {
    show({
      assertions: (['passed', 'failed', 'unknown', 'error'] as const)
        .map((status) => result({ status, checks: [`check ${status}`] })),
    });
    const styles = ['passed', 'failed', 'unknown', 'error']
      .map((s) => screen.getByText(s).className);
    expect(new Set(styles).size).toBe(4);
    expect(screen.getByText('1 failed, 1 error, 1 unknown, 1 passed')).toBeInTheDocument();
  });

  it('shows the reason, model and cost of a judge that passed', () => {
    show({ assertions: [result({
      rubric: 'must be polite', detail: 'greets the reader',
      judge_model: 'gpt-4o-mini', judge_asked: true, judge_cost: 0.000012,
    })] });
    expect(screen.getByText('judge: must be polite')).toBeInTheDocument();
    expect(screen.getByText('greets the reader')).toBeInTheDocument();
    expect(screen.getByText('gpt-4o-mini · $0.000012')).toBeInTheDocument();
  });

  it('does not show an unpriced judge as free', () => {
    show({ assertions: [result({ rubric: 'r', judge_model: 'm', judge_asked: true })] });
    expect(screen.getByText('m · no cost recorded')).toBeInTheDocument();
  });

  it('says when the judge was not asked', () => {
    show({ assertions: [result({ status: 'failed', rubric: 'r', judge_model: 'm', judge_asked: false })] });
    expect(screen.getByText(/Judge not asked/)).toBeInTheDocument();
  });

  it('links a reused result to the run that checked it', () => {
    show({ assertions: [result({ reused_from: 'run_1' })] });
    expect(screen.getByRole('link', { name: 'run_1' })).toHaveAttribute('href', '/runs/run_1');
  });

  it('says "not recorded" for an older run, never "passed"', () => {
    show({ assertions: null });
    expect(screen.getByText(/Not recorded/)).toBeInTheDocument();
    expect(screen.queryByText('passed')).not.toBeInTheDocument();
  });

  it('says when the node failed before its assertions', () => {
    show({ status: 'failed', assertions: [] });
    expect(screen.getByText(/Not checked: the node failed before/)).toBeInTheDocument();
  });

  it('shows nothing for a node without assertions', () => {
    show({ assertions_declared: false, assertions: null });
    expect(screen.queryByTestId('assertion-results')).not.toBeInTheDocument();
  });
});

describe('DebugNodeList', () => {
  it('marks only the nodes with recorded results', () => {
    render(<DebugNodeList
      nodes={[
        node({ assertions: [result(), result({ status: 'unknown' })] }),
        node({ node_id: 'n2', assertions_declared: false, assertions: null }),
        node({ node_id: 'n3', assertions: null }),
      ]}
      selectedNodeId={null} errorsOnly={false}
      onSelectNode={vi.fn()} onErrorsOnlyChange={vi.fn()}
    />);
    expect(screen.getAllByRole('img').map((m) => m.getAttribute('aria-label')))
      .toEqual(['Assertions: 1 unknown, 1 passed']);
  });
});
