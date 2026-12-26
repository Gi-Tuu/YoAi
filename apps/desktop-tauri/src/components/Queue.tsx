import { createContext, useContext, useEffect, useRef, useState, type PointerEvent } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { nativePanels, panelId } from "../lib/panels";
import "./Queue.css";

export type QueueView = { items:{id:string;text:string}[]; paused:boolean; editing:string|null; draft:string; motion:boolean };
export type QueueAction =
  | {kind:"pause"; value:boolean}
  | {kind:"move"; id:string; to:number}
  | {kind:"draft"; id:string; text:string}
  | {kind:"save"; id:string; text:string}
  | {kind:"remove"|"edit"|"cancel"|"now"; id:string};
export type QueueState = QueueView & {act:(action:QueueAction)=>void; slot?:HTMLElement|null};
export const QueueContext = createContext<QueueState|null>(null);

const icons = {
  desktop:"M3 4h18v13H3zM9 21h6m-3-4v4", attachment:"M8 12.5 14.4 6a2.5 2.5 0 0 1 3.6 3.5l-8.1 8.1a4 4 0 0 1-5.7-5.7l8-8",
  share:"M12 14V3m-4 4 4-4 4 4M6 10H4v9h16v-9h-2",
  command:"m6 6 5 5-5 5m6 0h6",
  sidechat:"M21 11.5a8.5 8.5 0 0 1-8.5 8.5c-1.4 0-2.7-.3-3.9-.9L3 20l1.4-4.1A8.5 8.5 0 1 1 21 11.5z",
  grip:"M5 9h14M5 14h14", edit:"m5 15 10-10 4 4-10 10-5 1zM13 7l4 4",
  remove:"M6 6l12 12M6 18 18 6", first:"M5 4h14M12 20V8m-5 5 5-5 5 5",
  now:"m5 5 10 7-10 7zM19 5v14", pause:"M8 5v14M16 5v14", resume:"M6 5v14l13-7z",
  pop:"M6 18 18 6M7 6h11v11", sort:"M9 5v.5M15 5v.5M9 12v.5M15 12v.5M9 19v.5M15 19v.5",
  lock:"M7 10V7a5 5 0 0 1 10 0v3M5 10h14v11H5z", unlock:"M7 10V7a5 5 0 0 1 9.8-1.6M5 10h14v11H5z"
};
export function Glyph({name}:{name:keyof typeof icons}) {
  return <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeLinecap="round" strokeLinejoin="round" strokeWidth={name==="sort"?3:1.7} aria-hidden="true"><path d={icons[name]}/></svg>;
}

