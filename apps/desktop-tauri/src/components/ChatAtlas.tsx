import {createContext,useContext,useEffect,useMemo,useRef,useState,type ReactNode,type RefObject} from "react";
import type {HistoryEntry} from "../types/ipc";
import {OrbitScroll} from "./OrbitScroll";
import "./atlas.css";

type Entry={key:string; text:string; user:boolean; time:string};
type Stop=Entry & {node:HTMLElement;top:number};
type Marks={rows:Map<number,Entry>; saved:Set<string>; toggle:(key:string)=>void};
const Book=createContext<Marks|null>(null);
const clock=new Intl.DateTimeFormat("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false});
function time(at?:string){
  const d=new Date(at??"");
  return Number.isFinite(+d)?clock.format(d):"";
}

// 历史序号可能在撤回后被复用。用正文指纹区分后来占据同一位置的消息。
export function markKey(h:HistoryEntry){
  let hash=2166136261;
  for(let i=0;i<h.text.length;i++)hash=Math.imul(hash^h.text.charCodeAt(i),16777619);
  return [h.idx,h.role,h.text.length,hash>>>0].join(".");
}
function read(key:string):Set<string>{
  try {
    const data:unknown=JSON.parse(localStorage.getItem(key)??"[]");
    if(Array.isArray(data))return new Set(data.filter(v=>typeof v==="string"));
  } catch { /* 存储不可用时仍可浏览目录 */ }
  return new Set();
}
export function Bookmark({idx}:{idx?:number}){
  const book=useContext(Book);
  const entry=idx==null?undefined:book?.rows.get(idx);
  if(!entry||!book)return null;
  const marked=book.saved.has(entry.key);
  return <button type="button" className="chat-atlas-mark" aria-pressed={marked}
    title={marked?"移除书签":"添加书签"} aria-label={marked?"移除书签":"添加书签"}
    onClick={()=>book.toggle(entry.key)}>
    <svg viewBox="0 0 16 18" width="13" height="15" aria-hidden="true">
      <path d="M3 2H13V16L8 12L3 16Z" stroke="currentColor" fill={marked?"currentColor":"none"} strokeLinejoin="round" strokeWidth="1.5"/>
    </svg>
  </button>
}

function locate(stops:Stop[],el:HTMLElement){
  if(el.scrollTop+el.clientHeight>=el.scrollHeight-2)return stops.at(-1);
  let lo=0,hi=stops.length;
  const y=el.scrollTop+el.clientHeight*.3;
  while(lo<hi){
    const mid=(lo+hi)>>>1;
    if(stops[mid]!.top<=y)lo=mid+1;else hi=mid;
  }
  return stops[Math.max(0,lo-1)];
}
function sameStops(a:Stop[],b:Stop[]){
  if(a.length!==b.length)return false;
  for(let i=0;i<a.length;i++){
    const x=a[i]!,y=b[i]!;
    if(x.key!==y.key||x.top!==y.top||x.text!==y.text||x.user!==y.user||x.time!==y.time||x.node!==y.node)return false;
  }
  return true;
}
function measure(el:HTMLElement,rows:Map<number,Entry>):Stop[]{
  const base=el.getBoundingClientRect().top-el.scrollTop;
  return Array.from(el.querySelectorAll<HTMLElement>(".user-turn,.chat-run"),(node,i)=>{
    const user=node.classList.contains("user-turn");
    const item=rows.get(Number(node.dataset.history))??{
      key:"temp-"+i,user,time:time(node.querySelector("time")?.dateTime),
      text:node.querySelector(user?".user-msg":".final-answer")?.textContent?.slice(0,180) || (user?"提问":"正在处理…")
    };
    return {...item,node,top:node.getBoundingClientRect().top-base};
  });
}

type Props={viewport:RefObject<HTMLDivElement>;session:string;history?:HistoryEntry[];dark:boolean;motion:boolean;
  enabled:boolean;children:ReactNode;onError:(error:string)=>void};
export function ChatAtlas({viewport,session,history,dark,motion,enabled,children,onError}:Props){
  const storage="yoai.bookmarks.v1."+session;
  const [version,update]=useState(0);
  const saved=useMemo(()=>read(storage),[storage,version]);
  const rows=useMemo(()=>{
    const map=new Map<number,Entry>();
    for(const h of history??[])if(h.idx!=null)map.set(h.idx,{key:markKey(h),user:h.role==="user",
      text:h.text.slice(0,180).replace(/\s+/g," ").trim(),time:time(h.at)});
    return map;
  },[history]);
  const book=useMemo(()=>({rows,saved,toggle:(key:string)=>{
    const next=read(storage);
    if(next.has(key))next.delete(key);else next.add(key);
    try {localStorage.setItem(storage,JSON.stringify([...next]));update(v=>v+1)}
    catch {onError("无法保存书签，请检查本机存储空间。")}
  }}),[rows,saved,storage,onError]);

  return <div className="chat-viewport">
    <Book.Provider value={book}>{children}</Book.Provider>
    <AtlasRail key={session} {...{viewport,book,dark,motion,enabled}}/>
  </div>
}

function AtlasRail({viewport,book,dark,motion,enabled}:Pick<Props,"viewport"|"dark"|"motion"|"enabled">&{book:Marks}){
  const [open,show]=useState(false);
  const [only,filter]=useState(false);
  const [stops,setStops]=useState<Stop[]>([]);
  const [current,select]=useState("");
  const [preview,peek]=useState<{row:Stop;y:number;headings?:HTMLElement[]}|null>(null);
  const card=useRef<HTMLElement>(null);
  const leave=useRef<number>();
  function keep(){window.clearTimeout(leave.current)}
  function hideSoon(){
    keep();
    leave.current=window.setTimeout(()=>peek(null),180);
  }
  useEffect(()=>()=>window.clearTimeout(leave.current),[]);
  const drag=useRef<Stop[]|null>(null);
  const rail=useRef<HTMLDivElement>(null);
  const drawer=useRef<HTMLElement>(null);
  const previousFocus=useRef<HTMLElement|null>(null);
  function dismiss(){
    close();
    if(previousFocus.current?.isConnected)previousFocus.current.focus({preventScroll:true});
    previousFocus.current=null;
  }
  function close(){
    keep();show(false);peek(null);
  }
  function reveal(){
    if(enabled&&!drag.current&&viewport.current)show(true);
  }
  useEffect(()=>{
    if(!enabled){close();drag.current=null;peek(null)}
    function keys(e:KeyboardEvent){
      if(!enabled||e.isComposing)return;
      if((e.ctrlKey||e.metaKey)&&e.shiftKey&&e.code==="KeyB"){
        e.preventDefault();
        if(open)dismiss();else {
          previousFocus.current=document.activeElement instanceof HTMLElement?document.activeElement:null;
          reveal();
          requestAnimationFrame(()=>drawer.current?.querySelector<HTMLButtonElement>("button")?.focus());
        }
      }
      if(e.key==="Escape"){
        if(open)dismiss();
        else if(card.current?.contains(document.activeElement)||rail.current?.contains(document.activeElement))close();
      }
    }
    function outside(e:PointerEvent){
      if(!drawer.current?.contains(e.target as Node)&&!card.current?.contains(e.target as Node))close();
    }
    window.addEventListener("keydown",keys);
    window.addEventListener("pointerdown",outside,true);
    return ()=>{window.removeEventListener("keydown",keys);window.removeEventListener("pointerdown",outside,true)};
  },[open,enabled]);

  useEffect(()=>{
    const el=viewport.current;
    if(!enabled||!el)return;
    let frame=0;
    function refresh(){
      const list=measure(el!,book.rows);
      // 位置与内容没变时复用旧数组引用，避免正文高度变化触发整条刻度栏重渲染
      setStops(prev=>sameStops(prev,list)?prev:list);
      select(locate(list,el!)?.key??"");
    }
    refresh();
    const resizer=typeof ResizeObserver==="undefined"?null:new ResizeObserver(()=>{
      cancelAnimationFrame(frame);frame=requestAnimationFrame(refresh);
    });
    resizer?.observe(el);
    if(el.firstElementChild)resizer?.observe(el.firstElementChild);
    return ()=>{resizer?.disconnect();cancelAnimationFrame(frame)};
  },[enabled,book.rows,viewport]);
  useEffect(()=>{
    const el=viewport.current;
    if(!enabled||!el)return;
    let raf=0;
    const sync=()=>{
      if(raf)return;
      raf=requestAnimationFrame(()=>{raf=0;select(locate(stops,el)?.key??"");});
    };
    el.addEventListener("scroll",sync,{passive:true});
    return ()=>{el.removeEventListener("scroll",sync);if(raf)cancelAnimationFrame(raf);};
  },[enabled,stops,viewport]);
  function onDrag(y:number|null){
    const el=viewport.current;
    if(y==null||!el){drag.current=null;peek(null);return}
    if(!drag.current){close();drag.current=measure(el,book.rows)}
    const row=locate(drag.current,el);
    if(row)peek({row,y:Math.max(0,Math.min(el.clientHeight-98,y-el.getBoundingClientRect().top-48))});
  }
  const marked=(r:Stop)=>book.saved.has(r.key);
  const list=useMemo(()=>stops.filter(r=>book.saved.has(r.key)||(!only&&r.user)),[stops,book.saved,only]);
  useEffect(()=>{if(only&&!open&&!list.length)filter(false)},[only,open,list.length]);
  const currentIndex=stops.findIndex(r=>r.key===current);
  let active:Stop|undefined;
  for(let i=currentIndex;i>=0;i--){
    const row=stops[i]!;
    if(marked(row)||(!only&&row.user)){active=row;break}
  }
  useEffect(()=>{
    const track=rail.current;
    const el=track?.querySelector<HTMLElement>('[aria-current="true"]');
    if(!track||!el)return;
    const top=el.offsetTop-track.scrollTop;
    if(top<26||top>track.clientHeight-40)track.scrollTop=el.offsetTop-track.clientHeight*.5;
  },[active?.key,only,list.length]);
  function hint(row:Stop,node:HTMLElement){
    const el=viewport.current;
    if(!el||drag.current)return;
    const top=node.getBoundingClientRect().top-el.getBoundingClientRect().top;
    keep();
    // Default ticks represent questions. Never borrow headings from the next turn.
    const answer=row.user?stops[stops.indexOf(row)+1]:row;
    const titles=answer&&!answer.user?Array.from(answer.node.querySelectorAll<HTMLElement>(
      ".final-answer .md-body :is(h1,h2,h3,h4)"
    )):[];
    const headings=titles.length>=3?titles:undefined;
    const height=headings?Math.min(el.clientHeight-8,100+Math.min(240,headings.length*34)):98;
    peek({row,headings,y:Math.max(0,Math.min(el.clientHeight-height,top-37))});
  }
  function choose(savedOnly:boolean){
    filter(savedOnly);
    const first=stops.find(r=>savedOnly?marked(r):r.user);
    peek(first?{row:first,y:38}:null);
  }
  function jump(row:Stop,heading?:HTMLElement){
    const el=viewport.current;
    const target=heading??row.node;
    if(!el||!el.contains(target))return;
    close();
    const animate=motion&&!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const top=heading?el.scrollTop+heading.getBoundingClientRect().top-el.getBoundingClientRect().top:row.top;
    el.scrollTo({top:top-14,behavior:animate?"smooth":"auto"});
    if(animate)target.animate?.([{backgroundColor:"transparent"},{backgroundColor:"color-mix(in srgb,var(--accent) 13%,transparent)",offset:.6},{backgroundColor:"transparent"}],{duration:1400});
  }
  return <>
    <OrbitScroll viewport={viewport} onDrag={onDrag}/>
    {/* Keep the ruler selector matched while settings cover the chat so lines never reflow. */}
    {list.length>0&&<div hidden={!enabled} className="atlas-ruler" ref={rail} role="navigation" aria-label="对话刻度"
      data-motion={motion} data-dark={dark} onPointerLeave={hideSoon}
      onScroll={e=>{
        const tick=e.currentTarget.querySelector<HTMLButtonElement>(".atlas-tick:hover")??
          e.currentTarget.querySelector<HTMLButtonElement>(".atlas-tick:focus-visible");
        const row=tick&&list[Number(tick.dataset.index)];
        if(tick&&row)hint(row,tick);else peek(null);
      }}
      onKeyDown={e=>{
        if(e.key==="ArrowLeft"&&preview?.headings){
          e.preventDefault();card.current?.querySelector("button")?.focus();return;
        }
        const keys=["ArrowUp","ArrowDown","Home","End"];
        if(!keys.includes(e.key))return;
        e.preventDefault();
        const nodes=rail.current!.querySelectorAll<HTMLButtonElement>("button");
        const i=Array.prototype.indexOf.call(nodes,e.target);
        const next=e.key==="Home"?0:e.key==="End"?nodes.length-1:i+(e.key==="ArrowUp"?-1:1);
        nodes[next]?.focus();
      }}>
      {list.map((r,i)=><button key={r.key} type="button" data-index={i} className="atlas-tick"
        aria-label={[(marked(r)?"书签":""),r.user?"提问":"回答",i+1,r.text].join(" ").trim()}
        tabIndex={r===(active??list[0])?0:-1} aria-current={r===active?"true":undefined} data-marked={marked(r)}
        onPointerEnter={e=>hint(r,e.currentTarget)} onFocus={e=>hint(r,e.currentTarget)}
        onBlur={e=>{if(!card.current?.contains(e.relatedTarget))hideSoon()}} onClick={()=>jump(r)}/>)}
    </div>}
    {preview&&<aside ref={card} key={preview.row.key} className="chat-atlas-preview" style={{top:preview.y}}
      data-outline={!!preview.headings} onPointerEnter={keep} onPointerLeave={hideSoon}
      onFocus={keep} onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))hideSoon()}}>
      <small>{marked(preview.row)?"◆ ":""}{preview.row.user?"提问":"回答"}　{preview.row.time}</small>
      <span>{preview.row.text}</span>
      {preview.headings&&<nav aria-label="回答目录">
        {preview.headings.map((heading,i)=><button key={i} type="button" data-level={heading.tagName}
          title={heading.textContent??""} onClick={()=>jump(preview.row,heading)}>{heading.textContent}</button>)}
      </nav>}
    </aside>}
    {open&&<aside className="chat-atlas-tabs" ref={drawer} aria-label="筛选对话刻度">
      <button aria-pressed={!only} onClick={()=>choose(false)}>全部提问</button>
      <button aria-pressed={only} onClick={()=>choose(true)}>书签 · {stops.filter(marked).length}</button>
      {only&&!list.length&&<small>暂无书签</small>}
    </aside>}
  </>
}
