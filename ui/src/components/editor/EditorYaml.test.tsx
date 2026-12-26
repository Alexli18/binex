import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { EditorYaml, type EditorYamlProps } from './EditorYaml';

// Monaco needs a real browser: tests/e2e_playwright/test_visual_editor.py
vi.mock('./monaco/MonacoEditor', () => ({
  default: (props: { value?: string; language?: string; onChange?: (v: string | undefined) => void }) => (
    <textarea
      data-testid="monaco-editor"
      data-language={props.language}
      value={props.value}
      onChange={(e) => props.onChange?.(e.target.value)}
    />
  ),
}));

function makeProps(overrides: Partial<EditorYamlProps> = {}): EditorYamlProps {
  return {
    content: '',
    selectedPath: null,
    onContentChange: vi.fn(),
    ...overrides,
  };
}

describe('EditorYaml', () => {
  it('shows placeholder when no content and no path', () => {
    render(<EditorYaml {...makeProps()} />);
    expect(screen.getByText(/Select a workflow file or press/)).toBeInTheDocument();
    expect(screen.getByText('Cmd+O')).toBeInTheDocument();
  });

  it('renders Monaco editor when selectedPath is set', async () => {
    render(<EditorYaml {...makeProps({ selectedPath: 'test.yaml', content: 'name: test' })} />);
    expect(await screen.findByTestId('monaco-editor')).toBeInTheDocument();
  });

  it('renders Monaco editor when content has text', async () => {
    render(<EditorYaml {...makeProps({ content: 'name: workflow' })} />);
    expect(await screen.findByTestId('monaco-editor')).toBeInTheDocument();
  });

  it('passes YAML content to Monaco', async () => {
    render(<EditorYaml {...makeProps({ content: 'steps:\n  - a', selectedPath: 'x.yaml' })} />);
    const editor = await screen.findByTestId('monaco-editor') as HTMLTextAreaElement;
    expect(editor.value).toBe('steps:\n  - a');
  });
});
