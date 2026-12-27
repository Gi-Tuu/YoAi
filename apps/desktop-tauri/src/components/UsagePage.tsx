/** 运行观察与成本中心：聚合本地 usage.jsonl / security.jsonl，展示 token、调用、
 *  工具耗时、失败率、会话/模型分布和每日预算提醒。数据只读本地文件。 */

import "./ModelDesk.css";
import {DeskAction,useDeskAction} from "./DeskAction";
import { createPortal } from "react-dom";
import { useId, useLayoutEffect, useRef, useCallback, useEffect, useMemo, useState } from "react";
import { ipc } from "../lib/ipc";
import { EmptyState } from "./EmptyState";
import { Notice } from "./Notice";
import { TaskBudgetCard } from "./TaskBudgetCard";
import type { UsageRecentRow, UsageReport } from "../types/ipc";

type WindowKey = "today" | "7d" | "30d" | "all";
const WINDOWS: { id: WindowKey; label: string }[] = [
  { id: "today", label: "今日" },
  { id: "7d", label: "近 7 天" },
  { id: "30d", label: "近 30 天" },
  { id: "all", label: "全部" },
];
const BUDGET_PRESETS = [
  { label: "20 万", value: 200_000 },
  { label: "100 万", value: 1_000_000 },
  { label: "500 万", value: 5_000_000 },
];
const PRICING_KEY = "yoai-usage-pricing-v1";
const STATUS_LABEL: Record<string, string> = {
  done: "完成", success: "完成", ok: "完成",
  failed: "失败", timeout: "超时", cancelled: "已取消", canceled: "已取消",
};

function fmtInt(n: number | undefined | null): string {
  return Math.max(0, Math.round(n ?? 0)).toLocaleString("zh-CN");
}

function fmtCompact(n: number | undefined | null): string {
  const value = Math.max(0, n ?? 0);
  if (value >= 100_000_000) return `${(value / 100_000_000).toFixed(1)} 亿`;
  if (value >= 10_000) return `${(value / 10_000).toFixed(value >= 100_000 ? 0 : 1)} 万`;
  return fmtInt(value);
}

function fmtDuration(ms: number | undefined | null): string {
  const value = Math.max(0, Math.round(ms ?? 0));
  if (value < 1000) return `${value} ms`;
  if (value < 60_000) return `${(value / 1000).toFixed(value < 10_000 ? 1 : 0)} s`;
  const m = Math.floor(value / 60_000);
  const s = Math.round((value % 60_000) / 1000);
  return `${m}m ${s}s`;
}

function fmtPct(v: number | undefined | null): string {
  return `${((v ?? 0) * 100).toFixed(1)}%`;
}

function fmtStamp(ts: string): string {
  if (!ts) return "—";
  const m = ts.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  return m ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : ts.slice(0, 16);
}

type HeatDay=NonNullable<UsageReport["calendar"]>[number];

function HeatTip({day,anchor,id}:{day:HeatDay;anchor:HTMLElement;id:string}){
  const tip=useRef<HTMLDivElement>(null);
  useLayoutEffect(()=>{
    const el=tip.current!;
    function place(){
      const r=anchor.getBoundingClientRect();
      const width=el.offsetWidth,height=el.offsetHeight;
      const x=r.left+r.width/2;
      const y=r.top+r.height/2;
      const left=x+width+24<innerWidth?r.right+10:r.left-width-10;
      el.style.left=Math.max(8,Math.min(innerWidth-width-8,left))+"px";
      el.style.top=Math.max(8,Math.min(innerHeight-height-8,y-height/2))+"px";
    }
    place();
    window.addEventListener("resize",place);
    window.addEventListener("scroll",place,true);
    return ()=>{window.removeEventListener("resize",place);window.removeEventListener("scroll",place,true)};
  },[anchor,day]);
  return createPortal(<div ref={tip} className="heat-tip" role="tooltip" id={id}>
    <header>{day.date}<strong>{fmtInt(day.tokens)} Token</strong></header>
    <small>{day.runs} 轮 · 工具调用 {day.tool_calls} 次</small>
    {([["模型",day.models],["会话",day.sessions]] as const).map(([label,parts])=>parts?.length?
      <section key={label}><small>{label}</small>
        {parts.map((part,i)=><div key={i}><span>{part.label}</span><b>{fmtInt(part.tokens)}</b></div>)}
      </section>:null)}
  </div>,document.body);
}

