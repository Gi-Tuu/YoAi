import {useEffect,useLayoutEffect,useRef,useState,type ReactElement,type ReactNode} from "react";
import {ipc} from "../lib/ipc";
import type {BusinessPendingApproval,GoalInfo,ScheduleJob} from "../types/ipc";

export function useTodayCommand(){
  const [message,notify]=useState("");
  const [busy,lock]=useState(false);
  const active=useRef<{command:string;id:string;timer:number}>();
  function finish(text:string){
    clearTimeout(active.current?.timer);
    active.current=undefined;
    lock(false);
    notify(text);
  }
  useEffect(()=>{
    const off=ipc.onMessage(m=>{
      const pending=active.current;
      if(!pending)return;
      if(m.type==="goal.saved"&&pending.command==="goal.save"&&m.ticket===pending.id)
        finish(m.error||"目标已更新");
      if((m.type==="business.ack"||m.type==="schedule.ack")&&m.command===pending.command){
        if(m.type==="business.ack"&&m.task_id&&pending.id!==m.task_id)return;
        finish(m.message||(m.ok?"已更新":"操作失败"));
      }
    });
    return ()=>{off();clearTimeout(active.current?.timer);active.current=undefined};
  },[]);
  useEffect(()=>{
    if(!message||busy)return;
    const timer=setTimeout(()=>notify(""),4800);
    return ()=>clearTimeout(timer);
  },[message,busy]);
  function send(command:string,id:string,run:()=>Promise<void>){
    if(active.current)return;
    lock(true);notify("正在提交…");
    const request={command,id,timer:window.setTimeout(()=>finish("未收到操作结果，请刷新核对后再试"),12000)};
    active.current=request;
    void run().catch(e=>{if(active.current===request)finish(String(e))});
  }
  return {send,busy,message};
}
type Send=ReturnType<typeof useTodayCommand>["send"];

export function Approval({id,p,send}:{id:string;p:BusinessPendingApproval;send:Send}){
  const [note,setNote]=useState("");
  function decide(allow:boolean){
    send("business.approve",id,()=>ipc.approveBusinessTask(id,p.step_id,allow,note.trim()));
  }
  return <>
    <strong>{p.title}</strong>
    <div className="today-summary">{p.summary}</div>
    <small>{p.hint||"确认后将继续执行后续步骤。"}</small>
    <input placeholder="审批意见（选填）" aria-label="审批意见" value={note} onChange={e=>setNote(e.target.value)}/>
    <div><button className="today-primary" onClick={()=>decide(true)}>确认并继续</button>
    <button onClick={()=>decide(false)}>驳回并停止</button></div>
  </>;
}

export function ScheduleActions({job:j,send}:{job:ScheduleJob;send:Send}){
  const [moving,move]=useState(false);
  const source=new Date(j.next_fire_at);
  const [value,change]=useState(()=>Number.isFinite(+source)?new Date(+source-source.getTimezoneOffset()*60000).toISOString().slice(0,16):"");
  const target=new Date(value);
  const kind=j.trigger?.kind;
  const movable=["once","weekly","daily"].includes(kind)&&+source>Date.now();
  function reschedule(){
    if(!movable||!(+target>Date.now()))return;
    const at=target.toISOString();
    if(kind==="once")send("schedule.save",j.id,()=>ipc.saveScheduleJob({id:j.id,trigger:{...j.trigger,at}}));
    else send("schedule.move_once",j.id,()=>ipc.moveScheduleOnce(j.id,j.next_fire_at,at));
  }
  return <>
    <div className="today-summary">{j.prompt}</div>
    {j.last_state&&<small>上次运行 · {({ok:"成功",failed:"失败",running:"执行中",skipped:"已跳过",timeout:"超时",interrupted:"已中断"})[j.last_state]}</small>}
    {!j.running&&!j.waiting&&<div>
      <button className="today-primary" onClick={()=>send("schedule.run_now",j.id,()=>ipc.runScheduleNow(j.id))}>立即运行</button>
      {movable&&<button aria-expanded={moving} onClick={()=>move(!moving)}>改期</button>}
      <button onClick={()=>send("schedule.toggle",j.id,()=>ipc.toggleScheduleJob(j.id,false))}>暂停</button>
    </div>}
    {moving&&movable&&!j.running&&!j.waiting&&<div>
      <input type="datetime-local" aria-label="改到本地时间" value={value} onChange={e=>change(e.target.value)}/>
      <button disabled={!(+target>Date.now())||+target===+source} onClick={reschedule}>确认仅改本次</button>
    </div>}
  </>;
}

export function GoalActions({goal:g,send}:{goal:GoalInfo;send:Send}){
  const flags=(g.steps??[]).map((_,i)=>!!g.checked?.[i]);
  function save(checked:boolean[],done=false){
    const ticket=crypto.randomUUID();
    const plan={...g,checked,status:done?"done":"active",journey:undefined,routes:undefined,reel:undefined,expeditions:undefined};
    send("goal.save",ticket,()=>ipc.send({v:1,type:"goal.save",ticket,plan}));
  }
  if(g.team)return <small>请在旅程详情中更新同行进度。</small>;
  return <>
    {g.steps?.map((step,i)=><label key={i}><input type="checkbox" checked={flags[i]}
      onChange={()=>save(flags.map((v,k)=>i===k?!v:v))}/>{step}</label>)}
    {flags.every(Boolean)&&<div><button className="today-primary" onClick={()=>save(flags,true)}>完成目标</button></div>}
  </>;
}

// Retain departing rows only for the exit transition. Never leave their actions live.
export function TodayGroup({label,rows,more,motion}:{label:string;rows:ReactElement[];more:()=>void;motion:boolean}){
  const current=rows.slice(0,3);
  const last=useRef(current);
  const [exits,setExits]=useState<{row:ReactElement;index:number}[]>([]);
  useLayoutEffect(()=>{
    if(motion){
      const removed=last.current.map((row,index)=>({row,index})).filter(({row})=>!current.some(c=>c.key===row.key));
      if(removed.length)setExits(removed);
    }
    last.current=current;
  });
  useEffect(()=>{
    if(!exits.length)return;
    const timer=setTimeout(()=>setExits([]),370);
    return ()=>clearTimeout(timer);
  },[exits]);
  const visible:ReactNode[]=[...current];
  if(motion)for(const {row,index} of exits){
    if(!current.some(c=>c.key===row.key))visible.splice(index,0,
      <div key={"exit"+row.key} className="today-exit" aria-hidden="true" ref={el=>{if(el)el.inert=true}}><div>{row}</div></div>);
  }
  return visible.length?<section className={current.length?"":"today-last"}><h2>{label}{rows.length>3&&<button onClick={more}>查看全部 · {rows.length}</button>}</h2>{visible}</section>:null;
}
