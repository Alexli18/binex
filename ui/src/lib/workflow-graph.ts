/**
 * Workflow YAML <-> visual editor graph.
 *
 * The visual editor knows only some workflow fields, so it never rebuilds the
 * document. `applyGraphToYaml` compares the graph with the graph the text would
 * produce and patches just the differences into the text; everything else,
 * comments included, stays as it was written (#178).
 */
import { layoutByLevel } from './graph-layout';
import yaml from 'js-yaml';
import {
  Document, YAMLMap, YAMLSeq, isAlias, isMap, isScalar, isSeq, parseDocument, visit,
  type ToStringOptions,
} from 'yaml';
import type { Edge, Node } from 'reactflow';
import { assertionToYaml, type AssertionItem } from './assertion-form';

type Dict = Record<string, unknown>;

interface StepSpec {
  model?: string;
  prompt?: string;
  max_retries?: number;
}

interface NodeSpecYaml extends Dict {
  agent?: string;
  pattern?: string;
  depends_on?: string[];
  config?: Dict;
  system_prompt?: string;
  inputs?: Dict;
  outputs?: string[];
  tools?: unknown[];
  assertions?: Dict[];
  budget?: number | { max_cost?: number };
  cao?: Dict;
  /** Written by older editor versions; the backend reads `agent` and `config.steps`. */
  model?: string;
  steps?: Record<string, StepSpec>;
}

interface WorkflowYaml extends Dict {
  schedule?: string;
  mcp_servers?: Dict;
  nodes?: Record<string, NodeSpecYaml>;
}

export interface WorkflowGraph {
  nodes: Node[];
  edges: Edge[];
  mcpServers: Dict;
  schedule: string;
}

const NODE_STYLE = {
  llm: '#e8a020', local: '#22d3ee', human: '#22c55e', a2a: '#f472b6', cao: '#f97316', pattern: '#a78bfa',
};

