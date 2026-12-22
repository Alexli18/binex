import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import yaml from 'js-yaml';
import type { Node } from 'reactflow';
import { describe, expect, it } from 'vitest';
import { applyGraphToYaml, yamlToRfGraph, type WorkflowGraph } from './workflow-graph';

const ALL_FIELDS = readFileSync(join(__dirname, '__fixtures__/all-fields.yaml'), 'utf8');
const EXAMPLES_DIR = join(__dirname, '../../../examples');
const EXAMPLES = readdirSync(EXAMPLES_DIR, { recursive: true, encoding: 'utf8' })
  .filter((f) => /\.ya?ml$/.test(f))
  .map((f) => [f, readFileSync(join(EXAMPLES_DIR, f), 'utf8')] as const)
  .filter(([, text]) => /^nodes:/m.test(text));

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Doc = any;
const load = (text: string) => yaml.load(text) as Doc;

/** Open `text`, let `change` edit the graph the way the canvas does, return the new text. */
function edit(text: string, change: (graph: WorkflowGraph, node: (id: string) => Node) => void): string {
  const graph = yamlToRfGraph(text);
  change(graph, (id) => graph.nodes.find((n) => n.id === id)!);
  return applyGraphToYaml(text, graph);
}

const setConfig = (node: Node, patch: Record<string, unknown>) => {
  node.data.config = { ...node.data.config, ...patch };
};
const connect = (graph: WorkflowGraph, source: string, target: string) =>
  graph.edges.push({ id: `${source}->${target}`, source, target });
const disconnect = (graph: WorkflowGraph, source: string, target: string) => {
  graph.edges = graph.edges.filter((e) => e.source !== source || e.target !== target);
};
const remove = (graph: WorkflowGraph, id: string) => {
  graph.nodes = graph.nodes.filter((n) => n.id !== id);
  graph.edges = graph.edges.filter((e) => e.source !== id && e.target !== id);
};
const drop = (graph: WorkflowGraph, id: string, data: Record<string, unknown>) =>
  graph.nodes.push({ id, position: { x: 0, y: 0 }, data: { label: id, config: {}, ...data } });

describe('no edits', () => {
  it('finds the examples', () => expect(EXAMPLES.length).toBeGreaterThan(30));

  it.each([['all-fields.yaml', ALL_FIELDS] as const, ...EXAMPLES])('%s stays byte for byte', (_, text) => {
    expect(edit(text, () => {})).toBe(text);
  });
});

describe('one edit changes one field', () => {
  it.each([['all-fields.yaml', ALL_FIELDS] as const, ...EXAMPLES])('%s', (_, text) => {
    const id = Object.keys(load(text).nodes)[0];
    const expected = load(text);
    expected.nodes[id].budget = { ...expected.nodes[id].budget, max_cost: 0.25 };
    const out = load(edit(text, (_g, node) => { node(id).data.budget = 0.25; }));
    if (typeof out.nodes[id].budget === 'number') out.nodes[id].budget = { max_cost: out.nodes[id].budget };
    expect(out).toEqual(expected);
  });

  it('keeps every other line, comments included', () => {
    const out = edit(ALL_FIELDS, (_g, node) => setConfig(node('list'), { temperature: 0.9 }));
    expect(out).toBe(ALL_FIELDS.replace('temperature: 0.2', 'temperature: 0.9'));
  });

  it('keeps the alignment of trailing comments, but never changes a prompt for it', () => {
    const text = 'name: a # one\nnodes:\n  x:\n    agent: llm://m    # two\n    outputs: [o]\n';
    expect(edit(text, (_g, node) => { node('x').data.budget = 1; })).toBe(`${text}    budget: 1\n`);
    const prompt = 'Say:\nagent: llm://m # two';
    const out = edit(text, (_g, node) => setConfig(node('x'), { system_prompt: prompt }));
    expect(load(out).nodes.x.system_prompt).toBe(prompt);
  });

  it('undoing an edit restores the text', () => {
    const out = edit(ALL_FIELDS, (_g, node) => {
      setConfig(node('list'), { temperature: 0.9 });
      setConfig(node('list'), { temperature: 0.2 });
    });
    expect(out).toBe(ALL_FIELDS);
  });

  it('keeps an unindented list style', () => {
    const text = 'name: a\nnodes:\n  x:\n    agent: local://echo\n    outputs:\n    - out\n';
    expect(edit(text, (_g, node) => { node('x').data.agent = 'local://other'; }))
      .toBe(text.replace('echo', 'other'));
  });
});

