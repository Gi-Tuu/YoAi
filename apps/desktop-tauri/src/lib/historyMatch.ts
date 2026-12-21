import type { ThinkingRecord } from "../types/ipc";

export function matchHistory(history: readonly {role:string; text:string; at?:string}[], log?: ThinkingRecord[]) {
  const groups = new Map<string, ThinkingRecord[]>();
  for (const row of log ?? []) {
    const key = row.input?.trim();
    if (!key) continue;
    const group = groups.get(key);
    if (group) group.push(row);
    else groups.set(key, [row]);
  }
  let question = "";
  return history.map(row => {
    if (row.role === "user") {
      question = row.text.trim();
      return undefined;
    }
    const matches = groups.get(question);
    return matches && nearest(matches, row.at);
  });
}

function nearest(matches: ThinkingRecord[], at?: string) {
  const target = at ? Date.parse(at) : NaN;
  if (Number.isFinite(target)) {
    let best = matches[matches.length - 1];
    let diff = Infinity;
    for (const row of matches) {
      const ts = Date.parse(row.at);
      if (!Number.isFinite(ts)) continue;
      const gap = Math.abs(ts - target);
      if (gap < diff) { diff = gap; best = row; }
    }
    return best;
  }
  return matches[matches.length - 1];
}
