import {useEffect,useRef,useState} from "react";
import type {GoalInfo as Goal,JourneyFrame,TeamAction} from "../types/ipc";
import {GoalJourney,checks} from "./GoalJourney";
import {readyToJoin} from "./TeamScene";
import "./expedition.css";

const empty=()=>({name:"",text:"",required:true});
export function TeamPanel({goal:g,send,busy,close,dark}:{goal:Goal;send:(action:TeamAction)=>void;busy:boolean;close:()=>void;dark:boolean}){
  const team=g.team;
  const [draft,setDraft]=useState([empty(),empty()]);
  const [confirm,setConfirm]=useState(false);
  const branches=draft.map(({name,text,required})=>({name:name.trim(),required,tasks:text.split("\n").map(t=>t.trim()).filter(Boolean)}));
  const valid=branches.every(b=>b.name&&b.tasks.length&&b.tasks.length<=20&&b.tasks.every(x=>x.length<=160))&&
    new Set(branches.map(b=>b.name)).size===draft.length&&branches.some(b=>b.required);
  const station=team?.label??g.steps?.find((_,i)=>!g.checked?.[i]);
  if(g.status==="cancelled")return null;
  if(!team)return <section className="expedition">
    <header><b>{dark?"派出探索舰":"召集同行者"}　·　{station}</b><button onClick={close}>取消</button></header>
    <p>在下一站汇合。每条路线单独记录进展，必经路线全部抵达后即可汇合。分队不会自动执行任务。</p>
    <fieldset disabled={busy}><div className="lane-grid">{draft.map((b,i)=>{
      const edit=(part:Partial<typeof b>)=>setDraft(draft.map((x,k)=>k===i?{...x,...part}:x));
      return <section key={i}>
        <input aria-label={"支线名称 "+(i+1)} placeholder={"路线 "+(i+1)+" 的名称"} maxLength={50} value={b.name} onChange={e=>edit({name:e.target.value})}/>
        <textarea aria-label={"支线步骤 "+(i+1)} placeholder="每行一个步骤，最多 20 步" rows={3} value={b.text} onChange={e=>edit({text:e.target.value})}/>
        <label><input type="checkbox" checked={b.required} onChange={e=>edit({required:e.target.checked})}/> 必经</label>
        {draft.length>2&&<button onClick={()=>setDraft(draft.filter((_,k)=>k!==i))}>移除</button>}
      </section>
    })}</div>
    <footer>{draft.length<4&&<button onClick={()=>setDraft([...draft,empty()])}>＋ 添加路线</button>}
      {!valid&&<small>名称不重复，每条至少一步，至少一条必经</small>}
      <button disabled={!valid} className="goal-primary" onClick={()=>send({action:"start",branches})}>分队出发</button>
    </footer></fieldset>
  </section>;
  const ready=readyToJoin(team);
  const waiting=team.branches.some(b=>!b.required&&!b.done.every(Boolean));
  return <section className="expedition">
    <header><b>汇合点 · {team.label}</b><small>{team.branches.filter(b=>b.done.every(Boolean)).length} / {team.branches.length} 已抵达</small></header>
    <div className="lane-grid">{team.branches.map((b,i)=><section key={i} data-done={b.done.every(Boolean)}>
      <b>{i+1} · {b.name}</b><small>{b.required?"必经":"可选"}　{b.done.filter(Boolean).length} / {b.tasks.length}</small>
      {b.tasks.map((t,j)=><label key={j}><input type="checkbox" disabled={busy||g.paused||g.status==="cancelled"} checked={b.done[j]}
        onChange={()=>send({action:"toggle",id:team.id,lane:i,step:j})}/>{t}</label>)}
    </section>)}</div>
    {confirm?<footer>保留记录并收队？主线阶段不会完成。<button onClick={()=>setConfirm(false)}>取消</button>
      <button disabled={busy} onClick={()=>send({action:"retire",id:team.id})}>确认收队</button></footer>:
    <footer><button disabled={busy} onClick={()=>setConfirm(true)}>收队</button>
      <small>{!ready?"等待必经路线抵达":waiting?"未完成的可选路线将按当前进度归档":"全员就位"}</small>
      <button className="goal-primary" disabled={!ready||busy||g.paused||g.status==="cancelled"} onClick={()=>send({action:"join",id:team.id})}>汇合并完成此站</button></footer>}
  </section>
}