function Calendar({data,focus,onPick,peak}:{
  data:HeatDay[];focus:HeatDay;onPick:(day:string)=>void;peak:number;
}){
  const tipId=useId();
  const [anchor,setAnchor]=useState<HTMLButtonElement|null>(null);
  useEffect(()=>{
    if(!anchor)return;
    const hide=()=>setAnchor(null);
    const outside=(e:PointerEvent)=>{if(e.target!==anchor)hide()};
    window.addEventListener("pointerdown",outside,true);
    const escape=(e:KeyboardEvent)=>{if(e.key==="Escape"){e.stopImmediatePropagation();hide()}};
    window.addEventListener("wheel",hide,true);
    window.addEventListener("keydown",escape,true);
    return ()=>{window.removeEventListener("pointerdown",outside,true);window.removeEventListener("wheel",hide,true);window.removeEventListener("keydown",escape,true)};
  },[anchor]);
  const offset=(new Date(data[0]!.date+"T00:00:00Z").getUTCDay()+6)%7;
  const weeks=Math.ceil((data.length+offset)/7);
  return <div className="use-calendar" onMouseLeave={()=>setAnchor(null)}>
    {anchor&&<HeatTip day={focus} anchor={anchor} id={tipId}/>}
    <div className="heat-grid" role="group" aria-label="每日 Token 用量" style={{gridTemplateColumns:`20px repeat(${weeks},minmax(0,1fr))`}}>
      {["一","三","五","日"].map((label,i)=><small key={label} style={{gridColumn:1,gridRow:2*i+2}}>{label}</small>)}
      {data.map((d,i)=>{
        const slot=i+offset;
        const col=2+Math.floor(slot/7);
        const month=Number(d.date.slice(5,7));
        const level=peak?Math.min(1,d.tokens/peak):0;
        return <button key={d.date} type="button" tabIndex={focus.date===d.date?0:-1}
          data-month={slot%7===0&&Number(d.date.slice(8))<=7&&col<=weeks?month+"月":undefined}
          aria-label={`${d.date} · ${fmtInt(d.tokens)} token`} aria-pressed={focus.date===d.date}
          style={{gridColumn:col,gridRow:2+slot%7,
            backgroundColor:d.tokens?`color-mix(in srgb,var(--heat) ${18+82*level}%,var(--surface))`:"transparent"}}
          aria-describedby={anchor&&focus.date===d.date?tipId:undefined}
          onMouseEnter={e=>{onPick(d.date);setAnchor(e.currentTarget)}}
          onFocus={e=>{onPick(d.date);setAnchor(e.currentTarget)}} onBlur={()=>setAnchor(null)}
          onClick={e=>{onPick(d.date);setAnchor(e.currentTarget)}}
          onKeyDown={e=>{
            const step:Record<string,number>={ArrowLeft:-7,ArrowRight:7,ArrowUp:-1,ArrowDown:1,Home:-i,End:data.length-1-i};
            const delta=step[e.key];
            if(delta===undefined)return;
            e.preventDefault();
            e.currentTarget.parentElement?.querySelectorAll("button")[Math.max(0,Math.min(data.length-1,i+delta))]?.focus();
          }}/>
      })}
    </div>
    <div className="heat-key"><span>{data[0]!.date} 至 {data[data.length-1]!.date}</span>
      少 <i/> 多
    </div>
  </div>
}

