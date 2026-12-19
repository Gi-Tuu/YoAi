import {useCallback,useLayoutEffect,useRef,useState,type ReactNode} from "react";
import {createPortal} from "react-dom";

type Kind="info"|"ok"|"warn"|"error"|"pending";
const duration={info:3000,ok:2500,warn:6000,error:0,pending:0};
function stack(){
  const old=document.querySelector(".flight-stack");
  if(old)return old;
  const host=document.createElement("div");
  host.className="flight-stack";
  document.body.append(host);
  return host;
}

export function useToasts(){
  const [items,update]=useState<{text:string;count:number}[]>([]);
  const push=useCallback((text:string)=>update(list=>{
    const old=list.find(i=>i.text===text);
    return old?list.map(i=>i===old?{text,count:i.count+1}:i):[...list,{text,count:1}];
  }),[]);
  const view=items.map(({text,count})=><Notice key={text} count={count} kind="ok" label="操作提示"
    onClose={()=>update(list=>list.filter(item=>item.text!==text))}>{text}</Notice>);
  return [view,push] as const;
}

export function Notice({kind,children,onClose,role,label,count=1}:{
  kind?:Kind;children:ReactNode;onClose?:()=>void;role?:"status"|"alert";label?:string;count?:number;
}){
  const text=typeof children==="string"?children:"";
  const state=kind??(/失败|错误|拒绝|✗|Error|无效|不可用/.test(text)?"error":/^正在/.test(text)?"pending":/警告|提醒|未通过/.test(text)?"warn":/成功|已保存|完成|^✓/.test(text)?"ok":"info");
  const node=useRef<HTMLDivElement>(null);
  const drag=useRef<number|null>(null);
  const [closed,setClosed]=useState<string|null>(null);
  const identity=JSON.stringify([text,state,count]);
  const done=useRef(onClose);
  done.current=onClose;
  const dismiss=useCallback(()=>{
    if(done.current)done.current();
    else setClosed(identity);
  },[identity]);
  useLayoutEffect(()=>{
    const card=node.current;
    if(!card)return;
    const life=duration[state];
    const timer=card.querySelector<HTMLElement>(".flight-time");
    if(!life||!timer||!timer.animate||typeof ResizeObserver==="undefined")return;
    const clock=timer.animate([{left:"14px"},{left:"calc(100% - 14px)"}],{duration:life,fill:"forwards"});
    let leaving:Animation|undefined;
    clock.onfinish=()=>{
      if(matchMedia("(prefers-reduced-motion: reduce)").matches){dismiss();return}
      leaving=card.animate([{opacity:1},{opacity:0,transform:"translateX(18px)"}],{duration:180,fill:"forwards"});
      leaving.onfinish=dismiss;
    };
    function sync(){
      if(!card)return;
      if(document.hidden||card.matches(":hover,:focus-within")||card.offsetHeight===0||drag.current!==null)clock.pause();
      else if(clock.playState==="paused")clock.play();
    }
    const observer=new ResizeObserver(sync);
    observer.observe(card);
    const events=["pointerenter","pointerleave","focusin","focusout","lostpointercapture"];
    for(const e of events)card.addEventListener(e,sync);
    document.addEventListener("visibilitychange",sync);
    sync();
    return ()=>{
      observer.disconnect();clock.cancel();leaving?.cancel();
      for(const e of events)card.removeEventListener(e,sync);
      document.removeEventListener("visibilitychange",sync);
    };
  },[state,text,count,dismiss]);
  if(closed===identity)return null;
  return createPortal(<div ref={node} className={"flight "+state} role={role??(state==="error"?"alert":"status")} aria-label={label}
    onPointerDown={e=>{
      if(e.button!==0||(e.target as Element).closest("button"))return;
      drag.current=e.clientX;e.currentTarget.setPointerCapture(e.pointerId);
    }}
    onPointerMove={e=>{
      if(drag.current!==null)e.currentTarget.style.translate=(e.clientX-drag.current)+"px 0";
    }}
    onLostPointerCapture={e=>{drag.current=null;e.currentTarget.style.translate=""}}
    onPointerUp={e=>{if(drag.current!==null&&Math.abs(e.clientX-drag.current)>65)dismiss();drag.current=null;e.currentTarget.style.translate=""}}>
    <i key={state} aria-hidden="true">{({info:"i",ok:"✓",warn:"!",error:"!",pending:""})[state]}</i>
    <div key={"text-"+state} className="flight-text">{children}{count>1&&<small> × {count}</small>}</div>
    <button type="button" aria-label="关闭提示" onClick={dismiss}>×</button>
    {duration[state]>0&&<span className="flight-time"/>}
  </div>,stack());
}
