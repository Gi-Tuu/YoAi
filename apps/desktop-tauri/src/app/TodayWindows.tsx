import {useEffect,useState,type PointerEvent} from "react";
import {listen} from "@tauri-apps/api/event";
import {ipc} from "../lib/ipc";
import {panelId} from "../lib/panels";
import {DeskMark} from "../components/DeskMark";
import type {Card} from "../components/Workspace";
import type {BusinessStateMsg,RuntimeMsg,ScheduleStateMsg,SnapshotMsg} from "../types/ipc";
import {Approval,GoalActions,ScheduleActions,useTodayCommand} from "./TodayActions";
import {todayIds,type TodayKind,readSubject} from "../lib/todaySlots";

const names={goals:"长期目标",business:"业务任务",schedule:"定时任务",knowledge:"个人事实"};
export type TodayLaunch={kind:TodayKind;key:string;pointer?:PointerEvent;firstMove?:globalThis.PointerEvent;source:HTMLElement;split:boolean};
// Keep normal row clicks (and touch scrolling) intact until an actual drag starts.
export function rowDrag(kind:TodayKind,key:string){
  return (down:PointerEvent<HTMLElement>)=>{
    if(down.button!==0||down.pointerType==="touch")return;
    const source=down.currentTarget;
    const icon=source.parentElement?.querySelector<HTMLElement>(".today-handle");
    if(!icon)return;
    const controller=new AbortController();
    const options={signal:controller.signal};
    const stop=()=>controller.abort();
    window.addEventListener("pointerup",stop,options);
    window.addEventListener("pointercancel",stop,options);
    window.addEventListener("blur",stop,options);
    window.addEventListener("pointermove",e=>{
      if(e.pointerId!==down.pointerId||Math.hypot(e.clientX-down.clientX,e.clientY-down.clientY)<6)return;
      stop();
      if(!source.isConnected||!(e.buttons&1))return;
      window.dispatchEvent(new CustomEvent<TodayLaunch>("yoai:today-window",{detail:{kind,key,source:icon,pointer:down,firstMove:e,split:false}}));
    },options);
  };
}

export function TodayHandle({kind,item,label}:{kind:TodayKind;item:string;label:string}){
  const launch=(source:HTMLElement,split:boolean,pointer?:PointerEvent)=>{
    window.dispatchEvent(new CustomEvent<TodayLaunch>("yoai:today-window",{detail:{kind,key:item,source,pointer,split}}));
  };
  return <button className="today-handle" aria-label={"打开小窗 · "+label} title="拖出小窗 · 单击打开 · Shift + 单击分屏"
    onPointerDown={e=>{if(!e.button)launch(e.currentTarget,e.shiftKey,e)}}
    onClick={e=>{if(!e.detail)launch(e.currentTarget,e.shiftKey)}}>
    <DeskMark compact id={"today-"+kind}/>
  </button>;
}

export type TodayData={snap:SnapshotMsg|null;ready:boolean;biz?:BusinessStateMsg;jobs?:ScheduleStateMsg};
export function todayCards(data:TodayData):Card[]{
  return todayIds.map(id=>{
    const subject=readSubject(id);
    const kind=subject?.kind;
    const item=subject?.key;
    const name=kind==="goals"?data.snap?.goals?.find(g=>g.id===item)?.title:
      kind==="business"?data.biz?.tasks.find(t=>t.id===item)?.title:
      kind==="schedule"?data.jobs?.jobs.find(j=>j.id===item)?.name:undefined;
    return {id,title:name|| (kind?names[kind]:"今日概览"),panelTitle:kind?names[kind]:undefined,
      width:366,height:330,dockHidden:!kind,
      body:subject?<TodayWindow key={kind+":"+item} {...data} kind={subject.kind} item={subject.key}/>:null};
  });
}