function Trend({daily,calendar}:{daily:UsageReport["daily"];calendar:UsageReport["calendar"]}){
  const [days,setDays]=useState(calendar?.length?0:14);
  const [day,setDay]=useState("");
  const id=useId();
  const data=days===0&&calendar?.length?calendar:daily.slice(-days);
  const focus=data.find(d=>d.date===day)??data[data.length-1];
  const peak=Math.max(0,...data.map(d=>d.tokens));
  const max=peak||1;
  const points=(days?data:[]).map((d,i)=>({
    x:data.length===1?400:32+i*736/(data.length-1),y:180-156*d.tokens/max,d
  }));
  // Horizontal tangents keep the ink ridge within adjacent samples, including zero days.
  const ridge=points.map(({x,y},i)=>{
    const prev=points[i-1];
    if(!prev)return `M${x} ${y}`;
    const half=(x-prev.x)*.4;
    return `C${prev.x+half} ${prev.y} ${x-half} ${y} ${x} ${y}`;
  }).join(" ");
  const sky=points.map(p=>p.x+","+p.y).join(" ");
  return <section className="trend" aria-label="每日用量趋势">
    <header><h3>Token 用量 <small>峰值 {fmtCompact(peak)}</small></h3><div className="work-tabs">
      {!!calendar?.length&&<button aria-current={!days?"true":undefined} onClick={()=>{setDays(0);setDay("")}}>热力图</button>}
      {[7,14].map(n=><button key={n} aria-current={days===n?"true":undefined}
        onClick={()=>{setDays(n);setDay("")}}>近 {n} 天</button>)}
    </div></header>
    {focus&&<p className="trend-readout">{focus.date} · {fmtInt(focus.tokens)} token · {focus.runs} 轮 · 工具 {focus.tool_calls} 次</p>}
    {!days&&focus?<Calendar data={data} focus={focus} peak={peak} onPick={setDay}/>:!points.length?<p>暂无逐日数据</p>:<div className="trend-plot" key={days}>
      <svg viewBox="0 0 800 200" preserveAspectRatio="none" aria-hidden="true">
        <defs><linearGradient id={id} x2="0" y2="1">
          <stop stopColor="currentColor" stopOpacity=".54"/><stop offset="1" stopColor="currentColor" stopOpacity=".02"/>
        </linearGradient>
          <clipPath id={id+"-wash"}><path d={ridge+" V180 H32 Z"}/></clipPath>
        </defs>
        {[24,102,180].map(y=><path key={y} d={`M32 ${y}H768`} stroke="var(--rule)" strokeDasharray="3 6"/>)}
        {points.map(({x,y,d})=>focus===d&&<path key={d.date} d={`M${x} ${y}V180`} stroke="currentColor" strokeDasharray="3 4"/>)}
        <g className="ridge">
          <path d={ridge+" V180 H32 Z"} fill={`url(#${id})`}/>
          <g clipPath={`url(#${id}-wash)`} opacity=".42">
            {[0,1,2].map(i=><path key={i} fill="var(--bg)" d={`M0 ${114+i*25} q110 -33 210 0 t220 0 t200 0 t190 -8 V205 H0 Z`}/>)}
          </g>
          <path d={ridge} fill="none" stroke="currentColor" strokeWidth="5" opacity=".24" filter="url(#ink-edge)"/>
          <path d={ridge} fill="none" stroke="currentColor" strokeWidth="1.6"/>
        </g>
        <g className="star-field" aria-hidden="true" fill="currentColor">
          {Array.from({length:46},(_,i)=><circle key={i} cx={12+(i*197)%772} cy={6+(i*i*37)%164} r={i%4===0?1.1:.7}/>)}
        </g>
        <polyline className="constellation" fill="none" points={sky} stroke="currentColor" strokeWidth="1.5"/>
      </svg>
      {points.map(({x,y,d},i)=><button type="button" key={d.date} aria-pressed={focus===d}
        style={{left:x/8+"%",width:Math.min(8,92/Math.max(1,points.length-1))+"%"}}
        onFocus={()=>setDay(d.date)} onMouseEnter={()=>setDay(d.date)} onClick={()=>setDay(d.date)}
        aria-label={`${d.date} · ${fmtInt(d.tokens)} token`}>
        <i style={{top:y/2+"%",animationDelay:-i*.61+"s"}}/>
        <small>{d.date.slice(5).replace("-","/")}</small>
      </button>)}
    </div>}
  </section>
}

