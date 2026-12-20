import {useEffect,useRef,useState} from "react";
import type {GoalInfo as Goal,JourneyEvent,SnapshotMsg,FileChangeRecord} from "../types/ipc";
import {ipc} from "../lib/ipc";
import {checks} from "./GoalJourney";

export const stations=(g:Goal)=>g.steps?.map((_,i)=>g.station_ids?.[i]??"old-"+i)??[];
export function idleDays(g:Goal,now=Date.now()){
  return Math.max(0,Math.floor((now-Date.parse(g.updated_at??g.created_at??""))/86400000))||0;
}
export function resting(g:Goal){
  return !!g.paused||(["pending","active"].includes(g.status)&&!!(g.reminder_days??7)&&idleDays(g)>=(g.reminder_days??7));
}
const names={arrive:"抵达",undo:"重新打开",finish:"完成目标",note:"进展",pause:"休整",resume:"出发"};
function date(t:string){return new Date(t).toLocaleString("zh-CN",{hour12:false})}
export function JourneyLog({goal:g,station,open,save,busy,close,dark,snap}:{goal:Goal;station:string;open:(sid:string)=>void;
 save:(g:Goal)=>void;busy:boolean;close:()=>void;dark:boolean;snap:SnapshotMsg|null}){
  const [note,setNote]=useState("");
  const i=stations(g).indexOf(station),log=g.journey??[];
  const rows=log.filter(e=>i<0||e.station===station).reverse();
  const end=log.filter(e=>e.kind==="finish").at(-1);
  const days=end&&g.created_at?Math.max(1,Math.ceil((Date.parse(end.at)-Date.parse(g.created_at))/86400000)):0;
  const title=i>=0?g.steps?.[i]:end?(dark?"星海留名":"山河留名"):"旅程记录";
  return <section className="journey-log" aria-label="里程碑详情">
    <button className="log-close" aria-label="收起记录" onClick={close}>×</button>
    <small>{i>=0?"第 "+(i+1)+" 站":g.title}</small><h3>{title}</h3>
    {i<0&&end&&<p>{date(end.at)} · 历时 {days} 天 · {end.stages?.length} 个阶段<br/>{end.stages?.join("　/　")}</p>}
    {i>=0&&g.status!=="done"&&g.status!=="cancelled"&&<form onSubmit={e=>{
      e.preventDefault();if(note.trim()&&!busy)save({...g,status:"active",paused:false,evidence:{station,note:note.trim()}});
    }}><input maxLength={600} placeholder="记下这一站的进展" value={note} onChange={e=>setNote(e.target.value)}/>
      <button disabled={!note.trim()||busy}>记录进展</button></form>}
    {!rows.length&&<p>{i>=0&&checks(g)[i]?"已抵达，未记录时间":"暂无记录"}</p>}
    {rows.map((e:JourneyEvent,k)=><div className="journal-entry" key={k}>
      <small>{date(e.at)}　{names[e.kind]}</small>
      {i<0&&<b>　{e.label}</b>}{e.note&&<p>{e.note}</p>}
      {e.file&&<details><summary>成果 · {e.file}</summary><pre>{snap?.artifacts?.find(a=>a.path===e.file&&a.session_id===e.session&&(!e.run||a.run_id===e.run))?.after??"请在来源会话中查看文件"}</pre></details>}
      {e.session&&snap?.sessions.some(s=>s.id===e.session)&&<button onClick={()=>open(e.session!)}>回到来源对话 ↗</button>}
    </div>)}
  </section>
}

