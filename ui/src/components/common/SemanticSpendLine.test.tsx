import { render, screen } from '@testing-library/react';
import { describe, it, expect } from 'vitest';
import { SemanticSpendLine } from './SemanticSpendLine';
import type { SemanticSpend } from '@/hooks/useComparison';

const spend: SemanticSpend = {
  calls: 2,
  prompt_tokens: 900,
  completion_tokens: 300,
  total_tokens: 1200,
  cost: 0.000123,
  model: 'gpt-4o-mini',
};

describe('SemanticSpendLine', () => {
  it('shows calls, model, tokens and the actual cost', () => {
    render(<SemanticSpendLine spend={spend} />);
    const line = screen.getByTestId('semantic-spend');
    expect(line.textContent).toContain('2 judge calls');
    expect(line.textContent).toContain('gpt-4o-mini');
    expect(line.textContent).toContain('1,200 tokens');
    expect(line.textContent).toContain('$0.000123');
  });

  it('never shows an unpriced model as free', () => {
    render(<SemanticSpendLine spend={{ ...spend, calls: 1, cost: null }} />);
    const line = screen.getByTestId('semantic-spend');
    expect(line.textContent).toContain('1 judge call ');
    expect(line.textContent).toContain('cost unknown (unpriced model)');
    expect(line.textContent).not.toContain('$0');
  });

  it('renders nothing without spend', () => {
    const { container } = render(<SemanticSpendLine spend={null} />);
    expect(container.firstChild).toBeNull();
  });
});
