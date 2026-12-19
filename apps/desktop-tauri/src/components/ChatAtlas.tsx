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

function Vista({dark}:{dark:boolean}){
  return <svg className="chat-atlas-art" viewBox="0 0 290 70" preserveAspectRatio="none" aria-hidden="true">
    {dark?<g>
      <path d="M92 60Q160 50 207 21T294 29M132 66L186 39L224 48L261 14L284 30" fill="none" stroke="currentColor" opacity=".46"/>
      {[[125,43],[151,18],[186,39],[207,21],[224,48],[261,14],[284,30],[247,55],[113,9],[272,50]].map(([x,y],i)=>
        <circle key={i} cx={x} cy={y} r={i%3===0?1:2} style={{animationDelay:-i*.67+"s"}}/>)}
      <circle cx="251" cy="38" r="13" fill="var(--surface)" stroke="currentColor"/>
      <ellipse cx="251" cy="38" rx="22" ry="4" transform="rotate(-24 251 38)" fill="none" stroke="currentColor"/>
    </g>:<g>
      <circle cx="224" cy="23" r="12" fill="#b03923"/>
      <path opacity=".14" d="M0 64L81 51L126 32L153 43L184 16L196 29L205 24L246 49L290 20V70H0Z"/>
      <path opacity=".24" d="M36 70L106 50L130 54L172 34L190 45L203 40L226 53L269 26L290 40V70Z"/>
      <path opacity=".53" d="M84 70Q141 49 178 56L199 49L225 58L256 43L265 46L290 29V70Z"/>
      <path fill="none" stroke="currentColor" d="M138 19l6 2 5-4m7-5 5 2 4-3"/>
    </g>}
  </svg>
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
  const [preview,peek]=useState<{row:Stop;y:number}|null>(null);
  const drag=useRef<Stop[]|null>(null);
  const timer=useRef(0);
  const pinned=useRef(false);
  const drawer=useRef<HTMLElement>(null);
  const trigger=useRef<HTMLButtonElement>(null);
  function close(){
    clearTimeout(timer.current);pinned.current=false;show(false);
  }
  function reveal(pin:boolean){
    clearTimeout(timer.current);
    if(!enabled||drag.current||!viewport.current)return;
    pinned.current=pin;
    show(true);
  }
  function near(inside:boolean){
    clearTimeout(timer.current);
    if(pinned.current||drag.current)return;
    if(inside&&!open)timer.current=window.setTimeout(()=>reveal(false),350);
    if(!inside)timer.current=window.setTimeout(close,280);
  }
  useEffect(()=>{
    if(!enabled){close();drag.current=null;peek(null)}
    function keys(e:KeyboardEvent){
      if(!enabled||e.isComposing)return;
      if((e.ctrlKey||e.metaKey)&&e.shiftKey&&e.code==="KeyB"){
        e.preventDefault();
        if(open)close();else {
          reveal(true);
          requestAnimationFrame(()=>drawer.current?.querySelector<HTMLButtonElement>(".chat-atlas-tabs button")?.focus());
        }
      }
      if(e.key==="Escape"&&open){close();trigger.current?.focus({preventScroll:true})}
    }
    function outside(e:PointerEvent){
      if(!drawer.current?.contains(e.target as Node)&&!trigger.current?.contains(e.target as Node))close();
    }
    window.addEventListener("keydown",keys);
    window.addEventListener("pointerdown",outside,true);
    return ()=>{window.removeEventListener("keydown",keys);window.removeEventListener("pointerdown",outside,true)};
  },[open,enabled]);
  useEffect(()=>()=>clearTimeout(timer.current),[]);
  useEffect(()=>{
    const el=viewport.current;
    if(!open||!el)return;
    let frame=0;
    function refresh(){
      const list=measure(el!,book.rows);
      setStops(list);
      select(locate(list,el!)?.key??"");
    }
    refresh();
    const resizer=typeof ResizeObserver==="undefined"?null:new ResizeObserver(()=>{
      cancelAnimationFrame(frame);frame=requestAnimationFrame(refresh);
    });
    if(el.firstElementChild)resizer?.observe(el.firstElementChild);
    return ()=>{resizer?.disconnect();cancelAnimationFrame(frame)};
  },[open,book.rows,viewport]);
  useEffect(()=>{
    const el=viewport.current;
    if(!open||!el)return;
    const sync=()=>select(locate(stops,el)?.key??"");
    el.addEventListener("scroll",sync);
    return ()=>el.removeEventListener("scroll",sync);
  },[open,stops,viewport]);
  function onDrag(y:number|null){
    const el=viewport.current;
    if(y==null||!el){drag.current=null;peek(null);return}
    if(!drag.current){close();drag.current=measure(el,book.rows)}
    const row=locate(drag.current,el);
    if(row)peek({row,y:Math.max(0,Math.min(el.clientHeight-98,y-el.getBoundingClientRect().top-48))});
  }
  const marked=(r:Stop)=>book.saved.has(r.key);
  const list=stops.filter(r=>marked(r)||(!only&&r.user));
  const active=stops.slice(0,stops.findIndex(r=>r.key===current)+1).reverse().find(r=>marked(r)||(!only&&r.user));
  useEffect(()=>{
    if(!open)return;
    const el=drawer.current?.querySelector<HTMLElement>('[aria-current="true"]');
    if(el&&el.parentElement)el.parentElement.scrollTop=el.offsetTop-el.parentElement.clientHeight*.42;
  },[open,active?.key,only]);
  function jump(row:Stop){
    const el=viewport.current;
    if(!el||!el.contains(row.node))return;
    close();
    const animate=motion&&!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    el.scrollTo({top:row.top-14,behavior:animate?"smooth":"auto"});
    if(animate)row.node.animate?.([{backgroundColor:"transparent"},{backgroundColor:"color-mix(in srgb,var(--accent) 13%,transparent)",offset:.6},{backgroundColor:"transparent"}],{duration:1400});
  }
  return <>
    <OrbitScroll viewport={viewport} onNear={near} onDrag={onDrag}/>
    {enabled&&book.rows.size>0&&<button className="chat-atlas-trigger" ref={trigger} aria-label="对话导航" aria-expanded={open}
      title="对话导航 · Ctrl + Shift + B" onClick={()=>open?close():reveal(true)}>
      <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" aria-hidden="true">
        <path d="M3 3v10M6 3h7M6 8h5M6 13h7"/><circle cx="3" cy="3" r="1"/><circle cx="3" cy="8" r="1"/><circle cx="3" cy="13" r="1"/>
      </svg>
    </button>}
    {preview&&<aside className="chat-atlas-preview" style={{top:preview.y}}>
      <small>{marked(preview.row)?"◆ ":""}{preview.row.user?"提问":"回答"}　{preview.row.time}</small>
      <span>{preview.row.text}</span>
    </aside>}
    {open&&<aside className="chat-atlas" ref={drawer} aria-label="对话导航" data-motion={motion}
      onPointerEnter={()=>near(true)} onPointerLeave={()=>near(false)} onFocus={()=>{pinned.current=true}}>
      <header><Vista dark={dark}/><strong>{dark?"星际航线":"山水长卷"}</strong>
        <button aria-label="关闭导航" onClick={close}>×</button>
      </header>
      <div className="chat-atlas-tabs">
        <button aria-pressed={!only} onClick={()=>filter(false)}>全部提问</button>
        <button aria-pressed={only} onClick={()=>filter(true)}>书签 · {stops.filter(marked).length}</button>
      </div>
      <div className="chat-atlas-list">
        {list.map(row=><button key={row.key} aria-current={row===active} data-marked={marked(row)}
          onClick={()=>jump(row)} title={row.text}>
          <small>{row.user?"提问":"回答"}　{row.time}</small>
          <span>{row.text}</span>
        </button>)}
        {!list.length&&<p>{only?"点击消息旁的书签图标，把重要内容留在这里。":"还没有提问"}</p>}
      </div>
    </aside>}
  </>
}
