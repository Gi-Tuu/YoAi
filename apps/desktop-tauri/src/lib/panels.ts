import {todayIds,readSubject} from "./todaySlots";
import {notesEnabled} from "./notesExtension";
import type { Delivery } from "../components/FileChanges";
import type { QueueAction, QueueView } from "../components/Queue";
import { useEffect, useRef, useSyncExternalStore, type SetStateAction } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import type { RunState } from "../hooks/useTaskStream";
import type { SnapshotMsg } from "../types/ipc";


const ids = [...todayIds,"comm-rooms","comm-agents","reader","delivery","queue","facts","goals","memory","browser","terminal","files","tools","wb-traffic","wb-notes","wb-keys","wb-memos"];
const query = new URLSearchParams(location.search).get("panel") ?? "";
export const panelId = ids.includes(query) ? query : "";
export const nativePanels = "__TAURI_INTERNALS__" in window && typeof BroadcastChannel !== "undefined";
const bus = nativePanels ? new BroadcastChannel("yoai-panels-v1") : null;
type Fields = Record<string, unknown>;
type Frame = {width:number; height:number; saved?:number[];grab?:number[]};
export type Packet = {
  delivery?:Delivery|null;
  queue?:QueueView;
  id:string; ready:boolean; theme:string; snap:Partial<SnapshotMsg>;
  runs:[string,Pick<RunState,"startedAt"|"endedAt"|"state"|"events"|"approval"|"receipt">][]; fields?:Fields;
};
type Message = {id:string} & (
  {type:"revert";session:string;change:string} | {type:"queue"; action:QueueAction} | {type:"ready"} | {type:"state"; value:Packet} |
  {type:"edit"; field:string; value:unknown} |
  {type:"run"; command:string; runId:string} |
  {type:"approval"; runId:string; seq:number; allow:boolean}
);
const fields: Fields = {};
const changes = new Set<()=>void>();
const subscribe = (fn:()=>void) => { changes.add(fn); return () => { changes.delete(fn); }; };
function notify() { changes.forEach(fn=>fn()); }
export type DockBounds=[number,number,number,number,number];
export const dockOrigins=new Map<string,DockBounds>();
let detached:string[] = [];
const pending = new Set<string>();
export function useDetached() { return useSyncExternalStore(subscribe,()=>detached); }
const layoutKey = "yoai.panels.open";
export const frameKey = (id:string) => "yoai.panel.geometry."+id;
function mark(id:string,open:boolean) {
  detached = detached.filter(item=>item!==id);
  if (open) detached.push(id);
  notify();
  try {localStorage.setItem(layoutKey, JSON.stringify(detached));} catch { /* session only */ }
}
export async function popOut(id:string, frame:Frame, restore=false) {
  if (!nativePanels || pending.has(id) || (id==="wb-notes"&&!notesEnabled())) return;
  pending.add(id);
  dockOrigins.delete(id);
  try {
    let bounds=frame;
    try {
      const prev=JSON.parse(localStorage.getItem(frameKey(id))??"null");
      if (prev&&!frame.grab) bounds={width:prev.width,height:prev.height,saved:restore?prev.saved:undefined};
    } catch { /* use current size */ }
    await invoke("panel_open",{id,...bounds,saved:bounds.saved??null});
    mark(id,true);
  } finally {pending.delete(id);}
}

// Only transient UI state crosses webviews. Never store URLs, commands or files on disk.
export function usePanelField<T>(id:string, name:string, initial:T) {
  const key=id+"."+name;
  const current=useSyncExternalStore(subscribe,()=>fields[key]);
  const set=(update:SetStateAction<T>)=>{
    const previous=key in fields ? fields[key] as T : initial;
    const value=typeof update==="function" ? (update as (v:T)=>T)(previous) : update;
    fields[key]=value;
    if (panelId===id) bus?.postMessage({type:"edit",id,field:key,value});
    notify();
  };
  return [current===undefined?initial:current as T,set] as const;
}