export function QueueList({grab,pop,open}:{grab?:(e:PointerEvent)=>void;pop?:()=>void;open?:()=>void}) {
  const q=useContext(QueueContext);
  const [expanded,expand]=useState(false);
  const [sticky,pin]=useState(false);
  const [target,mark]=useState("");
  const label=useRef<HTMLButtonElement>(null);
  const editor=useRef<HTMLTextAreaElement>(null);
  const list=useRef<HTMLDivElement>(null);
  const timer=useRef<number>();
  const sorting=useRef("");
  const n=q?.items.length??0;
  useEffect(()=>()=>clearTimeout(timer.current),[]);
  useEffect(()=>{
    if(panelId==="queue" && q && !n) void getCurrentWindow().close();
  },[!!q,n]);
  useEffect(()=>{
    if(!n){
      clearTimeout(timer.current);
      expand(false);pin(false);mark("");sorting.current="";
    }
  },[n]);
  if(!q || !n) return null;
  const {act,items,editing,draft,paused}=q;
  const full=!grab||expanded||sticky||!!editing;
  const status=paused?"队列已暂停":editing?"编辑中 · 暂停发送":full?"待发送":"下一条";
  const preview=items[0]!.text.replace(/\s+/g," ").trim();
  function toggle() {
    clearTimeout(timer.current);
    pin(!sticky);expand(false);
  }
  function hover(on:boolean) {
    clearTimeout(timer.current);
    timer.current=window.setTimeout(()=>{
      if(on || !list.current?.contains(document.activeElement)) expand(on);
    },on?125:260);
  }
  function prioritize(id:string) {
    act({kind:"move",id,to:0});
    if(list.current) list.current.scrollTop=0;
  }
  function sort(e:PointerEvent,end=false) {
    if(!sorting.current || !list.current || !items.some(item=>item.id===sorting.current)) return;
    const rows=Array.from(list.current.querySelectorAll<HTMLElement>("[data-queue-id]"));
    const y=e.clientY;
    const rect=list.current.getBoundingClientRect();
    if(y<rect.top+18) list.current.scrollTop-=12;
    if(y>rect.bottom-18) list.current.scrollTop+=12;
    if(!rows.length)return;
    const distance=(row:HTMLElement)=>{
      const bounds=row.getBoundingClientRect();
      return Math.max(0,bounds.top-y,y-bounds.bottom);
    };
    const closest=rows.reduce((best,r)=>distance(r)<distance(best)?r:best);
    mark(end?"":closest.dataset.queueId!);
    if(end) {
      act({kind:"move",id:sorting.current,to:rows.indexOf(closest)});
      sorting.current="";
    }
  }
  return <div className={grab?"paper-stack":"paper-window"} data-full={full} data-motion={q.motion} data-paused={paused || !!editing}
    onBlur={e=>{if(grab&&!e.currentTarget.contains(e.relatedTarget))hover(false);}}
    onPointerEnter={()=>grab&&hover(true)} onPointerLeave={()=>{if(grab&&!sorting.current) hover(false);}}
    onKeyDown={e=>{if(e.key==="Escape"&&grab&&!editing&&!e.nativeEvent.isComposing){
      e.stopPropagation();clearTimeout(timer.current);pin(false);expand(false);label.current?.focus();
    }}}>
    <div className="paper-head">
      {grab && <button className="paper-handle" title="拖动整组 · 右侧分屏 · 拖出窗口独立" onPointerDown={grab}
        onClick={toggle} aria-expanded={full} aria-pressed={sticky}><Glyph name="grip"/></button>}
      <button ref={label} className="paper-label" aria-label={status+"，"+n+" 条，"+preview}
        aria-expanded={grab?full:undefined} title={grab?(sticky?"收起队列":"固定展开 · 可整组拖动"):undefined}
        onPointerDown={grab} onClick={toggle} disabled={!grab}>
        <b>{n}</b><strong aria-live="polite">{status}</strong>
        {!full && !paused && <span data-text={preview}/>}
      </button>
      <button title={paused?"继续发送":"暂停队列"} onClick={()=>act({kind:"pause",value:!paused})}>
        <Glyph name={paused?"resume":"pause"}/></button>
      {open && <button title="展开为浮窗" onClick={open}><Glyph name="pop"/></button>}
      {pop&&nativePanels&&<button title="独立到桌面" onClick={pop}><Glyph name="desktop"/></button>}
    </div>
    <div className="queue-tabs" ref={list} role="list" aria-label="待发送队列">
      {items.map(({id,text},i)=><div key={id} className="queue-tab" data-queue-id={id} data-target={target===id}
        role="listitem" data-next={i===0} aria-current={i===0?"step":undefined} style={{animationDelay:Math.min(6,i)*27+"ms"}}>
        {editing===id ? <>
          <textarea autoFocus aria-label="编辑待发送消息" ref={editor} defaultValue={draft}
            onChange={e=>act({kind:"draft",id,text:e.target.value})}
            onKeyDown={e=>{if(e.nativeEvent.isComposing){e.stopPropagation();return;}
              if(e.key==="Escape"){e.stopPropagation();act({kind:"cancel",id});}
              if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();act({kind:"save",id,text:editor.current?.value??draft});}}}/>
          <button disabled={!draft.trim()} onClick={()=>act({kind:"save",id,text:editor.current?.value??draft})}>保存</button>
          <button onClick={()=>act({kind:"cancel",id})}>取消</button>
        </> : <>
          <button className="paper-sort" aria-label={i===0?"下一条，拖动排序":"第 "+(i+1)+" 条，拖动排序"} title="拖动排序 · 方向键调整" onPointerDown={e=>{
            e.stopPropagation();sorting.current=id;e.currentTarget.setPointerCapture(e.pointerId);
          }} onPointerMove={e=>sort(e)} onPointerUp={e=>sort(e,true)}
          onLostPointerCapture={()=>{sorting.current="";mark("");}}
          onKeyDown={e=>{if(["ArrowDown","ArrowUp"].includes(e.key)){
            e.preventDefault();e.stopPropagation();
            const to=i+(e.key==="ArrowDown"?1:-1);
            if(to>=0&&to<n){
              const button=e.currentTarget;
              act({kind:"move",id,to});
              requestAnimationFrame(()=>button.scrollIntoView?.({block:"nearest"}));
            }}}}>
            <Glyph name="sort"/><b>{i+1}</b>
          </button>
          <span className="queue-tab-text" title={text} onDoubleClick={()=>{if(!editing)act({kind:"edit",id});}}>{text}</span>
          {i>0&&<button title="移到下一条，不中断当前任务" onClick={()=>prioritize(id)}><Glyph name="first"/></button>}
          <button disabled={!!editing} title="编辑" onClick={()=>act({kind:"edit",id})}><Glyph name="edit"/><span className="q-sr">编辑</span></button>
          <button className="queue-remove" title="删除" onClick={()=>act({kind:"remove",id})}><Glyph name="remove"/><span className="q-sr">删除</span></button>
          <button className="queue-now" aria-label="立马发送，会中断当前任务" title="立马发送（会中断当前任务）" onClick={()=>act({kind:"now",id})}><Glyph name="now"/><span className="q-sr">立马发送</span></button>
        </>}
      </div>)}
    </div>
  </div>;
}

export function flyPaper(origin:DOMRect,target:HTMLElement,text:string) {
  if(!target.animate || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)return;
  const to=target.getBoundingClientRect();
  if(!origin.width || !to.width)return;
  const paper=document.createElement("div");
  paper.className="paper-flight";
  paper.setAttribute("aria-hidden","true");
  paper.textContent=text.split("\n")[0]!.slice(0,72);
  const width=Math.min(260,origin.width,to.width);
  Object.assign(paper.style,{width:width+"px",left:to.left+"px",top:to.top+"px"});
  document.body.append(paper);
  const dx=origin.left-to.left,dy=origin.top-to.top;
  const anim=paper.animate([
    {transform:`translate(${dx}px,${dy}px) scale(1.06)`,opacity:0},
    {transform:`translate(${dx*.62}px,${dy*.5-12}px) rotate(-2deg)`,opacity:.96,offset:.42},
    {transform:"translate(0,0) scale(.94)",opacity:0}
  ],{duration:380,easing:"cubic-bezier(.24,.68,.32,1)"});
  anim.oncancel=anim.onfinish=()=>paper.remove();
}
