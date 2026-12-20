import {Panorama,TeamPanel} from "./ExpeditionPanel";
import {useEffect,useRef,useState} from "react";
import {ipc} from "../lib/ipc";
import type {GoalInfo as Goal,SnapshotMsg,ScheduleJob} from "../types/ipc";
import {GoalJourney,checks} from "./GoalJourney";
import {JourneyLog,stations,resting,idleDays} from "./JourneyLog";
import {RoutePlanner,type Forecast} from "./RoutePlanner";
import "./goalsPage.css";

const states:Record<string,string>={pending:"待开始",active:"进行中",done:"已完成",cancelled:"已取消"};
const blank:Goal={id:"",title:"",status:"pending",steps:[],checked:[]};
function summary(g:Goal){
  const done=checks(g).filter(Boolean).length;
  return (g.steps?.length?done+" / "+g.steps.length+" 阶段":"未分阶段")+(g.due?"　"+g.due+" 截止":"");
}
function rows(g:Goal){
  const flags=checks(g),ids=stations(g);
  return (g.steps??[]).map((text,i)=>({text,id:ids[i]!,done:flags[i]??false}));
}
type Row=ReturnType<typeof rows>[number];
function update(g:Goal,list:Row[]):Goal{
  return {...g,station_ids:list.map(x=>x.id??crypto.randomUUID()),steps:list.map(x=>x.text),checked:list.map(x=>x.done),
    status:g.status==="cancelled"?"cancelled":g.status==="done"&&list.every(x=>x.done)?"done":
      g.status!=="pending"||list.some(x=>x.done)?"active":"pending"};
}
function reorder(g:Goal,from:number,to:number){
  const list=rows(g);
  if(from<0||from>=list.length||to<0||to>=list.length)return g;
  list.splice(to,0,list.splice(from,1)[0]!);
  return update(g,list);
}
function StageList({goal:g,edit,change,disabled,inspect}:{inspect?:(sid:string)=>void;goal:Goal;edit?:boolean;change:(goal:Goal)=>void;disabled:boolean}){
  const source=useRef(-1);
  const items=rows(g);
  return <ol className="waypoints">{items.map((item,i)=><li key={i}
    draggable={!disabled&&!edit} onDragStart={e=>{source.current=i;e.dataTransfer.setData("application/x-yoai-step",String(i))}}
    onDragEnd={()=>{source.current=-1}} onDragOver={e=>{if(source.current>=0)e.preventDefault()}}
    onDrop={e=>{e.preventDefault();if(!disabled&&source.current>=0&&source.current!==i)change(reorder(g,source.current,i));source.current=-1}}>
    <span>{String(i+1).padStart(2,"0")}</span>
    <input type="checkbox" checked={item.done} disabled={disabled} aria-label={"完成阶段 "+(i+1)}
      onChange={()=>{items[i]!.done=!item.done;change(update(g,items))}}/>
    {edit?<input aria-label={"阶段 "+(i+1)} value={item.text} onChange={e=>{items[i]!.text=e.target.value;change(update(g,items))}}/>:
      <button className="way-label" disabled={disabled} aria-pressed={item.done} onClick={()=>{items[i]!.done=!item.done;change(update(g,items))}}>{item.text}</button>}
    {inspect&&<button onClick={()=>inspect(item.id)}>游记</button>}
    <button aria-label="上移" disabled={disabled||!i} onClick={()=>change(reorder(g,i,i-1))}>↑</button>
    <button aria-label="下移" disabled={disabled||i===items.length-1} onClick={()=>change(reorder(g,i,i+1))}>↓</button>
    {edit&&<button aria-label="移除阶段" onClick={()=>change(update(g,items.filter((_,n)=>n!==i)))}>×</button>}
  </li>)}</ol>
}

