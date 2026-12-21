import {createContext,useContext,useEffect,useRef,useState} from "react";
import type {RunState} from "../hooks/useTaskStream";
import {destinations,type Destination} from "../lib/sidebar";
import "./displayMode.css";

export const Calm=createContext(false);
export const DockActivity=createContext<RunState[]>([]);
export const modeKey="yoai-display-mode";
export const calmPinKey="yoai-calm-pins";
export function readCalmPins():Destination[]{
  try{
    const raw:unknown=JSON.parse(localStorage.getItem(calmPinKey)??"[]");
    if(Array.isArray(raw))return [...new Set(raw.filter((id):id is Destination=>destinations.some(d=>d.id===id)))];
  }catch{/* ignore damaged local preferences */}
  return [];
}

export function ModeSwitch({choose}:{choose:(calm:boolean)=>void}){
  const calm=useContext(Calm);
  return <div className="display-switch" role="group" aria-label="界面模式">
    <button aria-pressed={calm} title="自在 · 专注对话，靠近右边缘显示工具" onClick={()=>choose(true)}>自在</button>
    <button aria-pressed={!calm} title="专业 · 常驻工具和详细执行过程" onClick={()=>choose(false)}>专业</button>
  </div>
}

function activeTool(runs:RunState[]){
  for(const r of runs){
    if(r.state!=="running")continue;
    const pending=new Map<string,number>();
    for(const e of r.events){
      if(e.name!=="tool_call"&&e.name!=="tool_result")continue;
      const name=String(e.data.tool??"");
      pending.set(name,Math.max(0,(pending.get(name)??0)+(e.name==="tool_call"?1:-1)));
    }
    for(const [name,n] of pending){
      if(!n)continue;
      if(/browser/i.test(name))return "browser";
      if(/shell|terminal|command/i.test(name))return "terminal";
      if(/file_/i.test(name))return "files";
    }
  }
  return "";
}
export function EdgeTools({open,show,toggle}:{open:(id:string)=>void;show:boolean;toggle:()=>void}){
  const runs=useContext(DockActivity);
  const approval=runs.find(r=>r.approval);
  const latest=runs[runs.length-1];
  const change=latest?.fileChanges.at(-1)?.id;
  const [fresh,setFresh]=useState(false);
  const previous=useRef(change);
  useEffect(()=>{
    if(previous.current===change)return;
    previous.current=change;
    setFresh(!!change);
    const t=setTimeout(()=>setFresh(false),5500);
    return ()=>clearTimeout(t);
  },[change]);
  const tool=activeTool(runs)||(fresh?"delivery":"");
  const name=({browser:"浏览器",terminal:"终端",files:"文件",delivery:"新产物"} as Record<string,string>)[tool];
  return <>
    <button className="edge-grip" aria-label="工作工具栏" aria-expanded={show} title="工作工具栏" onClick={toggle}/>
    {(approval||name)&&<button className="edge-activity" onClick={e=>{
      if(approval){
        const permit=e.currentTarget.closest(".chat-layout")?.querySelector<HTMLElement>(".permit");
        permit?.scrollIntoView({block:"center"});
        if(permit){permit.tabIndex=-1;permit.focus({preventScroll:true})}
      }else open(tool);
    }}>{approval?"待审批":name}</button>}
  </>;
}