export const fileMime="application/x-yoai-work-file";
type DragFile={root:string;path:string;token:string};
export function takeWorkFile(token:string){
  const file=fields["files.drag"] as DragFile|undefined;
  if(!file||file.token!==token)return;
  delete fields["files.drag"];
  return file;
}

export type ReadView={path:string;text:string;truncated:boolean};
export function showReader(content:ReadView){
  if(panelId==="files"){
    bus?.postMessage({type:"edit",id:"files",field:"files.reader",value:content});
    return;
  }
  fields["reader.document"]=content;
  notify();
  bus?.postMessage({type:"edit",id:"reader",field:"reader.document",value:content});
  window.dispatchEvent(new Event("yoai:read"));
}

export function connectPanel(receive:(value:Packet)=>void) {
  const handler=({data}:MessageEvent<Message>)=>{
    if(panelId==="reader"&&data.id==="reader"&&data.type==="edit"&&data.field==="reader.document"){
      fields[data.field]=data.value;notify();return;
    }
    if (data.type!=="state" || data.id!==panelId) return;
    if (data.value.fields) {Object.assign(fields,data.value.fields);notify();}
    receive(data.value);
  };
  bus?.addEventListener("message",handler);
  bus?.postMessage({type:"ready",id:panelId});
  return ()=>bus?.removeEventListener("message",handler);
}
export function runFromPanel(command:string) {
  const runId="r_"+crypto.randomUUID();
  bus?.postMessage({type:"run",id:panelId,command,runId});
  return runId;
}
export function answerFromPanel(runId:string,allow:boolean,seq:number) {
  bus?.postMessage({type:"approval",id:panelId,runId,allow,seq});
}

export function selectRemoteRoom(target:string) {
  bus?.postMessage({type:"edit",id:panelId,field:panelId+".room",value:target});
}

export function queueFromPanel(action:QueueAction) {
  bus?.postMessage({type:"queue",id:"queue",action});
}
export function revertFromPanel(session:string,change:string){
  bus?.postMessage({type:"revert",id:"delivery",session,change});
}
type Host = { delivery:Delivery|null;revert:(session:string,id:string)=>void;queue:QueueView; queueAction:(action:QueueAction)=>void; snap:SnapshotMsg|null; ready:boolean; theme:string; runs:Map<string,RunState>;
  run:(command:string,runId:string)=>string; answer:(runId:string,allow:boolean,seq:number)=>void;
  error:(message:string)=>void; returned:(id:string)=>void };
function publish(id:string,host:Host,init=false) {
  const snap=host.snap;
  const value:Packet={id,theme:host.theme,ready:host.ready,runs:[],snap:{}};
  if(id==="files")value.snap.current_id=snap?.current_id;
  if(id==="delivery") value.delivery=host.delivery;
  if(id==="queue") value.queue=host.queue;
  const subject=readSubject(id);
  if(subject?.kind==="goals")value.snap.goals=snap?.goals?.filter(g=>g.id===subject.key);
  if(subject?.kind==="knowledge")value.snap.facts=snap?.facts;
  if(id==="facts") value.snap.facts=snap?.facts;
  if(id==="goals") value.snap.goals=snap?.goals;
  if(id==="memory") value.snap.write_stats=snap?.write_stats;
  if(init) value.fields=Object.fromEntries(Object.entries(fields).filter(([k])=>k.startsWith(id+".")));
  if(id.startsWith("comm-"))value.fields={"comm-rooms.selection":fields["comm-rooms.selection"]??""};
  if(id==="terminal") {
    const entries=(fields["terminal.history"]??[]) as {runId:string}[];
    for(const {runId} of entries) {
      const r=host.runs.get(runId);
      if(r) value.runs.push([runId,{startedAt:r.startedAt,endedAt:r.endedAt,state:r.state,approval:r.approval,receipt:r.receipt,
        events:r.events.filter(e=>["tool_result","error","permission_denied","budget_exceeded"].includes(e.name))}]);
    }
  }
  bus?.postMessage({id,type:"state",value});
}

