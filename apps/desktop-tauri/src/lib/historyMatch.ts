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
  const used = new Set<ThinkingRecord>();
  let question = "";
  return history.map(row => {
    if (row.role === "user") {
      question = row.text.trim();
      return undefined;
    }
    if (!question) return undefined;
    let matches = groups.get(question);
    if (!matches) {
      for (const [k, rows] of groups) {
        if (question.endsWith("\n用户请求：\n" + k) || k.endsWith("\n用户请求：\n" + question)) {
          matches = rows;
          break;
        }
      }
    }
    const available = (matches ?? []).filter((m) => !used.has(m));
    const best = available.length ? nearest(available, row.at) : undefined;
    if (best) used.add(best);
    return best;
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
  return matches[0];
}