export function GoalsPage({snap,dark,motion,target,open}:{snap:SnapshotMsg|null;dark:boolean;motion:boolean;target?:string;
  open:(kind:"project"|"session"|"schedule",id:string)=>void}){
  const goals=snap?.goals??[];
  const [id,select]=useState(target??"");
  const g=goals.find(x=>x.id===id)??goals.find(x=>x.status==="active")??goals[0];
  const [mode,setMode]=useState("旅程");
  useEffect(()=>{if(target){select(target);setMode("旅程")}},[target]);
  const [draft,edit]=useState<Goal|null>(null);
  const [jobs,setJobs]=useState<ScheduleJob[]>([]);
  const [busy,lock]=useState(false);
  const [error,fail]=useState("");
  const [setup,setSetup]=useState(false);
  const [showFilm,film]=useState(false);
  const [planning,planRoute]=useState(false);
  const [forecast,showRoute]=useState<Forecast|null>(null);
  const [station,inspect]=useState("");
  useEffect(()=>{inspect("");setSetup(false);film(false);planRoute(false);showRoute(null)},[g?.id,mode]);
  const [preview,play]=useState(0);
  const [query,search]=useState("");
  const ticket=useRef("");
  const timeout=useRef<number>();
  useEffect(()=>{
    const off=ipc.onMessage(m=>{
      if(m.type==="schedule.state")setJobs(m.jobs);
      if(m.type!=="goal.saved"||!ticket.current||m.ticket!==ticket.current)return;
      clearTimeout(timeout.current);ticket.current="";lock(false);
      if(m.error){fail(m.error);return}
      if(m.id)select(m.id);
      edit(null);setSetup(false);planRoute(false);showRoute(null);fail("");
    });
    void ipc.getScheduleState().catch(()=>{});
    return ()=>{off();clearTimeout(timeout.current)};
  },[]);
  function save(plan:Goal){
    if(ticket.current)return;
    lock(true);fail("");
    const key=ticket.current=crypto.randomUUID();
    const reject=(message:string)=>{if(ticket.current===key){ticket.current="";lock(false);fail(message)}};
    timeout.current=window.setTimeout(()=>reject("未收到保存结果，请核对目标状态。"),12000);
    void ipc.send({v:1,type:"goal.save",ticket:key,plan:plan.expedition?{id:plan.id,title:plan.title,status:plan.status,updated_at:plan.updated_at,expedition:plan.expedition}:plan.reroute?{id:plan.id,title:plan.title,status:plan.status,updated_at:plan.updated_at,reroute:plan.reroute}:{...plan,journey:undefined,routes:undefined,reel:undefined,expeditions:undefined}}).catch(e=>reject(String(e)));
  }
  function status(item:Goal,next:string){
    if(next===item.status)return;
    save({...item,paused:false,status:next,checked:item.status==="done"?checks(item).map(()=>false):checks(item)});
  }
  const projects=snap?.projects??[],sessions=snap?.sessions??[];
  const files=(snap?.artifacts??[]).map(a=>a.path);
  const choices=(key:"session_id"|"project_id"|"job_id"|"artifact",label:string,options:{id:string;name:string}[])=>{
    if(!draft)return null;
    const value=draft[key]??"";
    return <label>{label}<select value={value} onChange={e=>edit({...draft,[key]:e.target.value})}>
      <option value="">不关联</option>
      {value&&!options.some(x=>x.id===value)&&<option value={value}>{value}（当前不可见）</option>}
      {options.map(x=><option key={x.id} value={x.id}>{x.name}</option>)}
    </select></label>
  };
  const list=goals.filter(x=>(x.title+" "+x.steps?.join(" ")).toLowerCase().includes(query.trim().toLowerCase()));
  const card=(item:Goal)=><article key={item.id} draggable={!busy} onDragStart={e=>e.dataTransfer.setData("application/x-yoai-goal",item.id)}>
    <button onClick={()=>{select(item.id);setMode("旅程")}}><b>{item.title}</b><small>{summary(item)}</small></button>
    <select aria-label={"状态 "+item.title} disabled={busy} value={item.status} onChange={e=>status(item,e.target.value)}>
      {Object.entries(states).map(([s,t])=><option key={s} value={s}>{t}</option>)}
    </select>
  </article>;
  const project=projects.find(p=>p.id===g?.project_id);
  const session=sessions.find(s=>s.id===g?.session_id);
  const job=jobs.find(j=>j.id===g?.job_id);
  return <main className="goals-page" aria-label="长期目标">
    <div className="goals-inner">
      <header><div><small>{dark?"星际远征":"行山"}　/　{goals.filter(x=>x.status==="done").length} 项已完成</small><h2>长期目标</h2></div>
        <nav>{["旅程","看板","清单"].map(tab=><button key={tab} aria-pressed={tab===mode} onClick={()=>setMode(tab)}>{tab}</button>)}</nav>
        <button className="goal-primary" disabled={busy||!snap} onClick={()=>{fail("");edit(blank)}}>＋ 新建目标</button></header>
      {error&&!draft&&<p role="alert">{error}</p>}
      {mode==="旅程"?<>
        {g&&<div className="journey-toolbar">
          <select aria-label="选择长期目标" value={g.id} onChange={e=>select(e.target.value)}>
            {goals.map(x=><option key={x.id} value={x.id}>{x.title}</option>)}
          </select>
          <button onClick={()=>film(true)}>全景纪念</button>
          {!g.team&&!setup&&!g.paused&&!planning&&["active","pending"].includes(g.status)&&checks(g).includes(false)&&
            <button title="将下一站拆成多条支线" disabled={busy} onClick={()=>setSetup(true)}>并行路线</button>}
          {!g.team&&!setup&&<button aria-expanded={planning} disabled={busy} onClick={()=>{fail("");planRoute(!planning)}}>{planning?"收起规划":g.status==="done"||g.status==="cancelled"?"路线历史":"重新规划"}</button>}
          <span>{g.paused?"休整中":states[g.status]}</span>
          {!g.team&&!setup&&<button disabled={busy} onClick={()=>{fail("");edit({...g,checked:checks(g)})}}>编辑目标</button>}
        </div>}
        <div className={"journey-frame"+(planning?" planning-map":"")}>
          <GoalJourney forecast={forecast} key={g?.id??"empty"} goal={g??blank} dark={dark} motion={motion} preview={preview} rest={!!g&&resting(g)} inspect={inspect}/>
          {motion&&!planning&&!g?.team&&!setup&&<button className="goal-preview" title="演示全程，不改变目标进度" onClick={()=>play(n=>n+1)}>▷ 试播全程</button>}
        </div>
        {g&&showFilm&&<Panorama goal={g} dark={dark} motion={motion} close={()=>film(false)}/>}
        {g&&(g.team||setup)&&<TeamPanel key={g.team?.id??"setup"} goal={g} busy={busy} dark={dark} close={()=>setSetup(false)} send={action=>save({...g,expedition:action})}/>}
        {planning&&g&&<RoutePlanner key={g.id} goal={g} dark={dark} busy={busy} forecast={showRoute} save={save} close={()=>planRoute(false)}/>}
        {!g?<div className="goal-empty"><h3>{dark?"第一条航线，想去哪里？":"从山脚，迈出第一步"}</h3>
          <button onClick={()=>edit(blank)}>创建第一个目标</button></div>:<>
          {!planning&&resting(g)&&<div className="journey-rest">
            <b>{g.paused?"旅程已暂停":(dark?"飞船巡航中":"山亭小憩")+" · 已休息 "+idleDays(g)+" 天"}</b>
            <span>{g.steps?.find((_,i)=>!checks(g)[i])??"回来看看上次的成果吧"}</span>
            <button disabled={busy} onClick={()=>save({...g,paused:false,status:"active",checked:checks(g)})}>继续推进</button>
            {!g.team&&<button disabled={busy} onClick={()=>planRoute(true)}>重新规划</button>}
          </div>}
          {station&&<JourneyLog key={station+g.updated_at} station={station} goal={g} dark={dark} snap={snap} busy={busy}
            save={save} open={id=>open("session",id)} close={()=>inspect("")}/>}
          <div className="goal-summary"><div><h3>{g.title}</h3><small>{summary(g)}</small></div>
            <button onClick={()=>inspect("all")}>{g.status==="done"?(dark?"星海留名":"山河留名"):"旅程记录"}</button>
            {!g.paused&&g.status!=="done"&&g.status!=="cancelled"&&<button disabled={busy} onClick={()=>save({...g,checked:checks(g),paused:true})}>暂时搁置</button>}
            {g.status!=="done"&&g.status!=="cancelled"&&<button disabled={busy} onClick={()=>status(g,"cancelled")}>取消目标</button>}
            {!g.paused&&(!g.team||g.status==="cancelled")&&<button className="goal-primary" disabled={busy} onClick={()=>status(g,g.status==="active"?"done":"active")}>
              {g.status==="active"?"确认完成":g.status==="pending"?"开始旅程":g.status==="done"?"重新开始":"恢复目标"}</button>}</div>
          <StageList goal={g} change={save} inspect={inspect} disabled={busy||!!g.team||!!g.paused||g.status==="cancelled"||g.status==="done"}/>
          {!g.steps?.length&&<><button onClick={()=>edit({...g,steps:[""],checked:[false]})}>＋ 拆分阶段</button><small>添加阶段后即可安排并行路线</small></>}
          <div className="goal-links">
            {project&&<button onClick={()=>open("project",project.id)}>项目 · {project.name} ↗</button>}
            {session&&<button onClick={()=>open("session",session.id)}>对话 · {session.name} ↗</button>}
            {job&&<button onClick={()=>open("schedule",job.id)}>定时 · {job.name} ↗</button>}
            {g.artifact&&<details><summary>产物 · {g.artifact}</summary><pre>{snap?.artifacts?.find(a=>a.path===g.artifact)?.after??"当前会话暂无此产物的预览"}</pre></details>}
          </div>
        </>}
      </>:<>
        <input type="search" aria-label="查找目标" placeholder="搜索目标或阶段" value={query} onChange={e=>search(e.target.value)}/>
        {mode==="看板"?<div className="goal-board">{Object.entries(states).map(([s,t])=><section key={s}
          onDragOver={e=>e.preventDefault()} onDrop={e=>{
            e.preventDefault();const item=goals.find(x=>x.id===e.dataTransfer.getData("application/x-yoai-goal"));if(item)status(item,s);
          }}>
          <h4>{t}　{list.filter(x=>x.status===s).length}</h4>{list.filter(x=>x.status===s).map(card)}
        </section>)}</div>:<div className="goal-list">{list.map(card)}{!list.length&&<p>没有匹配的目标</p>}</div>}
      </>}
      {draft&&<div className="goal-mask"><section role="dialog" aria-label="目标规划" className="goal-editor">
        <h3>{draft.id?"编辑目标":"新建目标"}</h3>
        <fieldset disabled={busy}>
          <label>目标名称<input autoFocus value={draft.title} placeholder="想完成什么？" onChange={e=>edit({...draft,title:e.target.value})}/></label>
          <label>截止日期<input type="date" value={draft.due??""} onChange={e=>edit({...draft,due:e.target.value})}/></label>
          <label>休整提示<select value={draft.reminder_days??7} onChange={e=>edit({...draft,reminder_days:Number(e.target.value)})}>
            {[0,3,7,14,30].map(n=><option key={n} value={n}>{n?n+" 天未更新时在旅程中提示":"关闭旅程提示"}</option>)}
          </select></label>
          <StageList goal={draft} change={edit} edit disabled={busy}/>
          <button onClick={()=>edit(update(draft,[...rows(draft),{text:"",done:false,id:crypto.randomUUID()}]))}>＋ 添加阶段</button>
          <div className="goal-pairs">{choices("project_id","项目",projects)}{choices("session_id","会话",sessions)}
            {choices("job_id","已有定时任务",jobs)}{choices("artifact","当前会话产物",[...new Set(files)].map(path=>({id:path,name:path})))}</div>
          {error&&<p role="alert">{error}</p>}
          <footer><button onClick={()=>{edit(null);fail("")}}>取消</button><button className="goal-primary"
            disabled={!draft.title.trim()||draft.steps?.some(x=>!x.trim())} onClick={()=>{setMode("旅程");save(draft)}}>保存目标</button></footer>
        </fieldset>
      </section></div>}
    </div>
  </main>
}