export function usePanelHost(host:Host) {
  const current=useRef(host);
  current.current=host;
  const active=useDetached();
  useEffect(()=>{
    if(active.includes("queue")) publish("queue",current.current);
  },[host.queue,active]);
  useEffect(()=>{
    if(active.includes("delivery"))publish("delivery",current.current);
  },[host.delivery,active]);
  const room=useSyncExternalStore(subscribe,()=>fields["comm-rooms.selection"]);
  useEffect(()=>{
    for(const id of active)if(id.startsWith("comm-"))publish(id,current.current);
  },[room,active]);
  const lastTerminal=useRef<RunState[]>([]);
  useEffect(()=>{
    if(!bus) return;
    let alive=true;
    const handler=({data:m}:MessageEvent<Message>)=>{
      if (!ids.includes(m.id)) return;
      const h=current.current;
      if (m.type==="ready") { publish(m.id,h,true); return; }
      if(!detached.includes(m.id) && !pending.has(m.id)) return;
      if(m.id==="delivery"&&m.type==="revert"){
        const d=h.delivery;
        if(d&&!d.readonly&&d.session===m.session&&d.records.some(r=>r.id===m.change))h.revert(m.session,m.change);
        return;
      }
      if(m.id==="queue" && m.type==="queue"){ h.queueAction(m.action);return; }
      if(m.type==="edit" && m.field.startsWith(m.id+".")) {
        if(m.id.startsWith("comm-") && m.field===m.id+".room" && typeof m.value==="string"){
          fields["comm-rooms.selection"]=m.value;
          notify();
          h.returned(m.id);
          return;
        }
        if(m.field==="files.reader"){showReader(m.value as ReadView);return}
        fields[m.field]=m.value; notify();
      } else if(m.id==="terminal" && m.type==="run") {
        if(h.ready) h.run(m.command,m.runId);
      } else if(m.id==="terminal" && m.type==="approval") {
        const r=h.runs.get(m.runId);
        const entries=(fields["terminal.history"]??[]) as {runId:string}[];
        if(!r?.approval || !entries.some(entry=>entry.runId===m.runId)) return;
        if (r.approval.seq === m.seq) h.answer(m.runId,m.allow,m.seq);
      }
    };
    bus.addEventListener("message",handler);
    const incoming=listen<[string,DockBounds]>("workspace://docking",({payload:[id,rect]})=>{
      if(alive&&ids.includes(id)&&rect.length===5&&rect.every(Number.isFinite))dockOrigins.set(id,rect);
    });
    const off=listen<string>("workspace://closed",({payload:id})=>{
      if(!alive) return;
      mark(id,false);
      if(id!=="queue" || current.current.queue.items.length) current.current.returned(id);
    });
    void off.then(()=>{
      if(!alive) return;
      try {
        const saved=JSON.parse(localStorage.getItem(layoutKey)??"[]");
        for(const id of ids.filter(k=>k!=="reader" && k!=="delivery" && k!=="queue" && saved.includes(k))) {
          void popOut(id,{width:420,height:360},true).catch(e=>current.current.error(String(e)));
        }
      } catch { /* no saved windows */ }
    });
    return ()=>{alive=false;bus.removeEventListener("message",handler);void off.then(remove=>remove());void incoming.then(remove=>remove());};
  },[]);
  useEffect(()=>{
    for(const id of active) publish(id,current.current);
  },[active,host.snap,host.theme,host.ready]);
  useEffect(()=>{
    if(!active.includes("terminal")) return;
    const entries=(fields["terminal.history"]??[]) as {runId:string}[];
    const runs=entries.flatMap(entry=>host.runs.get(entry.runId)??[]);
    const prior=lastTerminal.current;
    if(runs.length===prior.length && runs.every((run,i)=>run.runId===prior[i]?.runId &&
      run.approval===prior[i]?.approval && run.events===prior[i]?.events && run.state===prior[i]?.state)) return;
    lastTerminal.current=runs;
    publish("terminal",current.current);
  },[host.runs,active]);
}
