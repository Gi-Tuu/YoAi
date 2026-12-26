import {TodayHandle,rowDrag} from "./TodayWindows";
import {Workspace} from "../components/Workspace";
import {Approval,GoalActions,ScheduleActions,TodayGroup,useTodayCommand} from "./TodayActions";
import {DayScene} from "./DayScene";
import { useEffect, useLayoutEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import {ipc} from "../lib/ipc";
import type {ArchiveNode,BusinessStateMsg,ScheduleStateMsg,ScheduleRun,SnapshotMsg} from "../types/ipc";
import type {Destination} from "../lib/sidebar";
import "./homePages.css";

export type HomeId="workHome";
type Go=(id:Destination,target?:string)=>void;
const day=(d:Date)=>d.toLocaleDateString("sv-SE");
const clock=(d:Date)=>d.toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit",hour12:false});
const phases:Record<string,string>={active:"使用中",candidate:"候选",probation:"试用中",archived:"已归档",retired:"已退役"};
export interface OverviewView {top?:number; expanded?:string; branches?:boolean}
export function HomePages({snap,go,dark,motion,ready,history,view}:{view?:OverviewView;history?:Map<string,string>;snap:SnapshotMsg|null;go:Go;dark:boolean;motion:boolean;ready:boolean}){
  const viewport=useRef<HTMLElement>(null);
  const [expanded,expand]=useState(view?.expanded??"");
  const [branches,showBranches]=useState(view?.branches??false);
  const {busy,message,send}=useTodayCommand();
  const [runs,setRuns]=useState<ScheduleRun[]>([]);
  const [jobs,schedule]=useState<ScheduleStateMsg>();
  const [biz,business]=useState<BusinessStateMsg>();
  const [nodes,archive]=useState<ArchiveNode[]>();
  const [weak,boundary]=useState<number>();
  const [now,tick]=useState(()=>new Date());
  const [retry,reload]=useState(0);
  const [slow,delay]=useState(false);
  const [previous]=useState(()=>history??new Map<string,string>());
  const [flight,fly]=useState(0);
  const today=day(now);
  const [finale,celebrate]=useState(false);
  const loading=!snap||!jobs||!biz;
  const tasks=biz?.tasks??[];
  const approvals=tasks.filter(t=>t.status==="waiting_approval");
  const running=tasks.filter(t=>["running","queued","failed"].includes(t.status));
  const agenda=(jobs?.jobs??[]).filter(j=>j.running||j.waiting||(jobs?.enabled&&j.enabled&&day(new Date(j.next_fire_at))===today)).sort((a,b)=>Date.parse(a.next_fire_at)-Date.parse(b.next_fire_at));
  const goals=(snap?.goals??[]).filter(g=>!g.paused&&["active","pending"].includes(g.status)).sort((a,b)=>(a.due||"9999").localeCompare(b.due||"9999"));
  const due=goals.filter(g=>g.due&&g.due.slice(0,10)<=today).length;
  const count=agenda.length+running.length+due;
  const remaining=count+approvals.length;
  const dayKey=useRef(today);
  useEffect(()=>{
    if(dayKey.current!==today){dayKey.current=today;fly(0);celebrate(false)}
  },[today]);
  const isToday=(date?:string)=>!!date&&day(new Date(date))===today;
  const growth=tasks.filter(t=>t.status==="completed"&&isToday(t.finished_at)).length
    +(snap?.goals??[]).filter(g=>g.status==="done"&&isToday(g.journey?.filter(e=>e.kind==="finish").at(-1)?.at??g.updated_at)).length
    +new Set(runs.filter(r=>r.state==="ok"&&isToday(r.finished_at)).map(r=>r.run_id)).size;
  const restored=useRef(false);
  useLayoutEffect(()=>{
    if(!restored.current&&!loading&&(!branches||nodes)&&viewport.current){
      viewport.current.scrollTop=view?.top??0;
      restored.current=true;
    }
  },[loading,branches,nodes,view]);
  useLayoutEffect(()=>{
    if(!view)return;
    const el=viewport.current;
    view.expanded=expanded;view.branches=branches;
    return ()=>{if(restored.current&&el)view.top=el.scrollTop};
  },[expanded,branches,view]);
  useEffect(()=>{
    // A first snapshot is a baseline. Keep only known IDs across page changes.
    let finished=false;
    function track(prefix:string, rows:[string,string][], success:string){
      const keep=new Set<string>();
      for(const [id,status] of rows){
        const key=prefix+id, old=previous.get(key);
        if(old!==undefined&&old!==status&&status.startsWith(success)&&(!previous.has("day")||previous.get("day")===today))finished=true;
        previous.set(key,status);
        keep.add(key);
      }
      for(const key of previous.keys())if(key.startsWith(prefix)&&!keep.has(key))previous.delete(key);
    }
    if(snap)track("g:",(snap.goals??[]).map(g=>[g.id,g.status]),"done");
    if(biz)track("b:",biz.tasks.map(t=>[t.id,t.status+":"+t.last_run_id]),"completed:");
    if(jobs)track("s:",jobs.jobs.map(j=>[j.id,(j.running?"running":j.last_state)+":"+j.last_run_id]),"ok:");
    if(finished)previous.set("recent",today);
    if(!loading){
      const cleared=previous.get("day")===today&&Number(previous.get("left"))>0&&!remaining&&previous.get("recent")===today;
      previous.delete("recent");
      previous.set("day",today);
      previous.set("left",String(remaining));
      if(finished||cleared)celebrate(cleared);
      if(cleared)finished=true;
    }
    if(!motion)fly(0);
    else if(finished)fly(n=>n+1);
  },[previous,snap?.goals,biz,jobs,motion,remaining,loading,today]);
  useEffect(()=>{
    if(!flight)return;
    const timer=setTimeout(()=>fly(0),finale?5200:3400);
    return ()=>clearTimeout(timer);
  },[flight,finale]);
  useEffect(()=>{
    const sync=()=>tick(new Date());
    const t=setInterval(sync,30000);
    window.addEventListener("focus",sync);
    return ()=>{clearInterval(t);window.removeEventListener("focus",sync)};
  },[]);
  useEffect(()=>{
    delay(false);
    let refresh:number|undefined;
    const off=ipc.onMessage(m=>{
      if(m.type==="schedule.runs"&&!m.job_id)setRuns(m.runs);
      if(m.type==="schedule.run_finished"||m.type==="schedule.run_started"){
        if(m.type==="schedule.run_finished")setRuns(old=>[m.run,...old].slice(0,200));
        // The engine releases its running flag after sending the finish event.
        clearTimeout(refresh);
        refresh=window.setTimeout(()=>void ipc.getScheduleState().catch(()=>delay(true)),180);
      }
      if(m.type==="schedule.state")schedule(m);
      if(m.type==="business.state")business(m);
      if(m.type==="archive.state")archive(m.nodes);
      if(m.type==="boundary.state")boundary(m.report.rows.filter(r=>r.status==="weak").length);
    });
    const timer=setTimeout(()=>delay(true),6500);
    let live=true;
    if(ready)void Promise.allSettled([ipc.getScheduleRuns("",200),ipc.getBusinessState(),ipc.getScheduleState(),ipc.getArchive(),ipc.getBoundary()]).then(results=>{
      if(live&&results.some(r=>r.status==="rejected"))delay(true);
    });
    return ()=>{live=false;clearTimeout(refresh);off();clearTimeout(timer)};
  },[ready,retry,today]);
  const latest=(nodes??[]).filter(n=>n.parent_id&&n.created_at).sort((a,b)=>Date.parse(b.created_at)-Date.parse(a.created_at)).slice(0,3);
  function section(label:string,rows:ReactElement[],id:Destination){
    return <TodayGroup label={label} rows={rows} more={()=>go(id)} motion={motion}/>;
  }
  function row(id:"business"|"schedule"|"goals",key:string,title:string,tag:string,note?:string,actions?:ReactNode,disabled=false){
    const uid=id+":"+key;
    const open=expanded===uid;
    return <article key={uid} className="today-item">
      <div className="today-line">
        <TodayHandle kind={id} item={key} label={title}/>
        <button className="home-row" onPointerDown={rowDrag(id,key)} aria-expanded={open} onClick={()=>expand(open?"":uid)}>
          <small>{tag}</small><span>{title}{note&&<small>{note}</small>}</span><i aria-hidden="true">›</i>
        </button>
        <button aria-label={"打开详情 · "+title} className="today-link" onClick={()=>go(id,key)}>↗</button>
      </div>
      <div className="today-fold" data-open={open} aria-hidden={!open} ref={el=>{if(el)el.inert=!open}}>
        <div><fieldset disabled={!ready||busy||disabled}>
          {actions||<div>{note||title}</div>}
        </fieldset></div>
      </div>
    </article>;
  }
  const links: [Destination,string][]=[["goals","长期目标"],["business","业务任务"],["schedule","定时任务"],["comms","通讯"]];
  const hour=now.getHours();
  const greeting=hour<5?"夜深了":hour<11?"早上好":hour<14?"中午好":hour<18?"下午好":"晚上好";
  const summary=approvals.length?`${approvals.length} 项审批等你确认`:loading?
    (slow?"部分数据还未返回，请刷新重试":"正在同步…"):count?`今天还有 ${count} 件事待跟进` :growth?"今天的事都忙完了，辛苦了。":"今天没有待办，留点时间给自己。";
  return <div className="today-stage"><main ref={viewport} className="home-page" data-night={dark} data-motion={motion} aria-label="今日概览">
    <div className="home-inner">
      <div className="home-scene">
        <DayScene seed={Math.floor(Date.parse(today)/86400000)} hour={hour} dark={dark} flight={flight} growth={growth} finale={finale}/>
        <header>
          <small>今日概览　{now.toLocaleDateString("zh-CN",{month:"long",day:"numeric",weekday:"long"})}</small>
          <h1>{greeting}</h1>
          <div role="status">{summary}</div>
        </header>
        <div className="today-stats">
          <div className="today-memory"><TodayHandle kind="knowledge" item="facts" label="个人事实"/><button onPointerDown={rowDrag("knowledge","facts")} onClick={()=>go("knowledge")}><span>个人事实</span><b>{snap?Object.keys(snap.facts).length:"—"}</b></button></div>
          <button onClick={()=>go("galaxy")}><span>候选分支</span><b>{nodes?.filter(n=>n.lifecycle==="candidate").length??"—"}</b></button>
          <button onClick={()=>go("boundary")}><span>薄弱项</span><b>{weak??"—"}</b></button>
          <button onClick={()=>go("experiments")}>进化管理 <i>↗</i></button>
        </div>
      </div>
      <nav>{links.map(([id,name])=><button key={id} onClick={()=>go(id)}>{name}</button>)}
        <button onClick={()=>reload(n=>n+1)} title="刷新数据" aria-label="刷新数据"><svg key={retry} width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"><path d="M20 11a8 8 0 1 0 -2 6M20 4v7h-7"/></svg></button>
      </nav>
      {message&&<div className="today-notice" role="status">{message}</div>}
      {section("等你确认",approvals.map(t=>row("business",t.id,t.title,"待审批",t.pending_approval?.title,
        t.pending_approval&&<Approval key={t.pending_approval.step_id} id={t.id} p={t.pending_approval} send={send}/>,!biz?.enabled)),"business")}
      {section("今日安排",agenda.map(j=>row("schedule",j.id,j.name,j.running?"执行中":j.waiting?"等待中":clock(new Date(j.next_fire_at)),j.schedule_text,
        <ScheduleActions key={j.next_fire_at} job={j} send={send}/>,!jobs?.enabled)),"schedule")}
      {jobs?.enabled===false&&<p>定时任务已关闭</p>}
      {section("业务跟进",running.map(t=>row("business",t.id,t.title,t.status==="failed"?"未完成":t.status==="queued"?"排队中":"执行中",
        t.last_error||`${t.steps_done??0} / ${t.steps_total??0} 步`,<div>{t.description||t.last_error||t.title}</div>)),"business")}
      {section("下一步",goals.map(g=>row("goals",g.id,g.title,g.due?.slice(0,10)===today?"今日到期":g.due&&g.due.slice(0,10)<today?"已过期":"长期目标",
        g.steps?.find((_,i)=>!g.checked?.[i]),<GoalActions goal={g} send={send}/>)),"goals")}
      {latest.length>0&&<details open={branches} onToggle={e=>showBranches(e.currentTarget.open)}>
        <summary>最近生成的分支</summary>{latest.map(n=><button key={n.id} className="home-row" onClick={()=>go("galaxy",n.id)}>
          <small>{phases[n.lifecycle]||n.lifecycle}</small><span>{n.name||n.id}<small>{n.created_at.slice(0,10)}</small></span><i>↗</i>
        </button>)}</details>}
    </div>
  </main><Workspace cards={[]} today={{snap,ready,biz,jobs}}/></div>
}