function ModelRing({report}:{report:UsageReport}){
  const [picked,pick]=useState<number|null>(null);
  useEffect(()=>pick(null),[report]);
  const sorted=report.models.filter(m=>m.total_tokens>0).sort((a,b)=>b.total_tokens-a.total_tokens);
  const parts=sorted.slice(0,5).map(m=>({label:m.model_id,tokens:m.total_tokens}));
  if(sorted.length>5)parts.push({label:"其他",tokens:sorted.slice(5).reduce((v,m)=>v+m.total_tokens,0)});
  const total=parts.reduce((v,m)=>v+m.tokens,0);
  const selected=picked===null?undefined:parts[picked];
  const series=(report.calendar??report.daily).slice(-30);
  const peak=Math.max(1,...series.map(d=>d.tokens));
  const spark=series.map((d,i)=>`${i*80/Math.max(series.length-1,1)},${18-16*d.tokens/peak}`).join(" ");
  const pct=(n:number)=>n/total<.001?"<0.1%":(100*n/total).toFixed(1)+"%";
  let start=0;
  return <section className="model-ring" onMouseLeave={()=>pick(null)}>
    <h3>模型用量<small>近 30 天</small></h3>
    {!total?<p>暂无用量</p>:<div className="ring-body">
      <div className="ring-disc">
        <svg viewBox="0 0 120 120" aria-hidden="true">
          {parts.map((m,i)=>{
            const length=m.tokens/total*100;
            const gap=parts.length===1?0:Math.min(.65,length*.1);
            const offset=start;
            start+=length;
            return <circle key={i} cx="60" cy="60" r="51" fill="none" stroke={`var(--part-${i})`} pathLength="100"
              transform="rotate(-90 60 60)" strokeDasharray={`${length-gap} ${100-length+gap}`}
              strokeDashoffset={-offset-gap/2} className={selected?(picked===i?"chosen":"dim"):""}
              onMouseEnter={()=>pick(i)} onMouseLeave={()=>pick(null)} onClick={()=>pick(i)}/>;
          })}
        </svg>
        <div className="ring-center">
          <small>{selected?pct(selected.tokens):"总 Token"}</small>
          <strong>{fmtCompact(selected?.tokens??total)}</strong>
          {selected?<span>{selected.label}</span>:<svg viewBox="0 0 80 20" aria-label={`近 ${series.length} 天趋势`}>
            <polyline points={spark} fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round"/>
          </svg>}
        </div>
      </div>
      <div className="ring-list">{parts.map((m,i)=><button key={i} title={m.label+" · "+fmtInt(m.tokens)+" Token"}
        aria-label={m.label+" · "+fmtInt(m.tokens)+" Token · "+pct(m.tokens)}
        aria-pressed={picked===i} onFocus={()=>pick(i)} onBlur={()=>pick(null)}
        onMouseEnter={()=>pick(i)} onClick={()=>pick(i)} onKeyDown={e=>{if(e.key==="Escape"){e.stopPropagation();pick(null)}}}>
        <i style={{background:`var(--part-${i})`}}/><span>{m.label}</span><b>{pct(m.tokens)}</b>
      </button>)}</div>
    </div>}
  </section>
}

function Ranking({title,rows}:{title:string;rows:{id:string;label:string;tokens:number;open?():void}[]}){
  const sorted=[...rows].sort((a,b)=>b.tokens-a.tokens);
  return <section className="token-rank"><h3>{title}<small>近 30 天</small></h3>
    {!rows.length&&<p>暂无记录</p>}
    {sorted.slice(0,5).map(r=><div key={r.id} title={r.label}>
      {r.open?<button className="usage-link" onClick={r.open}>{r.label}</button>:<span>{r.label}</span>}
      <b>{fmtCompact(r.tokens)}</b>
      <i style={{width:100*r.tokens/Math.max(1,sorted[0]!.tokens)+"%"}}/>
    </div>)}
  </section>
}

function readPricing(): { input: string; output: string } {
  try {
    const raw = JSON.parse(localStorage.getItem(PRICING_KEY) ?? "null");
    if (raw && typeof raw === "object") {
      return { input: String(raw.input ?? ""), output: String(raw.output ?? "") };
    }
  } catch { /* 坏值回落空 */ }
  return { input: "", output: "" };
}

function StatusTag({ row }: { row: Pick<UsageRecentRow, "status" | "bucket"> }) {
  const tone = row.bucket === "done" ? "ok" : row.bucket === "failed" ? "bad" : "muted";
  return (
    <span className={`usage-status is-${tone}`}>
      {STATUS_LABEL[row.status] ?? (row.status || "未知")}
    </span>
  );
}

