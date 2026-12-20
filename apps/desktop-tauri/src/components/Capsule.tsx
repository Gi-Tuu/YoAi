import {useEffect,useRef,useState,type RefObject} from "react";
import {getCurrentWindow} from "@tauri-apps/api/window";
import {resizeCapsule,type Shape} from "../lib/capsuleWindow";
import {ipc} from "../lib/ipc";
import {ComposerEditor,type ComposerEditorHandle} from "./ComposerEditor";
import type {AttachmentInfo} from "../types/ipc";
import "./capsule.css";

type Props={
  approval?:boolean; searching:boolean;onSearch:()=>void;
  state:string;steps:number;ready:boolean;motion:boolean;error:string;queued:number;
  input:string;attachments:AttachmentInfo[];editor:RefObject<ComposerEditorHandle>;
  change:(text:string,ids:string[])=>void;send:()=>void;cancel:()=>void;restore:()=>void;attach:()=>Promise<void>;
};
const labels:Record<string,string>={idle:"待命",running:"执行中",done:"已完成",failed:"执行失败",cancelled:"已取消",queued:"排队中"};

export function Capsule(p:Props){
  const [shape,setShape]=useState<Shape>("ball");
  const [corner,align]=useState({right:false,bottom:false});
  const [over,highlight]=useState(false);
  const [loading,load]=useState(false);
  const [error,report]=useState("");
  const timer=useRef(0),shrink=useRef(0),dragEnd=useRef(0);
  const pressed=useRef<{x:number;y:number}|null>(null);
  const dragging=useRef(false);
  const mode=useRef<Shape>("ball");
  const active=p.state==="running";
  const message=error||p.error;
  const label=p.approval?"等待授权":loading?"正在添加附件":message?"需要查看":labels[p.state]??"待命";
  const task=p.attachments.reduce((text,file)=>text.replace("[附件："+file.name+"]",""),p.input).trim();
  const canSend=p.ready&&!loading&&!!task&&!(p.attachments.length&&p.input.trim().startsWith("/"));
  function change(next:Shape){
    clearTimeout(timer.current);
    if(mode.current===next)return;
    clearTimeout(shrink.current);
    const closing=next==="ball";
    mode.current=next;
    setShape(next);
    const resize=()=>void resizeCapsule(next,align).catch(err=>report(String(err)));
    if(closing&&p.motion&&!window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches)
      shrink.current=window.setTimeout(resize,215);
    else resize();
    if(next==="panel")requestAnimationFrame(()=>p.editor.current?.focus());
  }
  function settle(){
    clearTimeout(dragEnd.current);
    dragEnd.current=window.setTimeout(()=>{
      dragging.current=false;
      void resizeCapsule(mode.current,align,true).catch(err=>report(String(err)));
    },220);
  }
  useEffect(()=>{
    const off=getCurrentWindow().onMoved(()=>{if(dragging.current)settle()});
    return ()=>{
      clearTimeout(timer.current);clearTimeout(shrink.current);clearTimeout(dragEnd.current);
      void off.then(remove=>remove());
    };
  },[]);
  const prior=useRef<Shape>("ball");
  useEffect(()=>{
    if(p.searching){prior.current=mode.current;change("search")}
    else if(mode.current==="search")change(prior.current==="panel"?"panel":"ball");
  },[p.searching]);
  useEffect(()=>{
    if(!p.approval||p.searching||mode.current!=="ball"||dragging.current)return;
    clearTimeout(timer.current);
    change("pill");
    timer.current=window.setTimeout(()=>{if(mode.current==="pill")change("ball")},4600);
    return ()=>clearTimeout(timer.current);
  },[p.approval,p.searching]);
  const last=useRef(p.state);
  useEffect(()=>{
    if(last.current==="running"&&!active&&mode.current==="ball"&&!dragging.current){
      change("pill");
      timer.current=window.setTimeout(()=>change("ball"),2800);
    }
    last.current=p.state;
  },[p.state,active]);
  async function drop(files:File[]){
    if(loading||!files.length)return;
    change("panel");load(true);report("");
    const failures:string[]=[];
    for(const file of files){
      try{await ipc.dropAttachment(file)}catch(e){failures.push(String(e))}
    }
    load(false);report(failures.join(" · "));
    p.editor.current?.focus();
  }
  function submit(){
    if(!canSend)return;
    p.send();report("");change("ball");
  }
  return <main style={p.searching?{visibility:"hidden"}:undefined} className="satellite" data-approval={!!p.approval} data-mode={shape} data-right={corner.right} data-bottom={corner.bottom}
    data-state={p.state} data-over={over} data-motion={p.motion}
    onKeyDown={e=>{if(e.key==="Escape"&&!loading&&!e.nativeEvent.isComposing)change("ball")}}
    onPointerEnter={()=>{
      clearTimeout(timer.current);
      if(mode.current==="ball")timer.current=window.setTimeout(()=>{
        if(!dragging.current&&!pressed.current&&!over)change("pill");
      },310);
    }}
    onPointerLeave={()=>{
      clearTimeout(timer.current);
      if(mode.current==="pill")timer.current=window.setTimeout(()=>change("ball"),500);
    }}
    onDragOver={e=>{
      e.preventDefault();clearTimeout(timer.current);
      if(e.dataTransfer.types.includes("Files")){e.dataTransfer.dropEffect="copy";highlight(true)}
    }}
    onDragLeave={e=>{if(!e.currentTarget.contains(e.relatedTarget as Node|null))highlight(false)}}
    onDrop={e=>{e.preventDefault();highlight(false);void drop(Array.from(e.dataTransfer.files))}}>
    <section className="sat-shell">
      <header className="sat-head">
        <button className="sat-orb" aria-label={p.approval?"查看待审批操作":shape==="panel"?"收起任务面板":"快速发布任务"} title={p.approval?"等待授权 · 点击查看申请":"点击输入 · 拖动移动 · 拖入文件添加附件"}
          onPointerDown={e=>{
            if(e.button!==0)return;
            clearTimeout(timer.current);pressed.current={x:e.screenX,y:e.screenY};
            e.currentTarget.setPointerCapture(e.pointerId);
          }}
          onPointerMove={e=>{
            const b=e.currentTarget.getBoundingClientRect();
            e.currentTarget.style.setProperty("--pull",((e.clientX-b.left)/b.width-.5)*5+"px");
            const a=pressed.current;
            if(!a||Math.hypot(a.x-e.screenX,a.y-e.screenY)<5)return;
            pressed.current=null;dragging.current=true;
            e.currentTarget.releasePointerCapture(e.pointerId);
            void getCurrentWindow().startDragging().catch(err=>report(String(err))).finally(settle);
          }}
          onPointerCancel={()=>{pressed.current=null}}
          onPointerUp={()=>{pressed.current=null}}
          onClick={()=>{if(!dragging.current&&!loading)p.approval?p.restore():change(shape==="panel"?"ball":"panel")}}>
          {p.approval&&<span className="sat-alert" role="status">!</span>}
          <span className="sat-core"><i/><b/><em key={p.state}/></span>
        </button>
        <div className="sat-info" aria-hidden={shape==="ball"}>
          <button onClick={()=>p.approval?p.restore():change("panel")} tabIndex={shape==="ball"?-1:0}>
            <strong>{over?"松开添加附件":label}</strong>
            <small>{p.approval?"点击查看申请":p.queued?p.queued+" 条待发":active?p.steps+" 步":p.input?"继续草稿":"点击输入 · 拖入文件"}</small>
          </button>
          <button className="sat-search" title="全局搜索 · Ctrl + K" aria-label="全局搜索" disabled={loading} tabIndex={shape==="ball"?-1:0} onClick={p.onSearch}>
            <svg width="17" height="17" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.8" fill="none"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>
          </button>
          {active&&<button title="停止任务" onClick={p.cancel}>■</button>}
          <button aria-label="恢复主窗口" disabled={loading} tabIndex={shape==="ball"?-1:0} onClick={p.restore}>↗</button>
        </div>
      </header>
      <div className="sat-compose" hidden={shape!=="panel"}>
        <ComposerEditor onFiles={files=>void drop(files)} ref={p.editor} text={p.input} attachments={p.attachments} empty={!p.input}
          placeholder="想让我做什么？" onChange={p.change}
          onKeyDown={e=>{
            if(e.key==="Enter"&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();submit()}
          }}/>
        <div className="sat-actions">
          <button disabled={loading} title="添加附件" onClick={()=>{load(true);report("");void p.attach().finally(()=>load(false))}}>＋</button>
          <small title={message}>{message||(!task&&p.attachments.length?"写下要处理的任务":p.attachments.length&&p.input.trim().startsWith("/")?"附件请使用普通任务":p.attachments.some(a=>a.truncated)?"长文本已截取":p.attachments.some(a=>!a.content)?"部分附件仅登记，未提取文本":loading?"正在添加附件…":"Shift + Enter 换行")}</small>
          <button disabled={!canSend} onClick={submit}>{active||p.queued?"加入队列":"发送"}</button>
        </div>
      </div>
    </section>
  </main>;
}