/** CAO settings the node form edits; they live in the node's `cao` block. */
const CAO_FORM_KEYS = new Set(['provider', 'mode', 'output_format', 'output_field', 'timeout_minutes', 'max_human_prompts']);
const STEP_FIELDS = ['model', 'prompt', 'max_retries'] as const;
const REF_RE = /\$\{([\w-]+)(?=\.)/g;

function agentToNodeType(agent: string): { nodeType: string; color: string } {
  if (agent.startsWith('llm://')) return { nodeType: 'llm', color: NODE_STYLE.llm };
  if (agent.startsWith('human://')) {
    return { nodeType: agent.includes('input') ? 'human-input' : 'human-approve', color: NODE_STYLE.human };
  }
  if (agent.startsWith('a2a://')) return { nodeType: 'a2a', color: NODE_STYLE.a2a };
  if (agent.startsWith('cao://')) return { nodeType: 'cao', color: NODE_STYLE.cao };
  return { nodeType: 'local', color: NODE_STYLE.local };
}

const stripLlm = (model?: string) => (model?.startsWith('llm://') ? model.slice(6) : model);
const toLlm = (model: string) => (model.includes('://') ? model : `llm://${model}`);

// ---------------------------------------------------------------------------
// YAML -> graph
// ---------------------------------------------------------------------------

function patternForm(spec: NodeSpecYaml): Dict {
  const steps = (spec.config?.steps ?? spec.steps) as Record<string, StepSpec> | undefined;
  const states = spec.config?.states;
  const model = stripLlm(spec.agent ?? spec.model);
  return {
    ...spec.config,
    ...(model ? { model } : {}),
    ...(steps
      ? { steps: Object.fromEntries(Object.entries(steps).map(([k, s]) => [k, { ...s, ...(s?.model ? { model: stripLlm(s.model) } : {}) }])) }
      : {}),
    ...(Array.isArray(states) ? { states: states.join(',') } : {}),
  };
}

function nodeData(id: string, spec: NodeSpecYaml): Dict {
  const agent = spec.pattern ? `pattern://${spec.pattern}` : (spec.agent ?? 'local://echo');
  const { nodeType, color } = spec.pattern
    ? { nodeType: 'pattern', color: NODE_STYLE.pattern }
    : agentToNodeType(agent);
  const promptKey = nodeType.startsWith('human') ? 'prompt_message' : 'system_prompt';
  const config: Dict = spec.pattern
    ? patternForm(spec)
    : {
        ...spec.config,
        ...(spec.system_prompt ? { [promptKey]: spec.system_prompt } : {}),
        ...spec.cao,
      };
  return {
    label: id,
    nodeType,
    agent,
    config,
    color,
    budget: typeof spec.budget === 'object' ? spec.budget?.max_cost : spec.budget,
    // Inline tool definitions have no form; they stay in the text untouched.
    tools: (spec.tools ?? []).filter((t) => typeof t === 'string'),
    assertions: (spec.assertions ?? []).map((assertion, from): AssertionItem => ({ from, spec: assertion })),
    fromYaml: true,
  };
}

export function yamlToRfGraph(content: string): WorkflowGraph {
  const parsed = (content.trim() ? yaml.load(content) : null) as WorkflowYaml | null;
  const entries = Object.entries(parsed?.nodes ?? {});
  const positions = layoutByLevel(new Map(entries.map(([id, spec]) => [id, spec.depends_on ?? []])));
  return {
    nodes: entries.map(([id, spec]) => ({
      id,
      type: 'editable',
      position: positions.get(id)!,
      data: nodeData(id, spec),
    })),
    edges: entries.flatMap(([id, spec]) =>
      (spec.depends_on ?? []).map((dep) => ({ id: `${dep}->${id}`, source: dep, target: id }))),
    mcpServers: parsed?.mcp_servers ?? {},
    schedule: parsed?.schedule ?? '',
  };
}

// ---------------------------------------------------------------------------
// graph -> YAML
// ---------------------------------------------------------------------------

const same = (a: unknown, b: unknown): boolean => {
  if (a === b) return true;
  if (typeof a !== 'object' || typeof b !== 'object' || !a || !b) return false;
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
  return [...keys].every((k) => same((a as Dict)[k], (b as Dict)[k]));
};

const isUnset = (v: unknown) => v === undefined || v === null || v === '' || Number.isNaN(v);

/** Keep the file's own layout, so that an edit touches as few lines as possible. */
function layoutOf(text: string): ToStringOptions {
  const indent = /^[^\s#-][^\n]*:[ \t]*\n(?:[ \t]*(?:#[^\n]*)?\n)*( +)[^\s#-]/m.exec(text)?.[1].length;
  return {
    lineWidth: 0,
    indent: indent ?? 2,
    indentSeq: !/^( *)[^\s#-][^\n]*:[ \t]*\n\1- /m.test(text),
    flowCollectionPadding: /[^$]\{ \S/.test(text),
  };
}

/** The library writes one space before a trailing comment; put the file's own alignment back. */
function realignComments(base: string, text: string): string {
  const collapse = (line: string) => line.replace(/(\S)[ \t]+#/g, '$1 #');
  const aligned = new Map(base.split('\n').filter((l) => collapse(l) !== l).map((l) => [collapse(l), l]));
  const result = text.split('\n').map((line) => aligned.get(line) ?? line).join('\n');
  // A line of a prompt may look like a line with a comment: then leave the text as it is.
  return same(yaml.load(result), yaml.load(text)) ? result : text;
}

class Patcher {
  changed = false;

  constructor(private readonly doc: Document) {}

  /** The map at `key`, created from `inherited` (a YAML merge) or empty if absent. */
  map(parent: YAMLMap, key: string, inherited?: unknown): YAMLMap {
    const current = this.own(parent, key);
    if (isMap(current)) return current;
    return this.put(parent, key, this.doc.createNode(inherited ?? {})) as YAMLMap;
  }

  seq(parent: YAMLMap, key: string, inherited?: unknown): YAMLSeq {
    const current = this.own(parent, key);
    if (isSeq(current)) return current;
    const created = this.doc.createNode(inherited ?? []) as YAMLSeq;
    created.flow = true;
    return this.put(parent, key, created) as YAMLSeq;
  }

  create(value: Dict): unknown {
    return this.doc.createNode(value);
  }

  set(map: YAMLMap, key: string, value: unknown): void {
    this.changed = true;
    if (isUnset(value)) map.delete(key);
    else if (typeof value === 'object') map.set(key, this.doc.createNode(value));
    else {
      this.own(map, key);
      map.set(key, value);
    }
  }

  /** Replace an alias with its own copy: an edit must not change the anchor's other users. */
  private own(parent: YAMLMap, key: string): unknown {
    const value = parent.get(key, true);
    if (!isAlias(value)) return value;
    const copy = value.resolve(this.doc)?.clone() as { anchor?: string } | undefined;
    if (copy) delete copy.anchor;
    return this.put(parent, key, copy);
  }

  private put(parent: YAMLMap, key: string, value: unknown): unknown {
    this.changed = true;
    parent.set(key, value);
    return value;
  }
}

function editConfig(p: Patcher, map: YAMLMap, spec: NodeSpecYaml, key: string, value: unknown): void {
  p.set(p.map(map, 'config', spec.config), key, value);
}

function editPattern(p: Patcher, map: YAMLMap, spec: NodeSpecYaml, before: Dict, after: Dict): void {
  // Older editor versions wrote these where the backend does not look.
  const legacy = spec.model !== undefined || spec.steps !== undefined;
  if (legacy) {
    map.delete('model');
    map.delete('steps');
  }
  for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) {
    const migrate = legacy && (key === 'model' || key === 'steps');
    if (same(before[key], after[key]) && !migrate) continue;
    const value = after[key];
    if (key === 'model') {
      p.set(map, 'agent', isUnset(value) ? undefined : toLlm(value as string));
    } else if (key === 'states') {
      editConfig(p, map, spec, key, statesList(value));
    } else if (key === 'steps') {
      const written = (spec.config?.steps ?? {}) as Dict;
      const next = (value ?? {}) as Record<string, StepSpec>;
      const prev = (before.steps ?? {}) as Record<string, StepSpec>;
      const steps = p.map(p.map(map, 'config', spec.config), 'steps', written);
      for (const name of new Set([...Object.keys(written), ...Object.keys(next)])) {
        if (!next[name]) {
          p.set(steps, name, undefined);
          continue;
        }
        for (const field of STEP_FIELDS) {
          const v = next[name][field];
          if (name in written && same(prev[name]?.[field], v)) continue;
          if (isUnset(v) && !(name in written)) continue;
          p.set(p.map(steps, name, written[name]), field, field === 'model' && v ? toLlm(v as string) : v);
        }
      }
      if (steps.items.length === 0) editConfig(p, map, spec, 'steps', undefined);
    } else {
      editConfig(p, map, spec, key, value);
    }
  }
}

function statesList(value: unknown): string[] | undefined {
  const states = String(value ?? '').split(',').map((s) => s.trim()).filter(Boolean);
  return states.length ? states : undefined;
}

function editNode(p: Patcher, map: YAMLMap, spec: NodeSpecYaml, before: Dict, after: Dict): void {
  const was = (before.config ?? {}) as Dict;
  const now = (after.config ?? {}) as Dict;

  if (after.nodeType === 'pattern') {
    if (!same(was, now)) editPattern(p, map, spec, was, now);
  } else {
    if (after.agent !== before.agent) p.set(map, 'agent', after.agent);
    for (const key of new Set([...Object.keys(was), ...Object.keys(now)])) {
      if (same(was[key], now[key])) continue;
      if ((key === 'system_prompt' || key === 'prompt_message') && (spec.system_prompt || !(key in (spec.config ?? {})))) {
        p.set(map, 'system_prompt', now[key]);
      } else if (after.nodeType === 'cao' && (key in (spec.cao ?? {}) || CAO_FORM_KEYS.has(key))) {
        const cao = p.map(map, 'cao', spec.cao);
        p.set(cao, key, now[key]);
        // The backend rejects output_field with any other format.
        if (key === 'output_format' && now[key] !== 'json') cao.delete('output_field');
      } else {
        editConfig(p, map, spec, key, now[key]);
      }
    }
  }

  // Only once every key is in: an emptied map would be restored from `spec`.
  for (const block of ['config', 'cao']) {
    const value = map.get(block, true);
    const wasEmpty = Object.keys((spec[block] ?? {}) as Dict).length === 0;
    if (!wasEmpty && isMap(value) && value.items.length === 0) map.delete(block);
  }

  if (!same(before.budget, after.budget)) {
    if (isUnset(after.budget)) p.set(map, 'budget', undefined);
    else if (spec.budget && typeof spec.budget === 'object') p.set(p.map(map, 'budget', spec.budget), 'max_cost', after.budget);
    else p.set(map, 'budget', after.budget);
  }

  if (!same(before.assertions, after.assertions)) {
    editAssertions(p, map, spec, (after.assertions ?? []) as AssertionItem[]);
  }

  const toolsWas = (before.tools ?? []) as string[];
  const toolsNow = (after.tools ?? []) as string[];
  if (!same(toolsWas, toolsNow)) {
    p.changed = true;
    const seq = p.seq(map, 'tools', spec.tools);
    seq.items = seq.items.filter((item) => {
      const uri = isScalar(item) ? item.value : item;
      return typeof uri !== 'string' || toolsNow.includes(uri);
    });
    for (const uri of toolsNow) if (!toolsWas.includes(uri)) seq.add(uri);
    if (seq.items.length === 0) map.delete('tools');
  }
}

function editAssertions(p: Patcher, map: YAMLMap, spec: NodeSpecYaml, items: AssertionItem[]): void {
  const written = spec.assertions ?? [];
  const next = items
    .map(({ from, spec: item }) => ({
      from,
      value: from !== undefined && same(item, written[from]) ? item : assertionToYaml(item),
    }))
    .filter((item): item is { from: number | undefined; value: Dict } => item.value !== null);
  if (same(next.map((item) => item.value), written)) return;

  p.changed = true;
  const seq = p.seq(map, 'assertions', spec.assertions);
  if (!written.length) seq.flow = false;
  const old = [...seq.items];
  seq.items = next.map(({ from, value }) => {
    if (from === undefined) return p.create(value);
    const was = written[from];
    if (same(value, was)) return old[from];
    const item = old[from];
    // An alias or a merged item is shared: give this node its own copy.
    if (!isMap(item) || !Object.keys(was).every((key) => item.has(key))) return p.create(value);
    patchMap(p, item, was, value);
    return item;
  });
  if (seq.items.length === 0) map.delete('assertions');
}

/** Change only the keys that differ; `judge_options` is patched the same way. */
function patchMap(p: Patcher, map: YAMLMap, was: Dict, now: Dict): void {
  for (const key of new Set([...Object.keys(was), ...Object.keys(now)])) {
    if (same(was[key], now[key])) continue;
    if (key === 'judge_options' && was[key] && now[key]) {
      patchMap(p, p.map(map, key, was[key]), was[key] as Dict, now[key] as Dict);
    } else {
      p.set(map, key, now[key]);
    }
  }
}

/** Also updates `spec`, which later steps read as the node's current value. */
function dropDependency(p: Patcher, map: YAMLMap, spec: NodeSpecYaml, source: string): void {
  p.changed = true;
  const deps = p.seq(map, 'depends_on', spec.depends_on);
  deps.items = deps.items.filter((item) => (isScalar(item) ? item.value : item) !== source);
  if (deps.items.length === 0) map.delete('depends_on');
  spec.depends_on = spec.depends_on?.filter((dep) => dep !== source);

  for (const [key, value] of Object.entries(spec.inputs ?? {})) {
    if (typeof value !== 'string') continue;
    const refs = [...value.matchAll(REF_RE)].map((m) => m[1]);
    if (refs.length > 0 && refs.every((ref) => ref === source)) {
      p.map(map, 'inputs', spec.inputs).delete(key);
      delete spec.inputs![key];
    }
  }
  if (spec.inputs && Object.keys(spec.inputs).length === 0) map.delete('inputs');
}

function addDependency(p: Patcher, map: YAMLMap, spec: NodeSpecYaml, source: string, output: string): void {
  p.changed = true;
  p.seq(map, 'depends_on', spec.depends_on).add(source);
  const inputs = p.map(map, 'inputs', spec.inputs);
  const wired = JSON.stringify(inputs.toJSON()).includes(`\${${source}.`);
  if (!wired) inputs.set(inputs.has(source) ? `${source}_${output}` : source, `\${${source}.${output}}`);
}

/** Rename nodes and every reference to them: keys, depends_on, foreach, back_edge, `${node.output}`. */
function renameNodes(p: Patcher, nodesMap: YAMLMap, names: Map<string, string>): void {
  p.changed = true;
  const renameScalar = (value: unknown) => {
    if (isScalar(value) && names.has(String(value.value))) value.value = names.get(String(value.value));
  };
  visit(nodesMap, {
    Scalar(_, scalar) {
      if (typeof scalar.value !== 'string') return;
      const next = scalar.value.replace(REF_RE, (ref, id: string) =>
        (id !== 'user' && id !== 'env' && names.has(id) ? `\${${names.get(id)}` : ref));
      if (next !== scalar.value) scalar.value = next;
    },
  });
  for (const pair of nodesMap.items) {
    renameScalar(pair.key);
    if (!isMap(pair.value)) continue;
    const deps = pair.value.get('depends_on', true);
    if (isSeq(deps)) deps.items.forEach(renameScalar);
    renameScalar(pair.value.get('id', true));
    renameScalar(pair.value.get('foreach', true));
    const backEdge = pair.value.get('back_edge', true);
    if (isMap(backEdge)) renameScalar(backEdge.get('target', true));
  }
}

function newNodeSpec(data: Dict, deps: Array<{ name: string; output: string }>): Dict {
  const spec: Dict = {};
  const config = Object.fromEntries(Object.entries((data.config ?? {}) as Dict).filter(([, v]) => !isUnset(v)));
  if (data.nodeType === 'pattern' || String(data.agent).startsWith('pattern://')) {
    spec.pattern = String(data.agent).replace('pattern://', '');
    if (config.model) spec.agent = toLlm(config.model as string);
    delete config.model;
    if (config.states) config.states = statesList(config.states);
    if (config.steps) {
      config.steps = Object.fromEntries(Object.entries(config.steps as Record<string, StepSpec>).map(([k, s]) =>
        [k, { ...s, ...(s.model ? { model: toLlm(s.model) } : {}) }]));
    }
  } else {
    spec.agent = data.agent ?? 'local://echo';
    const prompt = config.system_prompt ?? config.prompt_message;
    delete config.system_prompt;
    delete config.prompt_message;
    if (prompt) spec.system_prompt = prompt;
  }
  if (deps.length) spec.depends_on = deps.map((d) => d.name);
  spec.inputs = deps.length
    ? Object.fromEntries(deps.map((d) => [d.name, `\${${d.name}.${d.output}}`]))
    : { query: '${user.query}' };
  if (Object.keys(config).length) {
    if (data.nodeType === 'cao') {
      if (config.output_format !== 'json') delete config.output_field;
      spec.cao = config;
    } else spec.config = config;
  }
  if (!isUnset(data.budget)) spec.budget = data.budget;
  if ((data.tools as string[] | undefined)?.length) spec.tools = data.tools;
  const assertions = ((data.assertions ?? []) as AssertionItem[])
    .map((item) => assertionToYaml(item.spec)).filter((item) => item !== null);
  if (assertions.length) spec.assertions = assertions;
  spec.outputs = ['output'];
  return spec;
}

/** Patch into `base` what differs between its own graph and `graph`. */
export function applyGraphToYaml(base: string, graph: WorkflowGraph): string {
  const { nodes, edges } = graph;
  const names = new Map(nodes.map((n) => [n.id, String(n.data.label ?? n.id).trim()]));
  const taken = new Set<string>();
  for (const name of names.values()) {
    if (!name) throw new Error('A node has no name');
    if (taken.has(name)) throw new Error(`Two nodes are named "${name}"`);
    taken.add(name);
  }

  const blank = !base.trim();
  if (blank && nodes.length === 0 && !graph.schedule && Object.keys(graph.mcpServers).length === 0) return base;

  const before = yamlToRfGraph(base);
  const specs = ((blank ? null : yaml.load(base)) as WorkflowYaml | null)?.nodes ?? {};
  // yaml-1.1: the backend reads the file with PyYAML, where a bare `yes` is a boolean.
  const options = { compat: 'yaml-1.1', merge: true } as const;
  const doc = blank ? new Document({ name: 'my-workflow', nodes: {} }, options) : parseDocument(base, options);
  if (doc.errors.length) throw doc.errors[0];
  if (!isMap(doc.contents)) throw new Error('The file is not a workflow');
  const root = doc.contents as YAMLMap;
  const p = new Patcher(doc as Document);
  if (blank) p.changed = true;

  const kept = new Map(nodes.filter((n) => n.data.fromYaml).map((n) => [n.id, n]));
  const added = nodes.filter((n) => !n.data.fromYaml);
  const addedIds = new Set(added.map((n) => n.id));
  const outputOf = (id: string) => (kept.has(id) && specs[id]?.outputs?.[0]) || 'output';
  const sourcesOf = (id: string) => [...new Set(edges.filter((e) => e.target === id).map((e) => e.source))];

  if (nodes.length || before.nodes.length) {
    const nodesMap = p.map(root, 'nodes');
    if (nodesMap.items.length === 0) nodesMap.flow = false;
    const node = (id: string) => p.map(nodesMap, id, specs[id]);

    // Old names first: once nodes are renamed, a name may mean another node.
    for (const { id } of before.nodes) {
      if (!kept.has(id)) {
        p.changed = true;
        nodesMap.delete(id);
      }
    }
    for (const id of kept.keys()) {
      const now = sourcesOf(id).filter((s) => !addedIds.has(s) && (kept.has(s) || !(s in specs)));
      for (const source of new Set(specs[id].depends_on ?? [])) {
        if (!now.includes(source)) dropDependency(p, node(id), specs[id], source);
      }
    }
    const renamed = new Map([...kept.keys()].filter((id) => names.get(id) !== id).map((id) => [id, names.get(id)!]));
    if (renamed.size) renameNodes(p, nodesMap, renamed);

    for (const old of before.nodes) {
      const current = kept.get(old.id);
      if (!current) continue;
      const map = () => p.map(nodesMap, names.get(old.id)!, specs[old.id]);
      if (!same(old.data, { ...current.data, label: old.data.label })) editNode(p, map(), specs[old.id], old.data, current.data);
      for (const source of sourcesOf(old.id)) {
        if (!addedIds.has(source) && specs[old.id].depends_on?.includes(source)) continue;
        if (names.has(source)) addDependency(p, map(), specs[old.id], names.get(source)!, outputOf(source));
      }
    }
    for (const n of added) {
      const deps = sourcesOf(n.id).filter((s) => names.has(s)).map((s) => ({ name: names.get(s)!, output: outputOf(s) }));
      const entry = doc.createNode(newNodeSpec(n.data, deps)) as YAMLMap;
      for (const key of ['depends_on', 'outputs']) {
        const seq = entry.get(key, true);
        if (isSeq(seq)) seq.flow = true;
      }
      p.changed = true;
      nodesMap.set(names.get(n.id)!, entry);
    }
  }

  if (graph.schedule !== before.schedule) p.set(root, 'schedule', graph.schedule);
  if (!same(graph.mcpServers, before.mcpServers)) {
    const servers = p.map(root, 'mcp_servers');
    for (const name of new Set([...Object.keys(before.mcpServers), ...Object.keys(graph.mcpServers)])) {
      if (!same(before.mcpServers[name], graph.mcpServers[name])) p.set(servers, name, graph.mcpServers[name]);
    }
    if (servers.items.length === 0) root.delete('mcp_servers');
  }

  return p.changed ? realignComments(base, doc.toString(layoutOf(base))) : base;
}