export function UsagePage({ onOpenSession }: { onOpenSession?: (sessionId: string) => void }) {
  const {begin,finish,phase}=useDeskAction();
  const requested=useRef<number|null>(null);
  const [report, setReport] = useState<UsageReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [win, setWin] = useState<WindowKey>("today");
  const [notice, setNotice] = useState("");
  const [budgetDraft, setBudgetDraft] = useState<string | null>(null);
  const budgetBusy=phase==="budget:wait";
  useEffect(()=>{
    if(!budgetBusy&&requested.current!==null){
      requested.current=null;
      setNotice("未收到预算回执，请刷新后核对。");
    }
  },[budgetBusy]);
  const [pricing, setPricing] = useState(readPricing);

  const refresh = useCallback(() => {
    setLoading(true);
    void ipc.getUsage().catch(e=>{finish("refresh",false);setLoading(false);setNotice(String(e))});
  }, [finish]);

  useEffect(()=>{
    if(!loading)return;
    const timer=window.setTimeout(()=>{
      setLoading(false);
      finish("refresh",false);
      setNotice("读取用量超时，请重试。");
    },15000);
    return ()=>window.clearTimeout(timer);
  },[loading,finish]);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "usage.state") {
        finish("refresh");
        if(requested.current!==null){
          const value=requested.current;
          requested.current=null;
          const ok=m.report.budget.daily_token_limit===value;
          finish("budget",ok);
          if(!ok)setNotice("返回的预算与提交值不同，请刷新后核对。");
          if(ok){
            setBudgetDraft(value>0?String(value):"");
            setNotice(value>0?`已设每日预算 ${fmtInt(value)} token`:"已关闭每日 token 预算提醒");
          }
        }
        setReport(m.report);
        setLoading(false);
        setBudgetDraft((prev) => prev === null ? String(m.report.budget.daily_token_limit || "") : prev);
      }
    });
    refresh();
    return off;
  }, [refresh,finish]);

  useEffect(() => {
    try { localStorage.setItem(PRICING_KEY, JSON.stringify(pricing)); } catch { /* 忽略 */ }
  }, [pricing]);

  const summary = report?.windows[win] ?? null;
  const budget = report?.budget;
  const [details,setDetails]=useState(false);
  const [editing,setEditing]=useState(false);
  const prices = useMemo(() => {
    const input = Number(pricing.input);
    const output = Number(pricing.output);
    return {
      input: Number.isFinite(input) && input > 0 ? input : 0,
      output: Number.isFinite(output) && output > 0 ? output : 0,
    };
  }, [pricing]);
  const hasPrice = prices.input > 0 || prices.output > 0;
  const today=report?.windows.today;
  function estimate(period:typeof today){
    if(!period||!hasPrice)return "未设单价";
    const cost=(period.prompt_tokens*prices.input+period.completion_tokens*prices.output)/1_000_000;
    return cost>0&&cost<.01?"< 0.01":cost.toFixed(2);
  }

  const saveBudget = (raw?: number) => {
    const value = raw ?? Math.max(0, Math.floor(Number(budgetDraft ?? "0") || 0));
    if(requested.current!==null||loading)return;
    setNotice("");
    begin("budget");
    requested.current=value;
    void ipc.setUsageBudget(value).catch((err) => {
      requested.current=null;
      finish("budget",false);
      setNotice(`保存预算失败：${err instanceof Error ? err.message : String(err)}`);
    });
  };

  if (!report && loading) {
    return (
      <div className="usage-page">
        <header className="usage-head">
          <div>
            <h2>用量</h2>
            <p>用量与成本中心 · 只读本地运行日志</p>
          </div>
        </header>
        <EmptyState loading text="正在读取本地用量记录…" />
      </div>
    );
  }

  if (!report) {
    return (
      <div className="usage-page">
        <header className="usage-head">
          <div>
            <h2>用量</h2>
            <p>用量与成本中心 · 只读本地运行日志</p>
          </div>
          <button type="button" onClick={()=>{begin("refresh");refresh()}} disabled={loading||budgetBusy}><DeskAction name="refresh" phase={phase}/>{loading ? "载入中…" : "刷新"}</button>
        </header>
        <Notice kind="error">读取用量失败，请确认后台运行时仍在运行后重试。</Notice>
      </div>
    );
  }

  const totalRuns = report.windows.all.runs;
  const selectedLabel = WINDOWS.find((w) => w.id === win)?.label ?? "今日";
  const budgetRatio = budget && budget.daily_token_limit > 0
    ? Math.min(100, Math.round(budget.ratio * 100)) : 0;

  return (
    <div className="usage-page">
      <header className="usage-head">
        <div>
          <h2>用量</h2>
          <p>
            更新于 {fmtStamp(report.generated_at)} · 数据只保存在本机
          </p>
        </div>
        <button type="button" onClick={()=>{begin("refresh");refresh()}} disabled={loading||budgetBusy}><DeskAction name="refresh" phase={phase}/>{loading ? "载入中…" : "刷新"}</button>
      </header>

      {notice && <Notice kind="info" onClose={() => setNotice("")}>{notice}</Notice>}

      {totalRuns === 0 ? (
        <>
          <EmptyState
            text="还没有运行用量记录。"
            hint="完成一轮对话后，这里会显示 token、模型调用、工具耗时、失败率和预算提醒。"
          />
          <div className="usage-overview">
            <button className="budget-toggle" aria-expanded={editing} onClick={()=>setEditing(!editing)}>
              {editing ? "收起设置 ↑" : "预算与单价 ↓"}
            </button>
            {editing && <TaskBudgetCard />}
          </div>
        </>
      ) : (
        <>
          <div className="work-tabs" role="group" aria-label="用量视图">
            <button aria-current={!details?"page":undefined} onClick={()=>setDetails(false)}>概览</button>
            <button aria-current={details?"page":undefined} onClick={()=>setDetails(true)}>运行详情</button>
          </div>
          {!details?<div className="usage-overview">
            <div className="usage-today">
              <div><span>今日 Token</span><b title={fmtInt(today?.total_tokens)}>{fmtCompact(today?.total_tokens)}</b></div>
              <div><span>今日预估费用</span><b>{estimate(today)}</b></div>
              <div><span>今日剩余预算</span><b>{budget?.daily_token_limit?fmtCompact(budget.remaining):"未设上限"}</b>
                {budget&&budget.daily_token_limit>0&&<small>{budget.state==="over"?"已超出":budget.state==="warn"?"接近上限":"已用"} · {Math.round(budget.ratio*100)}%</small>}
              </div>
            </div>
            <button className="budget-toggle" aria-expanded={editing} onClick={()=>setEditing(!editing)}>
              {editing?"收起设置 ↑":"预算与单价 ↓"}
            </button>
            {editing&&<>
          <div className="usage-two-col">
            <section className="usage-card">
              <div className="usage-card-head">
                <h3>每日 token 预算</h3>
                <span className={`usage-budget-state is-${budget?.state ?? "off"}`}>
                  {!budget || budget.state === "off" ? "未开启"
                    : budget.state === "over" ? "已超出"
                    : budget.state === "warn" ? "接近上限" : "正常"}
                </span>
              </div>
              {budget && budget.daily_token_limit > 0 ? (
                <>
                  <div className="usage-budget-numbers">
                    <b>{fmtCompact(budget.used_today)}</b>
                    <span>/ {fmtCompact(budget.daily_token_limit)} token</span>
                    <em>{budgetRatio}%</em>
                  </div>
                  <div className="usage-budget-bar" title={`今日已用 ${fmtInt(budget.used_today)} / ${fmtInt(budget.daily_token_limit)}`}>
                    <span style={{ width: `${budgetRatio}%` }} />
                  </div>
                  <p className="usage-budget-note">
                    {budget.state === "over"
                      ? "今日 token 已超出预算上限，建议检查是否有长任务或重复调用。"
                      : budget.state === "warn"
                        ? `已用超过 80%，今日剩余约 ${fmtCompact(budget.remaining ?? 0)} token。`
                        : `今日剩余约 ${fmtCompact(budget.remaining ?? 0)} token。`}
                  </p>
                </>
              ) : (
                <p className="usage-budget-note">
                  还没有设置每日 token 预算。填一个上限后，今日用量达到 80% 会提醒，超出会标红。
                </p>
              )}
              <div className="usage-budget-edit">
                <input
                  type="number" min={0} step={100000} inputMode="numeric"
                  aria-label="每日 token 预算" disabled={budgetBusy}
                  placeholder="不设上限"
                  value={budgetDraft ?? ""}
                  onChange={(e) => setBudgetDraft(e.target.value)}
                />
                <button type="button" className="primary" disabled={budgetBusy||loading}
                        onClick={() => saveBudget()}>
                  <DeskAction name="budget" phase={phase}/>{budgetBusy ? "保存中…" : "保存上限"}
                </button>
              </div>
              <div className="usage-presets">
                {BUDGET_PRESETS.map((p) => (
                  <button key={p.value} type="button" disabled={budgetBusy||loading}
                          onClick={() => saveBudget(p.value)}>
                    {p.label}
                  </button>
                ))}
                <button type="button" disabled={budgetBusy||loading} onClick={() => saveBudget(0)}>
                  不限
                </button>
              </div>
            </section>

            <section className="usage-card">
              <div className="usage-card-head">
                <h3>费用估算</h3>
                <span className="usage-card-meta">手动填单价 · 不自动扣款</span>
              </div>
              <p className="usage-budget-note">
                所有模型按同一组每百万 Token 单价估算，币种跟随填写的单价。留空的一项按 0 计算。
              </p>
              <div className="usage-price-grid">
                <label>
                  <span>输入单价 / 1M token</span>
                  <input type="number" min={0} step="0.01" inputMode="decimal"
                         placeholder="例如 0.5" value={pricing.input}
                         onChange={(e) => setPricing({ ...pricing, input: e.target.value })} />
                </label>
                <label>
                  <span>输出单价 / 1M token</span>
                  <input type="number" min={0} step="0.01" inputMode="decimal"
                         placeholder="例如 2" value={pricing.output}
                         onChange={(e) => setPricing({ ...pricing, output: e.target.value })} />
                </label>
              </div>
            </section>
          </div>
          <TaskBudgetCard />
            </>}
            <Trend daily={report.daily??[]} calendar={report.calendar}/>
            <div className="usage-ranks">
              <ModelRing report={report}/>
              <Ranking title="会话用量" rows={report.sessions.map(s=>({id:s.session_id,label:s.session_name||s.session_id,tokens:s.total_tokens,
                open:onOpenSession&&s.session_id&&s.session_id!=="unknown"?()=>onOpenSession(s.session_id):undefined}))}/>
            </div>
          </div>:<>
          <div className="usage-toolbar">
            <div className="usage-windows" role="tablist" aria-label="统计时间范围">
              {WINDOWS.map((w) => (
                <button key={w.id} type="button" role="tab" aria-selected={win === w.id}
                        className={`usage-window${win === w.id ? " is-active" : ""}`}
                        onClick={() => setWin(w.id)}>
                  {w.label}
                </button>
              ))}
            </div>
            <span className="usage-window-note">
              {hasPrice&&`预估费用 ${estimate(summary??undefined)} · `}{selectedLabel} · {summary ? `${summary.runs} 轮运行` : "—"}
            </span>
          </div>

          {summary && (
            <div className="usage-summary">
              <div className="usage-stat usage-stat-wide">
                <span>TOKEN · {selectedLabel}</span>
                <b>{fmtCompact(summary.total_tokens)}</b>
                <small>输入 {fmtCompact(summary.prompt_tokens)} · 输出 {fmtCompact(summary.completion_tokens)}</small>
              </div>
              <div className="usage-stat">
                <span>模型调用</span>
                <b>{fmtInt(summary.model_calls)}</b>
                <small>平均 {fmtInt(summary.avg_tokens)} token / 轮</small>
              </div>
              <div className="usage-stat">
                <span>工具调用</span>
                <b>{fmtInt(summary.tool_calls)}</b>
                <small>
                  工具耗时 {fmtDuration(summary.tool_duration_ms)}
                  {summary.tool_failures > 0 ? ` · 失败 ${summary.tool_failures}` : ""}
                </small>
              </div>
              <div className={`usage-stat${summary.failure_rate >= 0.25 ? " is-bad" : ""}`}>
                <span>失败率</span>
                <b>{fmtPct(summary.failure_rate)}</b>
                <small>完成 {summary.done} · 失败 {summary.failed} · 取消 {summary.cancelled}</small>
              </div>
              <div className="usage-stat">
                <span>平均耗时</span>
                <b>{fmtDuration(summary.avg_duration_ms)}</b>
                <small>会话 {summary.sessions} · 模型 {summary.models}</small>
              </div>
            </div>
          )}

          <section className="usage-section">
            <div className="usage-section-head">
              <h3>模型分布 · 近 30 天</h3>
              <span>{report.models.length} 个模型</span>
            </div>
            {report.models.length === 0 ? (
              <EmptyState text="近 30 天还没有按模型记录。" />
            ) : (
              <div className="usage-table-wrap">
                <table className="usage-table">
                  <thead>
                    <tr>
                      <th>模型</th><th>轮次</th><th>token（入 / 出）</th>
                      <th>工具</th><th>平均耗时</th><th>最近使用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.models.map((m) => (
                      <tr key={m.model_id}>
                        <td className="usage-mono" title={m.model_id}>{m.model_id}</td>
                        <td>{m.runs}<small> · {m.failed ? `失败 ${m.failed}` : `完成 ${m.done}`}</small></td>
                        <td>
                          <b>{fmtCompact(m.total_tokens)}</b>
                          <small>{fmtCompact(m.prompt_tokens)} / {fmtCompact(m.completion_tokens)}</small>
                        </td>
                        <td>{fmtInt(m.tool_calls)}</td>
                        <td>{fmtDuration(m.avg_duration_ms)}</td>
                        <td>{fmtStamp(m.last_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="usage-section">
            <div className="usage-section-head">
              <h3>会话摘要 · 近 30 天</h3>
              <span>{report.sessions.length} 个会话</span>
            </div>
            {report.sessions.length === 0 ? (
              <EmptyState text="近 30 天还没有会话用量记录。" />
            ) : (
              <div className="usage-table-wrap">
                <table className="usage-table">
                  <thead>
                    <tr>
                      <th>会话</th><th>轮次</th><th>完成 / 失败</th>
                      <th>token</th><th>平均耗时</th><th>最近</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.sessions.map((s) => (
                      <tr key={s.session_id}>
                        <td>
                          {onOpenSession && s.session_id && s.session_id !== "unknown" ? (
                            <button type="button" className="usage-link"
                                    onClick={() => onOpenSession(s.session_id)}>
                              {s.session_name || s.session_id.slice(0, 12)}
                            </button>
                          ) : (
                            <span>{s.session_name || s.session_id || "未知会话"}</span>
                          )}
                        </td>
                        <td>{s.runs}</td>
                        <td>{s.done} / {s.failed}</td>
                        <td><b>{fmtCompact(s.total_tokens)}</b></td>
                        <td>{fmtDuration(s.avg_duration_ms)}</td>
                        <td>{fmtStamp(s.last_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="usage-section">
            <div className="usage-section-head">
              <h3>工具与审批 · 近 7 天</h3>
              <span>来自本地安全审计日志</span>
            </div>
            <div className="usage-audit-strip">
              <div><span>工具调用</span><b>{report.audit.tool_call}</b></div>
              <div><span>工具结果</span><b>{report.audit.tool_result}</b></div>
              <div><span>审批次数</span><b>{report.audit.approval}</b></div>
              <div className={report.audit.denied > 0 ? "is-bad" : undefined}>
                <span>被拒绝</span><b>{report.audit.denied}</b>
              </div>
            </div>
            {report.audit.top_tools.length > 0 && (
              <div className="usage-tool-tags">
                {report.audit.top_tools.map((t) => (
                  <span key={t.tool} title={`${t.tool}：${t.calls} 次`}>
                    <code>{t.tool}</code><b>{t.calls}</b>
                  </span>
                ))}
              </div>
            )}
          </section>

          <section className="usage-section">
            <div className="usage-section-head">
              <h3>最近运行</h3>
              <span>最近 {report.recent.length} 轮 · 共 {totalRuns} 轮</span>
            </div>
            <div className="usage-table-wrap">
              <table className="usage-table usage-recent-table">
                <thead>
                  <tr>
                    <th>时间</th><th>状态</th><th>会话</th><th>模型</th>
                    <th>token</th><th>耗时</th><th>工具</th>
                  </tr>
                </thead>
                <tbody>
                  {report.recent.map((r) => (
                    <tr key={`${r.run_id}-${r.ts}`}>
                      <td>{fmtStamp(r.ts)}</td>
                      <td><StatusTag row={r} /></td>
                      <td>
                        {onOpenSession && r.session_id ? (
                          <button type="button" className="usage-link"
                                  onClick={() => onOpenSession(r.session_id)}>
                            {r.session_name || r.session_id.slice(0, 12) || "未知会话"}
                          </button>
                        ) : (
                          r.session_name || r.session_id.slice(0, 12) || "未知会话"
                        )}
                      </td>
                      <td className="usage-mono" title={r.model_id}>{r.model_id}</td>
                      <td>{fmtCompact(r.total_tokens)}</td>
                      <td>{fmtDuration(r.duration_ms)}</td>
                      <td>
                        {r.tool_calls}
                        {r.tool_calls > 0 && (
                          <small> · {fmtDuration(r.tool_duration_ms)}{r.tool_failures ? ` · 失败 ${r.tool_failures}` : ""}</small>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <p className="usage-footnote">
            数据来自本地 <code>runs/usage.jsonl</code> 与 <code>audit/security.jsonl</code>；旧记录没有记录工具耗时/模型调用时按 0 计，新运行会补齐。
            预算上限保存在本机 <code>config.json</code>，不会上传到网络。
          </p>
          </>}
        </>
      )}
    </div>
  );
}