import { EmptyState } from "./EmptyState";
import { panelId } from "../lib/panels";
import { DesktopPanel } from "./DesktopPanel";
import { Workspace, type Card } from "./Workspace";
import type { SnapshotMsg } from "../types/ipc";

const GOAL_MARKS: Record<string, string> = {
  pending: "○", active: "●", done: "✓", cancelled: "×",
};

export function SideCards({ ready=false,onGoals, snap, extraCards = [], onFilesOpen, toolNotice }: {
  ready?:boolean;
  onGoals?:(id?:string)=>void;
  snap: SnapshotMsg | null;
  extraCards?: Card[];
  onFilesOpen?: (opened: boolean) => void;
  toolNotice?: string;
}) {
  const facts = Object.entries(snap?.facts ?? {});
  const goals = snap?.goals ?? [];
  const completed = goals.filter(g=>g.status==="done").length;
  const stats = snap?.write_stats ?? {};
  const events = Number(stats.events ?? 0);
  const sources = ([["model", "模型"], ["fallback", "规则兜底"], ["supplement", "数字补充"]] as const)
    .filter(([k]) => Number(stats[k] ?? 0) > 0)
    .map(([, label]) => label);

  const tabs: [Card,...Card[]] = [
    {
      id: "facts", title: "个人事实", count: facts.length,
      body: facts.length ? facts.map(([k, v]) => (
        <div key={k} className="side-row">
          <span className="side-key">{k}</span>
          <span className="side-val">{v}</span>
        </div>
      )) : <EmptyState kind="seed" text="还没有个人事实。"/>,
    },
    {
      id: "goals", title: "长期目标", count: goals.length,
      body: <>{onGoals&&<button className="goal-jump" onClick={()=>onGoals()}>打开目标旅程 ↗</button>}{goals.length ? <>
        <div className="goal-overview">
          已完成 {completed} / {goals.length}
          <progress value={completed} max={goals.length} aria-label="目标完成进度" />
        </div>
        {goals.map((g) => (
        <div key={g.id} className="side-row" title={`状态：${g.status} · ID：${g.id}`}>
          <span className="side-mark">{GOAL_MARKS[g.status] ?? "○"}</span>
          {onGoals?<button className="goal-jump" onClick={()=>onGoals(g.id)}>{g.title} {g.steps?.length? (g.status==="done"?g.steps.length:g.checked?.filter(Boolean).length??0)+"/"+g.steps.length:""}</button>:<span className="side-val">{g.title}</span>}
          <small className="goal-state">{{ pending:"待开始", active:"进行中", done:"已完成", cancelled:"已取消" }[g.status] ?? g.status}</small>
        </div>
      ))}</> : <EmptyState kind="seed" text="还没有长期目标。"/>}</>,
    },
    {
      id: "memory", title: "本轮记忆", count: events,
      body: <>
        <div className={events ? "mem-line" : "mem-line dim"}>
          {events ? `本轮记忆 +${events}` : "本轮未写入记忆"}
        </div>
        <div className="mem-src">时间记忆 · {sources.length ? sources.join("、") : "无新增"}</div>
      </>,
    },
  ];
  const cards: Card[] = [
    {id:"memoryHub",title:"记忆",width:360,height:290,body:null,tabs},
    ...tabs.map(tab=>({...tab,dockHidden:true})),
    ...extraCards,
  ];
  if (panelId) {
    const card = cards.find(c=>c.id===panelId);
    return card ? <DesktopPanel card={card} onFilesOpen={onFilesOpen} notice={toolNotice} /> : null;
  }
  return <Workspace today={{snap,ready}} cards={cards} onFilesOpen={onFilesOpen} toolNotice={toolNotice} />;
}