describe('node form', () => {
  it('writes the prompt of LLM and human nodes to system_prompt', () => {
    const text = 'name: a\nnodes:\n  x:\n    agent: llm://m\n    system_prompt: Old\n    outputs: [o]\n  h:\n    agent: human://approve\n    system_prompt: Sure?\n    outputs: [o]\n';
    expect(yamlToRfGraph(text).nodes[1].data.config.prompt_message).toBe('Sure?');
    const out = edit(text, (_g, node) => {
      setConfig(node('x'), { system_prompt: 'New' });
      setConfig(node('h'), { prompt_message: 'Really?' });
    });
    expect(out).toBe(text.replace('Old', 'New').replace('Sure?', 'Really?'));
  });

  it('quotes values that PyYAML would read as something else', () => {
    const text = 'name: a\nnodes:\n  x:\n    agent: llm://m\n    system_prompt: Old\n    outputs: [o]\n';
    expect(edit(text, (_g, node) => setConfig(node('x'), { system_prompt: 'yes' }))).toBe(text.replace('Old', '"yes"'));
  });

  it('writes the budget to the node, clears it, and leaves the dead config key alone', () => {
    const text = 'name: a\nnodes:\n  x:\n    agent: llm://m\n    outputs: [o]\n    config:\n      budget_limit: 3\n';
    const out = edit(text, (_g, node) => { node('x').data.budget = 0.1; });
    expect(load(out).nodes.x).toMatchObject({ budget: 0.1, config: { budget_limit: 3 } });
    expect(edit(out, (_g, node) => { node('x').data.budget = undefined; })).toBe(text);
  });

  it('replaces the only config key without restoring the old one', () => {
    const text = 'name: a\nnodes:\n  x:\n    agent: llm://m\n    outputs: [o]\n    config:\n      max_tokens: 5\n';
    const out = edit(text, (_g, node) => { node('x').data.config = { temperature: 0.4 }; });
    expect(load(out).nodes.x.config).toEqual({ temperature: 0.4 });
    expect(load(edit(text, (_g, node) => { node('x').data.config = {}; })).nodes.x.config).toBeUndefined();
  });

  it('adds and removes tools without touching inline definitions', () => {
    const out = load(edit(ALL_FIELDS, (_g, node) => { node('list').data.tools = ['builtin://fetch_url']; }));
    expect(out.nodes.list.tools).toEqual([{ name: 'lookup', description: 'Look a topic up' }, 'builtin://fetch_url']);
  });

  it('keeps CAO settings and an explicit 30 minute timeout', () => {
    const out = load(edit(ALL_FIELDS, (_g, node) => setConfig(node('review'), { provider: 'q_cli' })));
    expect(out.nodes.review.cao).toEqual({ provider: 'q_cli', timeout_minutes: 30, max_human_prompts: 4 });
    expect(out.nodes.review.config).toBeUndefined();
  });

  it('drops output_field when the format stops being json', () => {
    const text = 'name: a\nnodes:\n  x:\n    agent: cao://p\n    outputs: [o]\n    cao:\n      output_format: json\n      output_field: $.r\n';
    expect(load(edit(text, (_g, node) => setConfig(node('x'), { output_format: 'text' }))).nodes.x.cao)
      .toEqual({ output_format: 'text' });
  });
});

describe('patterns', () => {
  it('edits the model and one step where the backend reads them', () => {
    const out = load(edit(ALL_FIELDS, (_g, node) => {
      const { steps } = node('polish').data.config;
      expect(steps.draft.model).toBe('gpt-4o');
      setConfig(node('polish'), { model: 'm2', steps: { ...steps, draft: { ...steps.draft, prompt: 'P' }, refine: { max_retries: 1 } } });
    }));
    expect(out.nodes.polish).toEqual({
      ...load(ALL_FIELDS).nodes.polish,
      agent: 'llm://m2',
      config: { rounds: 2, steps: { draft: { model: 'llm://gpt-4o', prompt: 'P' }, refine: { max_retries: 1 } } },
    });
  });

  it('moves keys written by older editors when the node is edited', () => {
    const text = 'name: a\nnodes:\n  x:\n    outputs: [o]\n    pattern: critic\n    model: llm://m\n    steps:\n      draft:\n        prompt: P\n';
    expect(load(edit(text, (_g, node) => setConfig(node('x'), { rounds: 2 }))).nodes.x).toEqual({
      outputs: ['o'], pattern: 'critic', agent: 'llm://m', config: { rounds: 2, steps: { draft: { prompt: 'P' } } },
    });
  });
});

