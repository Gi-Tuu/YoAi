import {useEffect,useRef,useState} from "react";
import type {GoalInfo as Goal,RouteChoice,RouteVersion} from "../types/ipc";
import {ipc} from "../lib/ipc";
import "./routePlanner.css";

export type Draft=RouteChoice & {lane:number;due:string};
export type Forecast={lane:number;count:number;play:boolean};
export const lanes=[-1,1,2,-2];
export function remaining(g:Goal){return (g.steps??[]).filter((_,i)=>!g.checked?.[i])}
export function restoreSteps(g:Goal,v:RouteVersion){
  const done=new Set(g.station_ids?.filter((_,i)=>g.checked?.[i]));
  return v.steps.filter((_,i)=>!done.has(v.ids[i]!));
}
export function diffSteps(before:string[],after:string[]){
  const removed=before.slice(),added:string[]=[];
  for(const text of after){
    const i=removed.indexOf(text);
    if(i<0)added.push(text);else removed.splice(i,1);
  }
  return {added,removed};
}
function draft(g:Goal,lane:number):Draft{
  return {name:"新路线",steps:remaining(g),lane,estimate:"未知",risk:"待评估",due:g.due??""};
}
export function RoutePlanner({goal:g,dark,busy,save,forecast,close}:{goal:Goal;dark:boolean;busy:boolean;
  save:(plan:Goal)=>void;forecast:(view:Forecast|null)=>void;close:()=>void}){
  const directions=lanes.filter(n=>n!==g.routes?.at(-1)?.lane);
  const key="yoai-branches-v1-"+g.id;
  const [base]=useState(g.updated_at);
  const changed=g.updated_at!==base;
  const [data,setData]=useState<{items:Draft[];prompt:string}>(()=>{
    try{
      const saved=JSON.parse(localStorage.getItem(key)??"null");
      if(saved?.base===base&&saved?.items?.length)return saved;
    }catch{}
    const lane=directions[0]!;
    return {items:[draft(g,lane)],prompt:""};
  });
  const {items,prompt}=data;
  const [idx,choose]=useState(0);
  const [history,showHistory]=useState(g.status==="done"||g.status==="cancelled");
  const [loading,wait]=useState(false);
  const [error,fail]=useState("");
  const [revision,revise]=useState("");
  const ticket=useRef("");
  const timer=useRef<number>();
  const choice=items[idx]!;
  const locked=busy||changed||loading;
  const allowed=g.status==="active"||g.status==="pending";
  const before=remaining(g);
  const steps=choice.steps.map(x=>x.trim()).filter(Boolean);
  const diff=diffSteps(before,steps);
  const view=(d:Draft,play:boolean)=>forecast({lane:d.lane,count:d.steps.filter(x=>x.trim()).length,play});
  useEffect(()=>{
    if(!changed)try{localStorage.setItem(key,JSON.stringify({...data,base}))}catch{}
  },[key,data,base,changed]);
  useEffect(()=>{
    if(history||changed)forecast(null);else view(choice,false);
    return ()=>forecast(null);
  },[choice,history,changed]);
  useEffect(()=>{
    const off=ipc.onMessage(m=>{
      if(m.type!=="goal.proposals"||!ticket.current||m.ticket!==ticket.current)return;
      ticket.current="";clearTimeout(timer.current);wait(false);
      if(!m.options?.length){fail(m.error??"当前模型没有返回方案");return}
      const options=m.options;
      setData(d=>({...d,items:options.map((o,i)=>({...o,lane:directions[i]!,due:g.due??""}))}));
      choose(0);revise("");showHistory(false);
    });
    return ()=>{off();clearTimeout(timer.current)};
  },[]);
  function propose(){
    if(locked||!prompt.trim())return;
    const id=ticket.current=crypto.randomUUID();
    fail("");wait(true);
    const stop=()=>{if(ticket.current===id){ticket.current="";wait(false);fail("规划请求未完成，已保留候选")}};
    timer.current=window.setTimeout(stop,80000);
    void ipc.send({v:1,type:"goal.propose",id:g.id,updated_at:base,ticket:id,prompt,
      drafts:items.map(({name,steps,risk,estimate,due})=>({name,steps,risk,estimate,due}))}).catch(stop);
  }
  function patch(part:Partial<Draft>){
    setData({...data,items:items.map((x,i)=>i===idx?{...x,...part}:x)});
  }
  function add(candidate:Draft){
    const copy=items.slice();
    const index=copy.length<3?copy.length:idx;
    const lane=directions.find(n=>!copy.some((x,i)=>i!==index&&x.lane===n))??1;
    copy[index]={...candidate,lane};
    setData({...data,items:copy});choose(index);showHistory(false);
  }
  const versions=g.routes??[];
  return <section className="branch-desk" aria-label="路线规划">
    <header><b>{history?(dark?"星轨回溯":"旧径重游"):dark?"规划变轨":"另辟山径"}</b>
      {allowed&&<button disabled={loading} onClick={()=>showHistory(!history)}>{history?"返回方案":"路线历史 · "+Math.max(1,versions.length)}</button>}
      <button disabled={busy} onClick={close}>收起 ×</button></header>
    {changed&&<p role="alert">目标已更新，请收起并重新规划，以免覆盖新的进展。</p>}
    {history?<div className="branch-history">
      {!versions.length&&<p>初始路线 · 尚未改道</p>}
      {versions.map((v,i)=>{
        const prev=versions[i-1];
        const diff=diffSteps(prev?.steps??[],v.steps);
        return <details key={i} open={i===versions.length-1}>
          <summary>第 {i+1} 版　{v.name}　<small>{new Date(v.at).toLocaleDateString()} {i===versions.length-1?"· 当前":""}</small></summary>
          <p>{v.reason||"初始计划"}　{v.due&&"截止 "+v.due}</p>
          <p>{v.steps.join(" → ")||"直接抵达终点"}</p>
          {prev&&<small>新增 {diff.added.join("、")||"无"}　移出 {diff.removed.join("、")||"无"}</small>}
          {allowed&&i!==versions.length-1&&<button disabled={locked} onClick={()=>{
            add({...draft(g,1),name:"重走第 "+(i+1)+" 版",steps:restoreSteps(g,v),due:v.due});
            revise("回到第 "+(i+1)+" 版，保留后续成果");
          }}>{items.length===3?"替换选中候选，预演此版":"以此版重新出发"}</button>}
        </details>
      }).reverse()}
    </div>:<fieldset disabled={locked}>
      <div className="branch-ask"><textarea maxLength={1200} rows={2} value={prompt} onChange={e=>setData({...data,prompt:e.target.value})}
        placeholder="比如，每天只剩半小时，想保留记忆功能，月底前先交付一个能用的版本。"/>
        <button disabled={!prompt.trim()} onClick={propose}>{loading?"规划中…":items.length>1?"重新生成方案":"请 YoAi 规划"}</button></div>
      <small>使用当前模型，提交目标、阶段、截止日、成果数量、候选和要求。生成会替换候选。手动编辑无需调用模型，草稿保存在本机。</small>
      <div className="branch-grid">
        <div><small>原路线 · 剩余 {before.length} 站</small><b>{g.due||"无截止日期"}</b><span>{before.join(" → ")||"直达终点"}</span></div>
        {items.map((d,i)=><button key={i} aria-pressed={i===idx} onClick={()=>{choose(i);revise("");view(d,true)}}
          onPointerEnter={()=>view(d,true)} onPointerLeave={()=>view(choice,false)}
          onFocus={()=>view(d,true)} onBlur={()=>view(choice,false)}>
          <small>方案 {String.fromCharCode(65+i)} · {d.steps.filter(x=>x.trim()).length} 站</small><b>{d.name}</b>
          <span>{d.steps.join(" → ")||"直达终点"}</span><small>预计 {d.estimate}</small><small>取舍 · {d.risk}</small>
        </button>)}
      </div>
      <div className="branch-row"><input aria-label="路线名称" maxLength={64} value={choice.name} onChange={e=>patch({name:e.target.value})}/>
        <input type="date" aria-label="新截止日期" value={choice.due} onChange={e=>patch({due:e.target.value})}/>
        {items.length<3&&<button onClick={()=>{add({...choice,name:"备选路线 "+(items.length+1)});revise("")}}>＋ 复制为候选</button>}
        {items.length>1&&<button onClick={()=>{setData({...data,items:items.filter((_,i)=>idx!==i)});choose(0);revise("")}}>移除候选</button>}</div>
      <textarea rows={3} aria-label="后续阶段" value={choice.steps.join("\n")} placeholder="每行一个后续阶段，已完成的自动保留"
        onChange={e=>patch({steps:e.target.value.split("\n"),estimate:"待重估",risk:"已手动调整"})}/>
      <input aria-label="改道原因" value={revision} maxLength={600} placeholder="记录改道原因（选填）" onChange={e=>revise(e.target.value)}/>
      {steps.length>100||steps.some(t=>t.length>240)?<p role="alert">最多 100 个阶段，每行不超过 240 字。</p>:null}
      <p>保留 {g.checked?.filter(Boolean).length??0} 个已完成阶段 · 沿用 {before.length-diff.removed.length} 个后续阶段</p>
      {diff.added.length>0&&<p>新增　{diff.added.join("、")}</p>}
      {diff.removed.length>0&&<p>移出　{diff.removed.join("、")}（历史仍保留）</p>}
      {!steps.length&&<p>将清空所有后续阶段，仍需手动确认完成。</p>}
      <footer><button onClick={()=>view(choice,true)}>▷ 预演路线</button>
        <button className="goal-primary" disabled={!choice.name.trim()||steps.length>100||steps.some(t=>t.length>240)} onClick={()=>
          save({...g,reroute:{name:choice.name,steps,reason:revision.trim()||prompt.slice(0,600),due:choice.due,lane:choice.lane}})}>采用此路线</button>
      </footer>
    </fieldset>}
    {error&&<p role="alert">{error}</p>}
  </section>;
}