export function atFrame(g:Goal,f:JourneyFrame):Goal{
  return {...g,steps:f.steps,station_ids:f.ids,checked:f.checked,paused:f.paused,status:f.status,team:f.team,
    routes:g.routes?.slice(0,f.version),route_marks:f.marks,expeditions:g.expeditions?.slice(0,f.groups),
    journey:g.journey?.filter(e=>e.at<=f.at),updated_at:f.at};
}
export function Panorama({goal:g,dark,motion,close}:{goal:Goal;dark:boolean;motion:boolean;close:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const frames=g.reel??[];
  const [i,seek]=useState(frames.length);
  const [playing,play]=useState(false);
  const [rate,speed]=useState(1);
  useEffect(()=>{const d=dialog.current!;d.showModal();return ()=>d.close()},[]);
  useEffect(()=>{
    if(!playing)return;
    if(i>=frames.length){play(false);return}
    const t=window.setTimeout(()=>seek(i+1),(frames[i]?.status==="done"?4800:2900)/rate);
    return ()=>clearTimeout(t);
  },[i,rate,playing,frames.length]);
  const f=frames[i];
  const current=f?atFrame(g,f):g;
  const end=current.journey?.filter(e=>e.kind==="finish").at(-1);
  const date=current.status==="done"&&end?end.at:current.updated_at;
  const days=date&&g.created_at?Math.max(1,Math.ceil((Date.parse(date)-Date.parse(g.created_at))/86400000)):0;
  const files=new Set(current.journey?.flatMap(e=>e.file?[e.file]:[]));
  const history=current.expeditions??[];
  const jump=(index:number)=>{play(false);seek(index)};
  return <dialog ref={dialog} aria-label="全景纪念" className="journey-theatre" onCancel={close}>
    <header><div><small>{dark?"星海留名":"山河留名"}　/　{current.status==="done"?"已完成":"旅程回顾"}</small><h2>{g.title}</h2></div>
      <button onClick={close} aria-label="关闭全景">×</button></header>
    <div className="theatre-screen">
      <GoalJourney goal={current} dark={dark} motion={motion} preview={0} rest={!!current.paused} inspect={()=>{}} panorama/>
    </div>
    <div className="journey-stats">{days>0&&<span>历时 {days} 天</span>}<span>抵达 {checks(current).filter(Boolean).length} 站</span>
      <span>改道 {Math.max(0,(current.routes?.length??0)-1)} 次</span><span>汇合 {history.filter(h=>h.outcome==="join").length} 次</span>
      <span>休整 {current.journey?.filter(e=>e.kind==="pause").length??0} 次</span><span>成果 {files.size} 份</span></div>
    <div className="reel-caption" aria-live="polite"><b>{f?.caption??(dark?"星轨相连，来路可循":"山河有迹，来路可寻")}</b>
      <small>{date&&new Date(date).toLocaleString()}　{f?(i+1)+" / "+frames.length:"全景"}</small></div>
    {frames.length>0?<><div className="reel-controls">
      <button onClick={()=>{if(i===frames.length)seek(0);play(!playing)}}>{playing?"暂停":f?"继续播放":"回放旅程"}</button>
      <button disabled={!i} onClick={()=>jump(i-1)}>上一步</button>
      <input aria-label="历史旅程进度" type="range" min={0} max={frames.length} value={i} onChange={e=>jump(Number(e.target.value))}/>
      <button disabled={!f} onClick={()=>jump(i+1)}>下一步</button>
      <select aria-label="回放速度" value={rate} onChange={e=>speed(+e.target.value)}>{[.5,1,2].map(n=><option key={n} value={n}>{n}×</option>)}</select>
      <button onClick={()=>jump(frames.length)}>全景</button>
    </div><small>从 {new Date(frames[0]!.at).toLocaleDateString()} 的首份快照开始回放，早期经历见游记。</small></>:<small>此目标尚无历史快照，可查阅下方游记和路线版本。</small>}
    {history.map(h=><details key={h.id}><summary>{h.label} · {h.outcome==="join"?"已汇合":"已收队"}</summary>
      {h.branches.map(b=><p key={b.name}>{b.name}　{b.tasks.map((t,j)=>(b.done[j]?"✓ ":"○ ")+t).join("　")}</p>)}</details>)}
    {current.routes?.map((v,k)=><details key={k}><summary>第 {k+1} 版 · {v.name}</summary>{v.steps.join(" → ")}</details>)}
    {!!current.journey?.length&&<details><summary>沿途游记</summary>{current.journey.map((e,k)=><p key={k}>{new Date(e.at).toLocaleDateString()}　{e.label}　{e.note} {e.file}</p>)}</details>}
  </dialog>
}