function compact(t:string){return t.toLowerCase().replace(/[^\p{L}\p{N}]/gu,"")}
export function matchStage(snap:SnapshotMsg,input:string,reply:string,run:string){
  const body=compact(reply),question=compact(input);
  const project=snap.sessions.find(s=>s.id===snap.current_id)?.project_id;
  let best:{g:Goal;i:number;score:number}|undefined;
  for(const g of snap.goals){
    if(g.team||g.paused||!["active","pending"].includes(g.status)||g.journey?.some(e=>e.run===run))continue;
    if(g.session_id&&g.session_id!==snap.current_id||g.project_id&&g.project_id!==project)continue;
    const done=checks(g);
    for(const [i,label] of (g.steps??[]).entries()){
      const text=compact(label).replace(/^(完成|实现|优化|准备|整理|制作|开发|测试)/,"");
      if(done[i]||text.length<2)continue;
      const linked=!!(g.session_id||g.project_id||(compact(g.title)&&question.includes(compact(g.title))));
      const score=(body.includes(text)?3:0)+(question.includes(text)?2:0)+(linked?1:0);
      if(score>=3&&(text.length>=4||linked||score>=5)&&(!best||score>best.score))best={g,i,score};
    }
  }
  return best;
}
export function GoalHint({snap,input,reply,files,run,dark,motion}:{snap:SnapshotMsg;input:string;reply:string;files?:FileChangeRecord[];run:string;dark:boolean;motion:boolean}){
  const key="yoai-ignore-"+run;
  const [hidden,hide]=useState(()=>localStorage.getItem(key)==="1");
  const [error,fail]=useState("");
  const [busy,lock]=useState(false);
  const anchor=useRef<HTMLDivElement>(null);
  const pending=useRef("");
  const timer=useRef<number>();
  useEffect(()=>{
    const off=ipc.onMessage(m=>{
      if(m.type!=="goal.saved"||!pending.current||pending.current!==m.ticket)return;
      clearTimeout(timer.current);pending.current="";lock(false);
      if(m.error){fail(m.error);return}
      const a=anchor.current?.getBoundingClientRect(),b=document.querySelector('[data-tile="goals"]')?.getBoundingClientRect();
      if(a&&b&&motion&&!matchMedia("(prefers-reduced-motion: reduce)").matches){
        const dot=document.createElement("span");
        dot.className="journey-spark";dot.textContent=dark?"✦":"●";
        document.body.append(dot);
        const x=a.right-30,y=a.top+20;
        const flight=dot.animate([{transform:"translate("+x+"px,"+y+"px)"},{transform:"translate("+((b.x+x)/2)+"px,"+(Math.min(y,b.y)-66)+"px) scale(1.5)"},{transform:"translate("+(b.x+b.width/2)+"px,"+(b.y+b.height/2)+"px) scale(.3)",opacity:0}],{duration:800,easing:"ease-in-out"});
        flight.onfinish=()=>dot.remove();
      }
      hide(true);
    });
    return ()=>{clearTimeout(timer.current);off()};
  },[dark,motion]);
  const hit=hidden?null:matchStage(snap,input,reply,run);
  if(!hit)return null;
  const {g,i}=hit;
  const file=files?.find(f=>f.run_id===run&&f.action!=="revert")?.path;
  function record(done:boolean){
    if(pending.current)return;
    const flags=checks(g);flags[i]=done;
    const ticket=pending.current=crypto.randomUUID();
    lock(true);fail("");
    timer.current=window.setTimeout(()=>{if(pending.current===ticket){pending.current="";lock(false);fail("未收到保存结果，请核对旅程记录")}},12000);
    void ipc.send({v:1,type:"goal.save",ticket,plan:{...g,journey:undefined,routes:undefined,reel:undefined,expeditions:undefined,status:"active",checked:flags,
      evidence:{station:stations(g)[i]!,note:reply.slice(0,240),session:snap.current_id,run,file}}})
      .catch(e=>{pending.current="";lock(false);fail(String(e))});
  }
  return <div ref={anchor} className="goal-hint">
    <small>可能推进了「{g.title}」</small><strong>{g.steps?.[i]}</strong>
    <details><summary>查看将保存的回复摘录{file?"与文件路径":""}</summary>{reply.slice(0,240)}<br/>{file}</details>
    <button disabled={busy} onClick={()=>record(true)}>确认完成阶段</button>
    <button disabled={busy} onClick={()=>record(false)}>记录部分进展</button>
    <button disabled={busy} onClick={()=>{localStorage.setItem(key,"1");hide(true)}}>忽略</button>
    {error&&<p>{error}</p>}
  </div>
}