describe('graph', () => {
  it('renames a node everywhere it is referenced', () => {
    const out = edit(ALL_FIELDS, (_g, node) => { node('work').data.label = 'notes'; });
    expect(load(out)).toEqual(load(ALL_FIELDS
      .replace('  work:', '  notes:').replace('[work]', '[notes]').replace('target: work', 'target: notes')
      .replace(/\$\{work\./g, '${notes.')));
    expect(load(edit(ALL_FIELDS, (_g, node) => { node('list').data.label = 'topics'; })).nodes.work)
      .toMatchObject({ foreach: 'topics', depends_on: ['topics'], inputs: { topics: '${topics.topics}' } });
  });

  it('swaps two names', () => {
    const out = load(edit(ALL_FIELDS, (_g, node) => {
      node('list').data.label = 'work';
      node('work').data.label = 'list';
    }));
    expect(out.nodes.list).toMatchObject({ foreach: 'work', inputs: { topics: '${work.topics}' } });
  });

  it.each([['', 'no name'], ['work', 'Two nodes']])('refuses the name "%s"', (label, message) => {
    expect(() => edit(ALL_FIELDS, (_g, node) => { node('list').data.label = label; })).toThrow(message);
  });

  it('connecting adds a dependency and an input, and keeps existing inputs', () => {
    const { review } = load(edit(ALL_FIELDS, (g) => connect(g, 'list', 'review'))).nodes;
    expect(review.depends_on).toEqual(['work', 'list']);
    expect(review.inputs).toEqual({ note: '${work.note}', list: '${list.topics}' });
  });

  it('disconnecting removes the dependency and its input, but not the condition', () => {
    const { review } = load(edit(ALL_FIELDS, (g) => disconnect(g, 'work', 'review'))).nodes;
    expect(review.depends_on).toBeUndefined();
    expect(review.inputs).toBeUndefined();
    expect(review.when).toBe('${work.note} != empty');
  });

  it('deleting a node removes what pointed at it, but not conditions', () => {
    const out = load(edit(ALL_FIELDS, (g) => remove(g, 'work')));
    expect(Object.keys(out.nodes)).toEqual(['list', 'review', 'polish']);
    expect(out.nodes.review).toMatchObject({ when: '${work.note} != empty' });
    expect(out.nodes.review.depends_on).toBeUndefined();
  });

  it('a new node may take a deleted node\'s name', () => {
    const out = load(edit(ALL_FIELDS, (g) => {
      remove(g, 'list');
      drop(g, 'list', { agent: 'local://echo', nodeType: 'local' });
      connect(g, 'list', 'work');
    }));
    expect(out.nodes.list).toEqual({ agent: 'local://echo', inputs: { query: '${user.query}' }, outputs: ['output'] });
    expect(out.nodes.work).toMatchObject({ depends_on: ['list'], inputs: { list: '${list.output}' } });
  });

  it('edits a copy when a value is shared through a YAML anchor', () => {
    const text = 'name: a\nnodes:\n  x:\n    agent: llm://m\n    outputs: [o]\n    config: &c\n      temperature: 0.1\n  y:\n    agent: llm://m\n    outputs: [o]\n    config: *c\n';
    const out = load(edit(text, (_g, node) => setConfig(node('y'), { temperature: 0.9 })));
    expect([out.nodes.x.config, out.nodes.y.config]).toEqual([{ temperature: 0.1 }, { temperature: 0.9 }]);
  });
});

describe('new workflow', () => {
  it('writes nodes built from scratch', () => {
    const out = edit('', (g) => {
      drop(g, 'ask', { nodeType: 'llm', agent: 'llm://m', config: { system_prompt: 'Hi' }, budget: 0.5 });
      drop(g, 'judge', { nodeType: 'pattern-critic', agent: 'pattern://critic', config: { model: 'm', steps: { draft: { model: 'n' } } } });
      connect(g, 'ask', 'judge');
    });
    expect(load(out)).toEqual({
      name: 'my-workflow',
      nodes: {
        ask: { agent: 'llm://m', system_prompt: 'Hi', inputs: { query: '${user.query}' }, budget: 0.5, outputs: ['output'] },
        judge: {
          pattern: 'critic', agent: 'llm://m', depends_on: ['ask'], inputs: { ask: '${ask.output}' },
          config: { steps: { draft: { model: 'llm://n' } } }, outputs: ['output'],
        },
      },
    });
  });

  it('stays empty until something is added', () => expect(edit('', () => {})).toBe(''));
});

describe('workflow settings', () => {
  it('changes the schedule and one server, keeps the rest', () => {
    const out = edit(ALL_FIELDS, (g) => {
      g.schedule = '*/5 * * * *';
      g.mcpServers = { ...g.mcpServers, web: { url: 'http://localhost:3000' } };
    });
    const expected = load(ALL_FIELDS);
    expected.schedule = '*/5 * * * *';
    expected.mcp_servers.web = { url: 'http://localhost:3000' };
    expect(load(out)).toEqual(expected);
    expect(out).toContain('# The judge is paid: keep it cheap');
  });

  it('removes the last server and the schedule', () => {
    const out = load(edit(ALL_FIELDS, (g) => { g.schedule = ''; g.mcpServers = {}; }));
    expect(out.schedule).toBeUndefined();
    expect(out.mcp_servers).toBeUndefined();
  });
});

describe('assertions (#181)', () => {
  type Item = { from?: number; spec: Record<string, unknown> };
  const items = (node: Node) => node.data.assertions as Item[];
  const patch = (node: Node, index: number, change: Record<string, unknown>) => {
    node.data.assertions = items(node).map((item, i) =>
      (i === index ? { ...item, spec: { ...item.spec, ...change } } : item));
  };

  it('changes only the edited line; comments and YAML-only options stay', () => {
    const out = edit(ALL_FIELDS, (_g, node) => patch(node('list'), 0, { judge: 'Is it short?' }));
    expect(out).toBe(ALL_FIELDS.replace('Is every topic relevant?', 'Is it short?'));
    const options = edit(ALL_FIELDS, (_g, node) =>
      patch(node('list'), 0, { judge_options: { verdict: undefined, rpm: 10, max_tokens: 900 } }));
    expect(load(options).nodes.list.assertions[0].judge_options).toEqual({ rpm: 10, max_tokens: 900 });
    const withNull = ALL_FIELDS.replace('rpm: 10}', 'temperature: null}');
    const noTemperature = edit(withNull, (_g, node) => patch(node('list'), 0,
      { judge_options: { verdict: undefined, temperature: null } }));
    expect(load(noTemperature).nodes.list.assertions[0].judge_options).toEqual({ temperature: null });
    expect(options).toContain('# free tier');
  });

  it('removes one and keeps the other', () => {
    const out = edit(ALL_FIELDS, (_g, node) => { node('list').data.assertions = [items(node('list'))[1]]; });
    expect(load(out).nodes.list.assertions).toEqual(load(ALL_FIELDS).nodes.list.assertions.slice(1));
    const none = edit(ALL_FIELDS, (_g, node) => { node('list').data.assertions = []; });
    expect(load(none).nodes.list).not.toHaveProperty('assertions');
  });

  it('adds to an existing and to a new node, one per line', () => {
    const added = { spec: { judge: 'Is it polite?', judge_model: '' } };
    const out = edit(ALL_FIELDS, (graph, node) => {
      node('work').data.assertions = [added];
      drop(graph, 'extra', { agent: 'llm://m', nodeType: 'llm', assertions: [added, { spec: { contains: '' } }] });
    });
    expect(load(out).nodes.work.assertions).toEqual([{ judge: 'Is it polite?' }]);
    expect(load(out).nodes.extra.assertions).toEqual([{ judge: 'Is it polite?' }]);
    expect(out).toMatch(/assertions:\n\s+- judge: Is it polite\?\n/);
  });

  it('never writes an assertion the backend would refuse', () => {
    const draft = edit(ALL_FIELDS, (_g, node) => {
      node('list').data.assertions = [...items(node('list')), { spec: { judge: '', judge_model: 'm' } }];
    });
    expect(draft).toBe(ALL_FIELDS);
    // Without a rubric the judge settings are an error, also next to another check
    const text = 'name: a\nnodes:\n  x:\n    agent: llm://m\n    outputs: [o]\n    assertions:\n'
      + '      - { contains: hi, judge: r, judge_model: m, judge_max_chars: 5 }\n';
    const out = edit(text, (_g, node) => patch(node('x'), 0, { judge: '' }));
    expect(load(out).nodes.x.assertions).toEqual([{ contains: 'hi' }]);
  });

  it('does not change another node through a shared anchor', () => {
    const text = 'name: a\nnodes:\n  x:\n    agent: llm://m\n    outputs: [o]\n    assertions: &checks\n'
      + '      - contains: hi\n  y:\n    agent: llm://m\n    outputs: [o]\n    assertions: *checks\n';
    const out = load(edit(text, (_g, node) => patch(node('y'), 0, { contains: 'bye' })));
    expect([out.nodes.x.assertions, out.nodes.y.assertions]).toEqual([[{ contains: 'hi' }], [{ contains: 'bye' }]]);
  });
});