function TodayWindow({snap,ready,biz,jobs,kind,item}:TodayData&{kind:TodayKind;item:string}){
  const [tasks,setTasks]=useState<BusinessStateMsg>();
  const [schedule,setSchedule]=useState<ScheduleStateMsg>();
  const [error,fail]=useState("");
  const {busy,send,message}=useTodayCommand();
  useEffect(()=>{
    if(!ready||biz||jobs||kind==="knowledge"||(kind==="goals"&&!panelId))return;
    let live=true;
    let timer:number|undefined;
    const report=(e:unknown)=>{if(live)fail(String(e))};
    const receive=(m:RuntimeMsg)=>{
      if(m.type==="business.state"&&kind==="business"){setTasks(m);fail("")}
      if(m.type==="schedule.state"&&kind==="schedule"){setSchedule(m);fail("")}
      if(kind==="schedule"&&(m.type==="schedule.run_started"||m.type==="schedule.run_finished")&&m.run.job_id===item){
        clearTimeout(timer);
        timer=window.setTimeout(()=>void ipc.getScheduleState().catch(report),200);
      }
    };
    const off=ipc.onMessage(receive);
    // Desktop webviews have their own IPC subscriber. Do not initiate a second runtime handshake.
    const stop=panelId?listen<RuntimeMsg>("runtime://message",({payload:m})=>{
      if(live&&(m.type.startsWith(kind+".")||(kind==="goals"&&m.type==="goal.saved")))ipc.inject(m);
    }):undefined;
    void Promise.resolve(stop).then(async()=>{
      if(!live)return;
      if(kind==="business")await ipc.getBusinessState();
      if(kind==="schedule")await ipc.getScheduleState();
    }).catch(report);
    return ()=>{live=false;clearTimeout(timer);off();void stop?.then(fn=>fn()).catch(()=>{})};
  },[ready,kind,item,!!biz,!!jobs]);
  const task=(biz??tasks)?.tasks.find(t=>t.id===item);
  const job=(jobs??schedule)?.jobs.find(j=>j.id===item);
  const goal=snap?.goals?.find(g=>g.id===item);
  const loading=kind==="schedule"?!(jobs??schedule):kind==="business"?!(biz??tasks):!snap;
  const facts=Object.entries(snap?.facts??{});
  const status:Record<string,string>={running:"执行中",waiting_approval:"等待审批",completed:"已完成",failed:"未完成",queued:"排队中",cancelled:"已取消",draft:"草稿",active:"进行中",done:"已完成",pending:"待开始"};
  const disabled=!ready||busy||(kind==="schedule"&&!(jobs??schedule)?.enabled)||(kind==="business"&&!(biz??tasks)?.enabled);
  return <div className="today-window today-fold" data-open="true">
    {(error||message)&&<small role="status">{error||message}</small>}
    <fieldset disabled={disabled}>
      {loading?<small>{error?"无法加载，请重新打开":"正在同步…"}</small>:
      kind==="knowledge"?(facts.length?facts.map(([name,value])=><div className="today-fact" key={name}><small>{name}</small>{value}</div>):"还没有个人事实。"):
      kind==="goals"&&goal?<><strong>{goal.title}</strong><small>{goal.paused?"已暂停":status[goal.status]}　{goal.due}</small>
        {!goal.paused&&["active","pending"].includes(goal.status)?<GoalActions goal={goal} send={send}/>:
          goal.steps?.map((step,i)=><div key={i}>{goal.checked?.[i]?"✓ ":"· "}{step}</div>)}</>:
      kind==="business"&&task?<><strong>{task.title}</strong><small>{status[task.status]} · {task.steps_done??0} / {task.steps_total??0} 步</small>
        {task.status==="waiting_approval"&&task.pending_approval?
          <Approval key={task.pending_approval.step_id} id={item} p={task.pending_approval} send={send}/>:
          <div className="today-summary">{task.last_error||task.description}</div>}</>:
      kind==="schedule"&&job?<><strong>{job.name}</strong><small>{job.schedule_text} · {job.running?"执行中":job.waiting?"等待中":!job.enabled?"已暂停":job.next_fire_at?new Date(job.next_fire_at).toLocaleString():"等待触发"}</small>
        {job.enabled?<ScheduleActions key={job.next_fire_at} job={job} send={send}/>:<div><button onClick={()=>send("schedule.toggle",item,()=>ipc.toggleScheduleJob(item,true))}>恢复定时任务</button></div>}</>:
      <small>此项已不在当前列表中。</small>}
    </fieldset>
  </div>;
}
