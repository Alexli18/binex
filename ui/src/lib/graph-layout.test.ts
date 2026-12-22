import { describe, expect, it } from 'vitest';
import { layoutByLevel } from './graph-layout';
import { yamlToRfGraph } from './workflow-graph';

const at = (deps: Record<string, string[]>) => Object.fromEntries(layoutByLevel(new Map(Object.entries(deps))));

describe('layoutByLevel', () => {
  it('puts parallel nodes side by side', () => {
    const p = at({ planner: [], policy: ['planner'], history: ['planner'], reply: ['policy', 'history'] });
    expect(p.policy.y).toBe(p.history.y);
    expect(p.policy.x).toBeLessThan(p.history.x);
    expect(p.planner.x).toBe(p.reply.x);
    expect(p.planner.y).toBeLessThan(p.policy.y);
    expect(p.policy.y).toBeLessThan(p.reply.y);
  });

  it('keeps a chain in one column', () => {
    const p = at({ a: [], b: ['a'], c: ['b'] });
    expect(new Set([p.a.x, p.b.x, p.c.x]).size).toBe(1);
  });

  it('moves a node aside when an edge passes its row', () => {
    const p = at({ a: [], b: ['a'], c: ['a', 'b'] });
    expect(p.a.x).toBe(p.c.x);
    expect(p.b.x).not.toBe(p.a.x);
  });

  it('does not depend on the order in the file', () => {
    expect(at({ c: ['b'], b: ['a'], a: [] })).toEqual(at({ a: [], b: ['a'], c: ['b'] }));
  });

  it('places every node of a cycle and of an unknown dependency', () => {
    const p = at({ a: ['b'], b: ['a'], c: ['missing'], d: ['d'] });
    expect(Object.keys(p).sort()).toEqual(['a', 'b', 'c', 'd']);
    const places = Object.values(p).map(({ x, y }) => `${x},${y}`);
    expect(places.every((s) => !s.includes('NaN'))).toBe(true);
    expect(new Set(places).size).toBe(4);
  });
});

it('the editor graph uses the layout', () => {
  const { nodes } = yamlToRfGraph('nodes:\n  a: {agent: "local://echo"}\n  b: {agent: "local://echo"}\n');
  expect(nodes[0].position.y).toBe(nodes[1].position.y);
  expect(nodes[0].position.x).not.toBe(nodes[1].position.x);
});
