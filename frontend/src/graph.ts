// Layered DAG layout: a node's column is the length of its longest dependency chain.
export interface GNode { id: string; key: string; deps: string[]; state: string }
export interface Placed extends GNode { col: number; row: number }

export function layout(nodes: GNode[]): Placed[] {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const depth = new Map<string, number>();
  const visiting = new Set<string>();
  const d = (id: string): number => {
    if (depth.has(id)) return depth.get(id)!;
    if (visiting.has(id)) return 0; // defensive: plans are validated acyclic server-side
    visiting.add(id);
    const n = byId.get(id);
    const v = n && n.deps.length ? 1 + Math.max(...n.deps.filter((x) => byId.has(x)).map(d), -1) : 0;
    visiting.delete(id);
    depth.set(id, v);
    return v;
  };
  const rows = new Map<number, number>();
  return nodes.map((n) => {
    const col = d(n.id);
    const row = rows.get(col) ?? 0;
    rows.set(col, row + 1);
    return { ...n, col, row };
  });
}
