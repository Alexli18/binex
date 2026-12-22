const X_CENTER = 250;
const Y_START = 50;
const COLUMN = 200;
const ROW = 120;

/**
 * Place nodes in rows by dependency level, so that parallel nodes sit side by side.
 *
 * A row that an edge passes through (a -> c next to a -> b -> c) keeps a free
 * slot for it; otherwise the edge would run behind the node in that row.
 */
export function layoutByLevel(dependencies: Map<string, string[]>): Map<string, { x: number; y: number }> {
  const levels = new Map<string, number>();
  const visiting = new Set<string>();
  const levelOf = (id: string): number => {
    const known = levels.get(id);
    if (known !== undefined) return known;
    if (visiting.has(id)) return -1; // a cycle: the validator reports it, we only need to end
    visiting.add(id);
    const deps = (dependencies.get(id) ?? []).filter((d) => dependencies.has(d));
    const level = Math.max(-1, ...deps.map(levelOf)) + 1;
    visiting.delete(id);
    levels.set(id, level);
    return level;
  };

  const rows: (string | null)[][] = [];
  for (const id of dependencies.keys()) (rows[levelOf(id)] ??= []).push(id);

  const lastUse = new Map<string, number>();
  for (const [id, deps] of dependencies) {
    for (const dep of deps) {
      if (dependencies.has(dep)) lastUse.set(dep, Math.max(lastUse.get(dep) ?? 0, levelOf(id)));
    }
  }
  for (const [id, last] of lastUse) {
    for (let row = levelOf(id) + 1; row < last; row++) rows[row]?.push(null);
  }

  const positions = new Map<string, { x: number; y: number }>();
  rows.forEach((row, level) => row.forEach((id, i) => {
    if (id !== null) {
      positions.set(id, { x: X_CENTER + (i - (row.length - 1) / 2) * COLUMN, y: Y_START + level * ROW });
    }
  }));
  return positions;
}
