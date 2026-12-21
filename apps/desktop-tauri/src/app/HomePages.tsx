import { useEffect, useState, type ReactNode } from "react";
import {ipc} from "../lib/ipc";
import type {ArchiveNode,BusinessStateMsg,ScheduleStateMsg,SnapshotMsg} from "../types/ipc";
import type {Destination} from "../lib/sidebar";
import "./homePages.css";

export type HomeId="workHome"|"agentHome";
type Go=(id:Destination,target?:string)=>void;
const day=(d:Date)=>d.toLocaleDateString("sv-SE");
const clock=(d:Date)=>d.toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit",hour12:false});
const phases:Record<string,string>={active:"使用中",candidate:"候选",probation:"试用中",archived:"已归档",retired:"已退役"};
function Row({tag,title,note,open}:{tag:string;title:string;note?:string;open:()=>void}){
  return <button className="home-row" onClick={open}><small>{tag}</small><span>{title}{note&&<small>{note}</small>}</span><i aria-hidden="true">›</i></button>
}
function Scene({dark,motion,go,growth}:{dark:boolean;motion:boolean;go:Go;growth:number}){
  const branches=[[165,146],[239,94],[294,155],[407,70],[457,135],[555,110],[612,166]];
  return <div className="home-scene" data-night={dark} data-motion={motion}>
    <svg viewBox="0 0 760 300" aria-hidden="true">
      {dark?<g>
        {Array.from({length:58+growth},(_,i)=><circle key={i} cx={(i*2137)%756} cy={i*i*19%296} r={i%9===0?1.6:.75} fill="#ffdaae" opacity={.25+i%7*.09}/>)}
        <g transform="rotate(-10 380 150)" fill="none" stroke="#ac82636b">
          {[125,225,326].map((r,i)=><g key={r}>
            <ellipse cx="380" cy="150" rx={r} ry={r*.34}/>
            <circle className="home-moon" r="3" fill="#ffdcb7" style={{offsetPath:`path("M${380-r} 150a${r} ${r*.34} 0 1 1 ${r*2} 0a${r} ${r*.34} 0 1 1 ${-r*2} 0")`,animationDuration:(19+i*11)+"s"}}/>
          </g>)}
        </g>
        <circle cx="380" cy="150" r="51" fill="#fdb575" className="home-star"/>
        <circle cx="376" cy="153" r="49" fill="#201a1c"/>
        {[[161,205,16],[494,114,12],[593,38,9]].map(([x,y,r],i)=><g key={i}><circle cx={x} cy={y} r={r} fill="#efbb8c"/><circle cx={x!-2} cy={y!+2} r={r!-1} fill="#705045"/></g>)}
      </g>:<g fill="#294b42">
        <circle cx="518" cy="94" r="66" fill="#bd432a"/>
        {[0,1,2].map(i=><path key={i} opacity={.07+i*.053} transform={`translate(${i*-100} ${i*25})`} d="M0 208Q112 202 222 136L256 154 319 110 448 184 555 128 605 157 704 97 733 117 825 71 1090 221H0Z"/>)}
        <path d="M56 268Q265 262 347 239Q376 215 354 160L286 125 337 139 321 79 366 148Q396 107 405 37L400 113 482 74 413 131Q378 160 390 201Q381 256 508 265L397 256 447 278 361 254 244 283 315 260Z"/>
        {branches.map(([x,y],i)=><g key={i}>
          <path d={`M370 ${190+i*3} Q${x} ${y!+37} ${x} ${y} Q${x!+12} ${y!+42} 373 ${177+i*3}`}/>
          <g className="home-leaves" style={{animationDelay:-i+"s"}}>
          {Array.from({length:46+growth},(_,j)=><ellipse key={j} cx={x!+Math.sin(j*4)*((j*13)%69)} cy={y!+Math.cos(j*17)*((j*19)%28)} rx={3+j%14} ry={1+j%8} opacity={.22+j%6*.095}/>)}
          </g>
        </g>)}
      </g>}
    </svg>
    <button className="core-label" onClick={()=>go("galaxy")}>星球</button>
    <button className="root-label" onClick={()=>go("knowledge")}>记忆</button>
    <button className="limb-label" onClick={()=>go("boundary")}>能力边界</button>
    <button className="bud-label" onClick={()=>go("experiments")}>进化管理</button>
  </div>
}
export function HomePages({page,snap,go,dark,motion,ready}:{page:HomeId;snap:SnapshotMsg|null;go:Go;dark:boolean;motion:boolean;ready:boolean}){
  const work=page==="workHome";
  const [jobs,schedule]=useState<ScheduleStateMsg>();
  const [biz,business]=useState<BusinessStateMsg>();
  const [nodes,archive]=useState<ArchiveNode[]>();
  const [weak,boundary]=useState<number>();
  const [now,tick]=useState(()=>new Date());
  const [retry,reload]=useState(0);
  const [slow,delay]=useState(false);
  useEffect(()=>{
    const t=setInterval(()=>tick(new Date()),30000);
    return ()=>clearInterval(t);
  },[]);
  useEffect(()=>{
    delay(false);
    const off=ipc.onMessage(m=>{
      if(work&&m.type==="schedule.state")schedule(m);
      if(work&&m.type==="business.state")business(m);
      if(!work&&m.type==="archive.state")archive(m.nodes);
      if(!work&&m.type==="boundary.state")boundary(m.report.rows.filter(r=>r.status==="weak").length);
    });
    const timer=setTimeout(()=>delay(true),6500);
    let live=true;
    if(ready)void Promise.allSettled(work?[ipc.getBusinessState(),ipc.getScheduleState()]:[ipc.getArchive(),ipc.getBoundary()]).then(results=>{
      if(live&&results.some(r=>r.status==="rejected"))delay(true);
    });
    return ()=>{live=false;off();clearTimeout(timer)};
  },[ready,work,retry]);
  const loading=!snap||(work?!jobs||!biz:!nodes||weak===undefined);
  const tasks=biz?.tasks??[];
  const approvals=tasks.filter(t=>t.status==="waiting_approval");
  const running=tasks.filter(t=>["running","queued","failed"].includes(t.status));
  const today=day(now);
  const agenda=(jobs?.jobs??[]).filter(j=>j.running||j.waiting||(jobs?.enabled&&j.enabled&&day(new Date(j.next_fire_at))===today)).sort((a,b)=>Date.parse(a.next_fire_at)-Date.parse(b.next_fire_at));
  const goals=(snap?.goals??[]).filter(g=>!g.paused&&["active","pending"].includes(g.status)).sort((a,b)=>(a.due||"9999").localeCompare(b.due||"9999"));
  const latest=(nodes??[]).filter(n=>n.parent_id&&n.created_at).sort((a,b)=>Date.parse(b.created_at)-Date.parse(a.created_at)).slice(0,3);
  function section(label:string,rows:ReactNode[],id:Destination){
    return rows.length>0&&<section><h2>{label}{rows.length>3&&<button onClick={()=>go(id)}>查看全部 · {rows.length}</button>}</h2>{rows.slice(0,3)}</section>;
  }
  const links: [Destination,string][]=[["goals","长期目标"],["business","业务任务"],["schedule","定时任务"],["comms","通讯"]];
  return <main className="home-page" data-night={dark} aria-label={work?"工作空间":"我的智能体"}>
    <div className="home-inner">
      <header><div><small>{work?now.toLocaleDateString("zh-CN",{month:"long",day:"numeric",weekday:"long"}):dark?"星系演化":"枝叶生长"}</small>
      <h1>{work?"工作空间":"我的智能体"}</h1></div>
      <button onClick={()=>reload(n=>n+1)} title="刷新数据">刷新</button></header>
      {!work&&<Scene dark={dark} motion={motion} go={go} growth={Math.min(36,(nodes?.length??0)+Object.keys(snap?.facts??{}).length)}/>}
      {work&&<nav>{links.map(([id,name])=><button key={id} onClick={()=>go(id)}>{name} <i>↗</i></button>)}</nav>}
      {loading&&<p role="status">{slow?"部分数据还未返回，可点击刷新。":"正在同步…"}</p>}
      {work?<>
        {section("等你确认",approvals.map(t=><Row key={t.id} tag="待审批" title={t.title} note={t.pending_approval?.title} open={()=>go("business",t.id)}/>),"business")}
        {section("今日安排",agenda.map(j=><Row key={j.id} tag={j.running?"执行中":j.waiting?"等待中":clock(new Date(j.next_fire_at))} title={j.name} note={j.schedule_text} open={()=>go("schedule",j.id)}/>),"schedule")}
        {jobs?.enabled===false&&<p>定时任务已关闭</p>}
        {section("业务跟进",running.map(t=><Row key={t.id} tag={t.status==="failed"?"未完成":t.status==="queued"?"排队中":"执行中"} title={t.title} note={t.last_error||`${t.steps_done} / ${t.steps_total} 步`} open={()=>go("business",t.id)}/>),"business")}
        {section("下一步",goals.map(g=><Row key={g.id} tag={g.due?.slice(0,10)===today?"今日到期":g.due&&g.due.slice(0,10)<today?"已过期":"长期目标"} title={g.title} note={g.steps?.find((_,i)=>!g.checked?.[i])} open={()=>go("goals",g.id)}/>),"goals")}
        {!loading&&!approvals.length&&!running.length&&!agenda.length&&!goals.length&&<p>今天没有待办。可以从上方选择一个目标或安排任务。</p>}
      </>:<>
        <div className="home-metrics">
          <button onClick={()=>go("knowledge")}>个人事实 <b>{snap?Object.keys(snap.facts).length:"—"}</b></button>
          <button onClick={()=>go("galaxy")}>候选分支 <b>{nodes?.filter(n=>n.lifecycle==="candidate").length??"—"}</b></button>
          <button onClick={()=>go("boundary")}>薄弱项 <b>{weak??"—"}</b></button>
        </div>
        {section("最近生成的分支",latest.map(n=><Row key={n.id} title={n.name||n.id} tag={phases[n.lifecycle]||n.lifecycle} note={n.created_at.slice(0,10)} open={()=>go("galaxy",n.id)}/>),"galaxy")}
        <details><summary>模型、扩展与设置</summary><nav>{(["model","usage","skill","mcp","meta","general"] as const).map((id,i)=><button key={id} onClick={()=>go(id)}>{["模型","用量","技能","MCP","元策略","通用设置"][i]}</button>)}</nav></details>
      </>}
    </div>
  </main>
}
