import {todayCards,type TodayData,type TodayLaunch} from "../app/TodayWindows";
import {chooseSlot,readSubject} from "../lib/todaySlots";
import { mergePins } from "../lib/sidebar";
import { captureStack, landPanels, lift, type Transfer } from "./panelTransfer";
import { PanelDeck } from "./PanelDeck";
import { activeTools, DockActivity, EdgeTools } from "../app/DisplayMode";
import { DeskMark } from "./DeskMark";
import type { DeliveryCommand } from "./FileChanges";
import { createPortal } from "react-dom";
import { QueueContext, QueueList } from "./Queue";
import { useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { PointerEvent, ReactNode } from "react";
import { dockOrigins, nativePanels, popOut, useDetached } from "../lib/panels";
import "./Workspace.css";

type Box = { left: number; top: number; width: number; height: number };
type Panel = Box & { id: string; split?: number; slot?: number; weight?: number; max?: boolean };
type Target = "split" | "return" | "desktop" | null;
type Gesture = {
  pointer: number; x: number; y: number; edge: string; original: Panel;
  start: Box; next?: Panel; target?: Target; fromTile: boolean; today?:boolean;quickSplit?:boolean;
};
export interface Card {
  id: string; title: string; panelTitle?: string; count?: number;
  headerAction?: ReactNode;
  icon?: string; width?: number; height?: number; body: ReactNode;
  /** 不在右侧图版栏单独占格（由「工具」小窗里的入口打开）。 */
  toolHint?: string;
  tabs?: [Card,...Card[]];
  dockHidden?: boolean;
}

const key = "yoai.workspace.v1";
const clamp = (n: number, max: number, min = 0) => Math.min(max, Math.max(min, n));
const gap = 10;
const minHeight = 150;
const weight = (p: Panel) => p.weight ?? 1;

function stackBoxes(stack: Panel[], height: number) {
  const extra = height - minHeight * stack.length - gap * (stack.length - 1);
  const total = stack.reduce((sum,p)=>sum+weight(p),0);
  let top = 0;
  return stack.map(p => {
    const h = minHeight + extra * (total ? weight(p)/total : 1/stack.length);
    const box = {id:p.id,top,height:h};
    top += h + gap;
    return box;
  });
}
const directions = ["n","ne","e","se","s","sw","w","nw"];

function load(cards: Card[], storageKey:string): Panel[] {
  try {
    const list: Panel[] = JSON.parse(localStorage.getItem(storageKey) ?? "[]");
    return list.filter(p => !["reader","delivery"].includes(p.id) && cards.some(c => c.id === p.id) && (!p.id.startsWith("today-")||readSubject(p.id)) &&
      [p.left,p.top,p.width,p.height,p.split ?? 0,p.slot ?? 0,p.weight ?? 1].every(Number.isFinite));
  } catch { return []; }
}

function snap(n: number, stops: number[]) {
  return stops.reduce((best, v) => Math.abs(v-n) <= 9 &&
    (best === n || Math.abs(v-n) < Math.abs(best-n)) ? v : best, n);
}

export function Workspace({ cards:base,today, onFilesOpen, toolNotice }: {
  today?:TodayData;cards: Card[]; onFilesOpen?: (opened: boolean) => void; toolNotice?: string;
}) {
  const overview=!!today&&!base.length;
  const cards=today?[...base,...todayCards(today)]:base;
  const root = useRef<HTMLElement>(null);
  const seeds=useRef(new Map<string,HTMLElement>());
  const drag = useRef<Gesture | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>();
  const skipClick = useRef(false);
  const [size, setSize] = useState({ width: 1000, height: 640 });
  const comms=cards[0]?.id==="comm-rooms";
  const storageKey=comms?"yoai.workspace.comms.v1":key;
  const [panels, setPanels] = useState<Panel[]>(() => {
    if(comms){
      try{
        if(!localStorage.getItem(storageKey))
          return [{id:"comm-rooms",left:0,top:0,width:306,height:480,split:.3}];
      }catch{ return [] }
    }
    return load(cards,storageKey);
  });
  const [hint,setHint] = useState<{ title:string; y:number }>();
  const [preview, setPreview] = useState("");
  const [hidden, setHidden] = useState(false);
  const [moving, setMoving] = useState<Panel>();
  const [target, setTarget] = useState<Target>(null);
  const W = Math.max(1, size.width - 76), H = Math.max(1, size.height - 16);
  const canSplit = W >= 684;
  const detached = useDetached();
  const runs=useContext(DockActivity);
  const working=activeTools(runs);
  const signature=working.join(",");
  const [lingering,linger]=useState<string[]>([]);
  useEffect(()=>{
    if(!signature&&!lingering.length)return;
    const next=signature?signature.split(","):[];
    linger(old=>[...new Set([...old,...next])]);
    const timer=window.setTimeout(()=>linger(next),900);
    return ()=>window.clearTimeout(timer);
  },[signature]);
  const change=runs.at(-1)?.fileChanges.at(-1)?.id;
  const previousChange=useRef(change);
  const [arrival,arrive]=useState("");
  useEffect(()=>{
    if(previousChange.current===change)return;
    previousChange.current=change;
    arrive(change||"");
    const timer=window.setTimeout(()=>arrive(""),1200);
    return ()=>clearTimeout(timer);
  },[change]);
  const [shortcuts,setShortcuts]=useState<string[]>(()=>{
    try{
      const saved=JSON.parse(localStorage.getItem("yoai.toolbox.pins")??"{}");
      const valid=(items:unknown):string[]=>Array.isArray(items)?items.filter(id=>typeof id==="string"):[];
      if(Array.isArray(saved))return valid(saved);
      return mergePins(valid(saved?.calm),valid(saved?.pro));
    }catch{return []}
  });
  useEffect(()=>{
    if(!comms)try{localStorage.setItem("yoai.toolbox.pins",JSON.stringify(shortcuts))}catch{/* 本次有效 */}
  },[shortcuts,comms]);
  function toggleTool(id:string){
    setShortcuts(old=>old.includes(id)?old.filter(item=>item!==id):[...old,id]);
  }
  const [fixed,fix]=useState(()=>{
    try{return localStorage.getItem("yoai.dock.fixed")==="1"}catch{return false}
  });
  const pinLabel=fixed?"取消固定工具栏":"固定工具栏";
  const [locked,lock]=useState(false);
  const [near,approach]=useState(false);
  const leaveTimer=useRef<number>();
  useEffect(()=>{
    lock(false);approach(false);
    return ()=>window.clearTimeout(leaveTimer.current);
  },[]);
  useEffect(()=>{
    if(!locked)return;
    const outside=(e:Event)=>{
      if(e.target instanceof Element&&!e.target.closest(".ws-dock,.edge-grip,.layout-menu"))lock(false);
    };
    document.addEventListener("pointerdown",outside);
    return ()=>document.removeEventListener("pointerdown",outside);
  },[locked]);
  const [menu,showMenu]=useState(false);
  const menuBox=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    if(!menu)return;
    function outside(e:Event){
      if(!menuBox.current?.contains(e.target as Node)&&!(e.target as Element).closest?.(".layout-toggle"))showMenu(false);
    }
    window.addEventListener("pointerdown",outside,true);
    return ()=>window.removeEventListener("pointerdown",outside,true);
  },[menu]);
  const [failure,setFailure] = useState("");
  const queue=useContext(QueueContext);
  const count=queue?.items.length??0;
  const queueCard=cards.find(c=>c.id==="queue");
  const allowNotes=cards.some(c=>c.id==="wb-notes");
  useEffect(()=>{
    if(!allowNotes){
      setPanels(old=>old.some(p=>p.id==="wb-notes")?old.filter(p=>p.id!=="wb-notes"):old);
      setPreview(id=>id==="wb-notes"?"":id);
    }
  },[allowNotes]);
  const local = panels.filter(p=>(allowNotes||p.id!=="wb-notes")&&!detached.includes(p.id) && (p.id!=="queue" || count>0));
  const visible = hidden ? [] : local;
  const [tabIds,setTabs]=useState<Record<string,string>>({});
  const groupTab=(id:string)=>tabIds[id]??(id==="fileHub"?"files":"facts");
  const [transfer,setTransfer]=useState<Transfer>();
  function detach(p:Panel,grab?:number[]) {
    const source=p.id;
    const tabs=cards.find(c=>c.id===p.id)?.tabs;
    if(tabs)p=initial(tabs.find(t=>t.id===groupTab(p.id))??tabs[0]);
    clear(); setPreview(""); setHint(undefined); setFailure("");
    const tile=root.current?.querySelector<HTMLElement>('[data-window-id="'+source+'"]');
    const host=root.current?.getBoundingClientRect();
    const bounds=tile?.getBoundingClientRect();
    if(grab&&bounds?.width&&bounds.height&&host)p={...p,width:bounds.width,height:bounds.height,
      left:bounds.left-host.left-8,top:bounds.top-host.top-8};
    const flight=grab&&tile?lift(tile,grab[2]!-grab[0]!,grab[3]!-grab[1]!):undefined;
    if(!detached.includes(p.id)) pin(p);
    void popOut(p.id,{width:p.width,height:p.height,grab:grab?.slice(0,2)})
      .catch(e=>setFailure("无法打开独立窗口 · "+String(e)))
      .finally(()=>flight?.cancel());
  }
  function outside(e:Pick<PointerEvent,"clientX"|"clientY">) {
    return nativePanels && (e.clientX<0 || e.clientY<0 || e.clientX>=window.innerWidth || e.clientY>=window.innerHeight);
  }
  const capacity = canSplit ? Math.floor((H+gap)/(minHeight+gap)) : 0;
  const stack = visible.filter(p=>p.split && !p.max)
    .sort((a,b)=>(a.slot??0)-(b.slot??0)).slice(0,capacity);
  const [split] = stack;
  const rows = stackBoxes(stack,H);
  const [insert,setInsert] = useState(0);
  const divider = useRef<{pointer:number; y:number; index:number; before:Panel[]} | null>(null);
  const [adjusting,setAdjusting] = useState(false);
  const share = (fraction: number) => clamp(Math.round(W * fraction), W - 380, 284);
  const reserved = split ? share(moving?.split || split.split!) : 0;
  const filesOpen = [preview,moving?.id,...visible.map(p=>p.id)].some(id=>id==="files"||
    (id==="fileHub"&&groupTab(id)==="files"&&!detached.includes("files")));
  useEffect(() => onFilesOpen?.(filesOpen), [filesOpen, onFilesOpen]);
  useEffect(() => {
    if (adjusting) return;
    try {
      // The overview edits only its own entries in the shared chat layout.
      const rest:Panel[]=overview?JSON.parse(localStorage.getItem(storageKey)??"[]").filter((p:Panel)=>!p.id.startsWith("today-")):[];
      localStorage.setItem(storageKey, JSON.stringify([...rest,...panels]));
    } catch { /* 临时布局 */ }
  }, [panels,adjusting]);
  useLayoutEffect(() => {
    const el = root.current!;
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry?.contentRect.width) setSize(entry.contentRect);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => {
    const layout = root.current?.closest<HTMLElement>(".chat-layout,.comm-stage,.today-stage");
    if (!layout) return;
    if (reserved) layout.style.setProperty("--split-space", reserved + 76 + "px");
    return () => { layout.style.removeProperty("--split-space"); };
  }, [reserved]);

  function clear() { clearTimeout(timer.current); }
  function toggle() { clear(); setPreview(""); setHidden(v => !v); }
  useEffect(() => {
    const keydown = (e: KeyboardEvent) => {
      if (e.key === "Escape") { showMenu(false);clear(); setPreview(""); }
      if (e.ctrlKey && e.shiftKey && e.code === "Space" && !e.repeat && !drag.current) {
        e.preventDefault(); toggle();
      }
    };
    window.addEventListener("keydown", keydown);
    return () => { clear(); window.removeEventListener("keydown", keydown); };
  }, []);

  function fit(p: Panel): Box {
    if (p.max) return { left: 0, top: 0, width: W, height: H };
    const row = p.split && rows.find(r=>r.id===p.id);
    if (row) {
      return { left: W-reserved, top: row.top, width: reserved, height: row.height };
    }
    const tool = p.id.startsWith("today-")||cards.find(c => c.id === p.id)?.icon;
    const width = clamp(p.width,W,tool ? 272 : 216);
    const height = clamp(p.height,H,tool ? 174 : 96);
    return { width, height, left: clamp(p.left,W-width), top: clamp(p.top,H-height) };
  }
  function initial(c: Card): Panel {
    const width = c.width ?? 318, height = c.height ?? 192;
    const tile = root.current?.querySelector<HTMLElement>('[data-tile="'+c.id+'"]');
    const y = tile ? tile.getBoundingClientRect().top - root.current!.getBoundingClientRect().top : 80;
    return { id:c.id, width, height, left:W-width, top:clamp(y-height/2+20,H-height) };
  }
  function pin(p: Panel, index?:number) {
    clear(); setHint(undefined); setPreview(""); setHidden(false);
    setPanels(old => {
      const rest = old.filter(q=>q.id!==p.id);
      if (!p.split) return [...rest,p];
      const ordered = rest.filter(q=>q.split).sort((a,b)=>(a.slot??0)-(b.slot??0));
      const prior = old.filter(q=>q.split).sort((a,b)=>(a.slot??0)-(b.slot??0)).findIndex(q=>q.id===p.id);
      const slot = index ?? (prior<0 ? ordered.length : prior);
      ordered.splice(slot,0,p);
      return [...rest,p].map(q=>q.split ? {...q,slot:ordered.indexOf(q),split:p.split} : q);
    });
  }
  // Commit the slot before measuring the destination; neither step paints an intermediate layout.
  useLayoutEffect(()=>{
    const host=root.current;
    if(!host)return;
    if(transfer){
      landPanels(host,transfer);
      setTransfer(undefined);
      return;
    }
    for(const [id,rect] of dockOrigins){
      if(detached.includes(id))continue;
      if(!cards.some(c=>c.id===id))continue;
      dockOrigins.delete(id);
      const card=cards.find(c=>c.id===id);
      if(!card||(id==="queue"&&!count))continue;
      const prior=local.find(item=>item.id===id)??initial(card);
      const others=rows.filter(row=>row.id!==id);
      const y=rect[4]-host.getBoundingClientRect().top-8;
      const slot=others.filter(row=>y>row.top+row.height/2).length;
      setTransfer({id,rect,before:captureStack(host)});
      pin({...prior,max:false,split:others.length<capacity?(split?.split??.46):undefined},slot);
      break;
    }
  });
  function resizePair(index:number,dy:number,base:Panel[]) {
    const a=stack[index], b=stack[index+1];
    if (!a || !b) return;
    const first=base.find(p=>p.id===a.id)!, second=base.find(p=>p.id===b.id)!;
    const extra=H+gap-stack.length*(minHeight+gap);
    if (extra<=0) return;
    const total=base.reduce((n,p)=>n+(stack.some(q=>q.id===p.id)?weight(p):0),0);
    const combined=weight(first)+weight(second);
    const next=clamp(weight(first)+dy*total/extra,combined);
    setPanels(base.map(p=>p===first ? {...p,weight:next} : p===second ? {...p,weight:combined-next} : p));
  }
  function finishDivider(e:PointerEvent,cancel=false) {
    const d=divider.current;
    if (!d || e.pointerId!==d.pointer) return;
    if (cancel) setPanels(d.before);
    divider.current=null;
    setAdjusting(false);
  }
  function close(id: string) {
    clear(); setPreview(""); setPanels(old => old.filter(q => q.id !== id));
  }
  function hover(id: string) {
    clear();
    if (drag.current || divider.current || hidden) return;
    timer.current = setTimeout(() => { setHint(undefined); setPreview(id); }, id ? 340 : 230);
  }
  function start(e: PointerEvent, p: Panel, edge = "", fromTile = false) {
    if (drag.current || divider.current || e.button !== 0 || (!fromTile && (e.target as Element).closest("button"))) return;
    clear(); skipClick.current = false;
    drag.current = { pointer:e.pointerId, x:e.clientX, y:e.clientY, original:p,
      start:fit(p), edge, fromTile };
    const handle=p.id.startsWith("today-")&&fromTile?root.current:p.id==="delivery"&&fromTile&&!(e.currentTarget as Element)?.closest?.(".memory-tabs")?root.current:e.currentTarget;
    handle?.setPointerCapture?.(e.pointerId);
  }
  useLayoutEffect(()=>{
    function fromOverview(event:Event){
      if(!overview||drag.current||divider.current)return;
      const detail=(event as CustomEvent<TodayLaunch>).detail;
      const id=chooseSlot(detail,[...panels.map(p=>p.id),...detached]);
      if(!id){setFailure("已打开 8 个概览小窗，先收起一个再拖出");return}
      const card=cards.find(c=>c.id===id)!;
      const p=panels.find(c=>c.id===id)??initial(card);
      if(detached.includes(id)){detach(p);return}
      if(!panels.some(panel=>panel.id===id))seeds.current.set(id,detail.source);
      if(detail.pointer){
        start(detail.pointer,p,"",true);
        const gesture=drag.current as Gesture|null;
        if(gesture){
          gesture.today=true;gesture.quickSplit=detail.split;
          if(detail.firstMove)move(detail.firstMove);
        }
      }else pin(detail.split&&stack.length<capacity?{...p,max:false,split:split?.split??.46}:p);
    }
    window.addEventListener("yoai:today-window",fromOverview);
    function launch(event:Event){
      const {mode,pointer}=(event as CustomEvent<DeliveryCommand>).detail;
      const card=cards.find(c=>c.id==="delivery");
      if(!card)return;
      const p=panels.find(item=>item.id===card.id)??initial(card);
      if(detached.includes(card.id)||mode==="desktop"){detach(p);return}
      if(mode==="grab"&&pointer){start(pointer,p,"",true);return}
      if(mode==="split"&&(p.split||stack.length<capacity))pin({...p,max:false,split:split?.split??.46});
      else pin(p);
    }
    function read(){
      const c=cards.find(c=>c.id==="reader");
      if(!c)return;
      const file=visible.find(p=>p.id==="files")??visible.find(p=>p.id==="fileHub");

      const p=initial(c);
      if(file)p.left=Math.max(0,fit(file).left-p.width-10);
      if(detached.includes("reader"))detach(p);
      else pin(p);
    }
    window.addEventListener("yoai:read",read);
    window.addEventListener("yoai:delivery",launch);
    return ()=>{window.removeEventListener("yoai:today-window",fromOverview);window.removeEventListener("yoai:delivery",launch);window.removeEventListener("yoai:read",read)};
  });
  function move(e: PointerEvent|globalThis.PointerEvent) {
    const d=divider.current;
    if (d && d.pointer===e.pointerId) { resizePair(d.index,e.clientY-d.y,d.before); return; }
    const g = drag.current;
    if (!g || g.pointer !== e.pointerId) return;
    const dx=e.clientX-g.x, dy=e.clientY-g.y;
    if (!g.next && Math.hypot(dx,dy)<5) return;
    const r=root.current!.getBoundingClientRect();
    const x=e.clientX-r.left-8, y=e.clientY-r.top-8;
    const p=g.original, b=g.start, edge=g.edge;
    let next: Panel = {id:p.id,...b};
    let hit: Target = null;
    if (!edge) {
      const free = fit({...p,split:undefined,max:false});
      const others = visible.filter(q=>q.id!==p.id).map(fit);
      const left = g.fromTile || p.max || p.split ? x-free.width/2 : b.left+dx;
      const top = g.fromTile || p.max || p.split ? y-18 : b.top+dy;
      next = { id:p.id, ...free,
        left:snap(left,[0,W-free.width,...others.flatMap(o=>[o.left,o.left+o.width+8,o.left-free.width-8])]),
        top:snap(top,[0,H-free.height,...others.flatMap(o=>[o.top,o.top+o.height+8,o.top-free.height-8])]) };
      if (outside(e)) hit="desktop";
      else if (x>W+8 && !g.fromTile) hit="return";
      else if (x>=W-44 && (x<=W+8||g.today) && rows.filter(row=>row.id!==p.id).length<capacity) {
        hit="split";
        setInsert(rows.filter(row=>row.id!==p.id && y>row.top+row.height/2).length);
      }
    } else if (p.split && rows.some(row=>row.id===p.id)) {
      next={...p,split:share((b.width-dx)/W)/W};
    } else {
      const min = fit({...next,width:0,height:0});
      if (edge.includes("e")) next.width=clamp(b.width+dx,W-b.left,min.width);
      if (edge.includes("s")) next.height=clamp(b.height+dy,H-b.top,min.height);
      if (edge.includes("w")) {
        next.left=clamp(b.left+dx,b.left+b.width-min.width);
        next.width=b.left+b.width-next.left;
      }
      if (edge.includes("n")) {
        next.top=clamp(b.top+dy,b.top+b.height-min.height);
        next.height=b.top+b.height-next.top;
      }
    }
    if (!next.split) Object.assign(next,fit(next));
    g.next=next; g.target=hit;
    setMoving(next); setTarget(hit); setPreview("");
  }
  function end(e: PointerEvent, cancel=false) {
    finishDivider(e,cancel);
    const g=drag.current;
    if (!g || g.pointer!==e.pointerId) return;
    drag.current=null;
    if(cancel)seeds.current.delete(g.original.id);
    if (!g.next) {
      if(g.today&&!cancel)pin(g.quickSplit&&stack.length<capacity?{...g.original,max:false,split:split?.split??.46}:g.original);
      if(!cancel&&g.fromTile&&g.original.id==="delivery"&&!(e.target as Element).closest?.(".memory-tabs"))pin(g.original);
      return;
    }
    skipClick.current=true;
    if (!cancel) {
      if (!g.edge && outside(e)) {
        const r=root.current!.getBoundingClientRect();
        const centered=g.fromTile||g.original.max||g.original.split;
        const gripX=centered?g.next.width/2:g.x-r.left-8-g.start.left;
        const gripY=centered?18:g.y-r.top-8-g.start.top;
        detach(g.next,[gripX,gripY,e.clientX,e.clientY]);
      }
      else if (g.target==="return") close(g.original.id);
      else if (g.target==="split") {
        const host=root.current;
        const panel=host?.querySelector<HTMLElement>('[data-window-id="'+g.original.id+'"]');
        if(host&&panel&&!panel.dataset.flying){
          const b=panel.getBoundingClientRect();
          setTransfer({id:g.original.id,rect:[b.left,b.top,b.width,b.height,e.clientY],before:captureStack(host)});
        }
        pin({...g.next,split:split?.split??.46,weight:g.original.weight},insert);
      }
      else pin(g.next);
    }
    setMoving(undefined); setTarget(null);
  }
  // 指针捕获期间不重排节点，否则 WebView 会中断拖动并重新加载 iframe。
  const shown = local.map(p=>moving && p.id===moving.id ? moving : p);
  if (moving && (allowNotes||moving.id!=="wb-notes") && !shown.includes(moving)) shown.push(moving);
  if (!moving && preview && !shown.some(p=>p.id===preview)) {
    const c=cards.find(c=>c.id===preview);
    if (c) shown.push(initial(c));
  }
  // 层次与 DOM 顺序分离，切换前台窗口时保留浏览器的页面状态。
  const layers = new Map(shown.map((p,i)=>[p.id,i+1]));
  shown.sort((a,b)=>a.id.localeCompare(b.id));
  const proposed = stack.filter(p=>p.id!==moving?.id);
  if (moving) proposed.splice(insert,0,{...moving,weight:drag.current?.original.weight});
  const ghost = target==="split" && stackBoxes(proposed,H)[insert];
  const openCard = (id: string) => {
    const c = cards.find(item => item.id === id);
    if (!c) return;
    setHidden(false);
    pin(panels.find(item => item.id === id) ?? initial(c));
  };
  useLayoutEffect(()=>{
    function open(event:Event){
      const id=(event as CustomEvent<string>).detail;
      const card=cards.find(c=>c.id===id);
      if(!card)return;
      if(detached.includes(id))detach(initial(card));
      else openCard(id);
    }
    window.addEventListener("yoai:open-tool",open);
    return ()=>window.removeEventListener("yoai:open-tool",open);
  });
  const opened=cards.filter(c=>detached.includes(c.id)||local.some(p=>p.id===c.id));
  function placement(id:string){
    if(detached.includes(id))return "独立窗口";
    if(hidden)return "已隐藏";
    if(rows.some(row=>row.id===id))return "右侧分屏";
    return local.find(p=>p.id===id)?.max?"已放大":"浮窗";
  }
  function selectTool(c:Card,quickSplit=false){
    showMenu(false);
    if(detached.includes(c.id)){detach(initial(c));return;}
    const p=local.find(item=>item.id===c.id)??initial(c);
    if(!quickSplit){pin(p);return;}
    const others=local.filter(item=>item.id!==c.id&&item.split&&!item.max);
    const exit=!!p.split&&!p.max&&(hidden||rows.some(row=>row.id===c.id));
    if(!exit&&others.length>=capacity){
      clear();setPreview("");
      setHint({title:capacity?"分屏已满":"窗口太窄，暂不可分屏",y:H/2});
      timer.current=setTimeout(()=>setHint(undefined),1800);
      return;
    }
    pin({...p,max:false,split:exit?undefined:others[0]?.split??.46,slot:exit?undefined:p.slot});
  }
  function toolbox(parent:Panel){
    return <div className="desk-tools" onClick={e=>e.stopPropagation()}>
      {cards.filter(c=>c.toolHint).map(c=>{
        const pinned=shortcuts.includes(c.id);
        const toggle=()=>toggleTool(c.id);
        return <div key={c.id} data-pinned={pinned}>
          <button title={c.toolHint+" · 拖动分屏或独立使用 · 右键固定或取消"}
            onContextMenu={e=>{e.preventDefault();toggle()}}
            onPointerDown={e=>{
              if(e.button!==0)return;
              pin(parent);
              if(!detached.includes(c.id))start(e,local.find(p=>p.id===c.id)??initial(c),"",true);
            }}
            onClick={e=>{selectTool(c,e.shiftKey);if(!e.shiftKey&&!detached.includes(c.id)&&!parent.split)close(parent.id)}}>
            <DeskMark id={c.id}/>{c.title}
          </button>
          <button aria-label={"固定"+c.title} aria-pressed={pinned} title={pinned?"取消固定":"固定到右侧"} onClick={toggle}><DeskMark compact id="pin"/></button>
        </div>
      })}
    </div>;
  }
  function tabBody(tabs:[Card,...Card[]],parent:Panel){
    const current=tabs.find(t=>t.id===groupTab(parent.id))??tabs[0];
    const separate=(id:string)=>detached.includes(id)||local.some(p=>p.id===id);
    const opened=separate(current.id);
    return <>
      <div className="memory-tabs" onClick={e=>e.stopPropagation()}>
        {tabs.map(t=><button key={t.id} aria-pressed={current===t} data-open={separate(t.id)}
          title={t.title+" · "+(separate(t.id)?placement(t.id):"双击或拖出为浮窗，Shift + 单击分屏，拖出应用独立显示")}
          onPointerDown={e=>{
            if(e.button!==0)return;
            pin(parent);
            if(!detached.includes(t.id))start(e,local.find(p=>p.id===t.id)??initial(t),"",true);
          }}
          onClick={e=>{
            setTabs(old=>({...old,[parent.id]:t.id}));
            if(e.shiftKey)selectTool(t,true);
          }}
          onDoubleClick={e=>{
            if(e.shiftKey)return;
            if(separate(t.id)){selectTool(t);return}
            const p=initial(t),box=fit(parent);
            pin({...p,left:Math.max(0,box.left-p.width-10),top:box.top});
          }}>{t.title}</button>)}
      </div>
      <div className={current.icon&&!opened?"file-tab-content":"side-card-body"} key={current.id} tabIndex={0}>
        {opened?<div className="memory-location" onClick={e=>e.stopPropagation()}>
          <span>{current.title} · {placement(current.id)}</span>
          <button onClick={()=>selectTool(current)}>定位窗口</button>
          {!detached.includes(current.id)&&<button onClick={()=>close(current.id)}>收回页签</button>}
        </div>:<>{current.icon&&toolNotice&&<div className="tool-notice">{toolNotice}</div>}{current.body}</>}
      </div>
    </>;
  }
  useEffect(()=>{if(!opened.length)showMenu(false)},[opened.length]);
  const dockVisible=!!working.length||!!lingering.length||fixed||!!arrival||locked||near||!!moving||!!preview||menu||adjusting;
  return <>
  <aside ref={root} className="workspace" aria-label={overview?"今日概览小窗":comms?"通讯工具":"会话资料与工具"}
    onPointerOver={e=>{
      if(!(e.target instanceof Element)||!e.target.closest(".edge-grip,.ws-dock"))return;
      window.clearTimeout(leaveTimer.current);approach(true);
    }}
    onPointerOut={e=>{
      if(!(e.target instanceof Element)||!e.target.closest(".edge-grip,.ws-dock"))return;
      window.clearTimeout(leaveTimer.current);
      leaveTimer.current=window.setTimeout(()=>approach(false),420);
    }}
    onKeyDown={e=>{if(e.key==="Escape"){lock(false);approach(false);if((e.target as Element).closest(".ws-dock"))root.current?.querySelector<HTMLButtonElement>(".edge-grip")?.focus()}}}
    data-drag={!!moving || adjusting} onPointerMove={move} onPointerUp={e=>end(e)}
    onPointerCancel={e=>end(e,true)} onLostPointerCapture={e=>end(e,true)}
    onPointerDownCapture={()=>{skipClick.current=false;}}
    onClickCapture={e=>{if(skipClick.current && e.detail){e.stopPropagation();skipClick.current=false;}}}>
    {!!count && queue?.slot && queueCard && !detached.includes("queue") &&
      !visible.some(p=>p.id==="queue") && createPortal(
        <QueueList grab={e=>start(e,initial(queueCard),"",true)}
          open={()=>openCard("queue")} pop={()=>detach(initial(queueCard))}/>,queue.slot)}
    <EdgeTools show={dockVisible} toggle={()=>{lock(!locked);approach(false)}} open={id=>{
      const c=cards.find(c=>c.id===id);
      if(c&&detached.includes(id))detach(initial(c));else openCard(id);
    }}/>
    <div className="ws-dock" role="group" aria-label="窗口工具"
      onKeyDown={e=>{
        if(!["ArrowUp","ArrowDown","Home","End"].includes(e.key))return;
        const buttons=Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>("button:enabled"));
        const i=buttons.indexOf(e.target as HTMLButtonElement);
        if(i<0)return;
        e.preventDefault();e.stopPropagation();
        const index=e.key==="Home"?0:e.key==="End"?buttons.length-1:(i+(e.key==="ArrowUp"?-1:1)+buttons.length)%buttons.length;
        buttons[index]?.focus();
      }} data-visible={dockVisible} data-drop={target==="return"}>
      <button className="dock-pin" title={pinLabel} aria-label={pinLabel} aria-pressed={fixed} onClick={()=>{
        fix(!fixed);lock(false);setHint(undefined);
        try{localStorage.setItem("yoai.dock.fixed",fixed?"0":"1")}catch{/* 本次有效 */}
      }}><DeskMark compact id="pin"/></button>
      {cards.filter(c => c.toolHint?(shortcuts.includes(c.id)||working.includes(c.id)||lingering.includes(c.id)||preview===c.id||moving?.id===c.id||opened.includes(c)):!c.dockHidden).map(c => {
        const external = detached.includes(c.id);
        const active = visible.find(p=>p.id===c.id);
        const present=external||local.some(p=>p.id===c.id);
        const busy=working.includes(c.id);
        const temporary=c.toolHint&&!shortcuts.includes(c.id)&&!present&&preview!==c.id&&moving?.id!==c.id;
        const caption=c.title+(busy?" · 使用中":"")+(present?" · "+placement(c.id):"");
        const describe=(button:HTMLElement)=>{
          const rect=button.getBoundingClientRect();
          setHint({title:caption,y:rect.top-root.current!.getBoundingClientRect().top+rect.height/2});
        };
        return <button key={c.id} data-working={busy} data-temporary={!!temporary} data-retiring={!!temporary&&!busy} data-docked={rows.some(row=>row.id===c.id)} data-tile={c.id} data-external={external} aria-expanded={external || !!active || preview===c.id}
          onContextMenu={e=>{if(c.toolHint){e.preventDefault();toggleTool(c.id)}}}
          title={external?c.title+" · 显示独立窗口":c.title+" · Shift + 单击切换分屏 · 拖出应用可独立使用"} aria-label={c.title}
          onFocus={e=>{if(e.currentTarget.matches(":focus-visible"))describe(e.currentTarget)}}
          onBlur={()=>setHint(undefined)}
          onPointerEnter={e=>{
            if(e.pointerType==="touch" || drag.current) return;
            if(menu)return;
            describe(e.currentTarget);
            if(!active && !external) hover(c.id);
            else {clear();setPreview("");}
          }}
          onPointerLeave={()=>{setHint(undefined);hover("");}}
          onPointerDown={e=>{if(!external)start(e,active??initial(c),"",true);}}
          onClick={e=>selectTool(c,e.shiftKey)}>
          <span aria-hidden="true"><DeskMark compact id={c.id}/></span><span>{c.title}</span>
          {arrival&&c.id==="fileHub"&&<i className="file-arrival" key={arrival} aria-hidden="true"/>}
          {!!c.count && <small>{c.count}</small>}
        </button>;
      })}
      {!!opened.length&&<button className="layout-toggle" aria-label="管理已打开的窗口" aria-expanded={menu} title="已打开的窗口" onClick={()=>{clear();setPreview("");setHint(undefined);showMenu(!menu)}}><DeskMark compact id="layout"/></button>}
      {(local.length>0||hidden)&&<button title="隐藏或恢复全部 · Ctrl+Shift+空格" aria-label={hidden?"恢复窗口":"隐藏窗口"} onClick={toggle} disabled={!local.length&&!hidden}><DeskMark compact id={hidden?"show":"hide"}/></button>}

    </div>
    {menu&&!!opened.length&&<div ref={menuBox} className="layout-menu" role="group" aria-label="管理窗口">
      {opened.length>0&&<section className="ws-switcher" aria-label="已打开的窗口">
        <strong>已打开 · {opened.length}</strong>
        {opened.map(c=><button key={c.id} onClick={()=>selectTool(c)}>
          <span>{c.title}</span><small>{placement(c.id)}</small>
        </button>)}
      </section>}
      <small className="ws-shortcut">Shift + 单击工具可切换分屏</small>
      <button title="重置布局，收起工作区内的窗口" disabled={!local.length} aria-label="重置布局" onClick={()=>{showMenu(false);clear();setPanels(panels.filter(p=>detached.includes(p.id)));setPreview("");setHidden(false);}}><DeskMark compact id="reset"/> 重置布局</button>
    </div>}
    {hint && !preview && !moving && <span className="ws-hint" style={{top:hint.y}}>{hint.title}</span>}
    {failure && <button className="ws-failure" onClick={()=>setFailure("")}><span role="alert">{failure}</span> ×</button>}
    {target && <div className="ws-target" style={ghost ? {width:reserved||share(.46),top:ghost.top+8,height:ghost.height,bottom:"auto"} : {width:144}}>
      {target==="desktop"?"松开独立到桌面":target==="split"?"松开右侧分屏":"松开收纳"}</div>}
    {rows.slice(0,-1).map((row,index)=>
      <div key={"divider-"+row.id} className="ws-divider" role="separator" tabIndex={0}
        aria-orientation="horizontal" aria-label="调整上下窗口高度" aria-valuenow={Math.round((row.top+row.height)/H*100)}
        style={{top:row.top+row.height+8,width:reserved,height:gap}}
        onPointerDown={e=>{
          if(e.button!==0 || drag.current || divider.current) return;
          clear(); setPreview("");
          divider.current={pointer:e.pointerId,y:e.clientY,index,before:panels};
          setAdjusting(true);
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onKeyDown={e=>{
          if(e.key==="ArrowUp" || e.key==="ArrowDown"){
            e.preventDefault();resizePair(index,e.key==="ArrowUp"?-12:12,panels);
          }
        }}/>
    )}
    <PanelDeck seeds={seeds.current} root={root} skip={[...detached,...dockOrigins.keys(),transfer?.id??"",allowNotes?"":"wb-notes"]}>
    {shown.map(p=>{
      const c=cards.find(item=>item.id===p.id)!;
      const pinned=visible.some(q=>q.id===p.id);
      const box=fit(p);
      if(reserved&&p.id.startsWith("today-")&&!p.split&&!p.max&&!moving){
        box.width=Math.min(box.width,W-reserved-12);
        box.left=Math.min(box.left,W-reserved-box.width-12);
      }
      const concealed=hidden && p.id!==preview && p.id!==moving?.id;
      const docked=!!p.split && rows.some(r=>r.id===p.id);
      const maximize=()=>pin({...p,max:!p.max});
      // 前台分屏也能盖住浮窗，保留 DOM 顺序避免重载浏览器。
      const layer=layers.get(p.id)!;
      const zIndex=moving?.id===p.id?18:layer===layers.size?17:docked?Math.min(layer,7):Math.min(layer+8,16);
      return <section key={p.id} data-window-id={p.id} hidden={concealed} aria-label={c.panelTitle??c.title} className="ws-panel"
        data-split={docked} data-pinned={pinned} data-max={p.max ? "true" : undefined} style={{...box,zIndex}}
        onPointerEnter={clear} onPointerLeave={()=>{if(!pinned) hover("");}}
        onClick={()=>pin(p)} onPointerDown={()=>{if(!drag.current) pin(p);}}
        onFocus={()=>{clear(); if(!pinned) pin(p);}}>
        <div className="side-card-surface">
          <header onPointerDown={e=>start(e,p)} title="拖动移动 · 双击放大"
            onDoubleClick={e=>{if(!(e.target as Element).closest("button")) maximize();}}>
            <strong><DeskMark id={c.id}/>{c.panelTitle??c.title} {c.count ?? ""}</strong>{c.headerAction}
            <div onClick={e=>e.stopPropagation()} className="ws-buttons">
          <button type="button" className="panel-orb" aria-label="窗口操作" title="窗口操作" onClick={e=>e.currentTarget.focus()}/>
              {nativePanels && <button title={c.tabs?"将当前页签独立到桌面":"独立到桌面"} onClick={()=>detach(p)}><DeskMark compact id="pop"/></button>}
              {(docked || stack.length<capacity) && <button title={docked?"退出分屏":"右侧分屏"} onClick={()=>pin({...p,max:false,slot:docked?undefined:p.slot,split:docked?undefined:split?.split??.46})}><DeskMark compact id={docked?"unsplit":"split"}/></button>}
              <button title={p.max?"还原":"放大"} onClick={maximize}><DeskMark compact id={p.max?"restore":"maximize"}/></button>
              <button aria-label={"收起"+c.title} title="收起" onClick={()=>close(p.id)}><DeskMark compact id="close"/></button>
            </div>
          </header>
          {c.id==="tools"?toolbox(p):c.tabs ? tabBody(c.tabs,p) : c.icon ? <>{toolNotice && <div className="tool-notice">{toolNotice}</div>}{c.body}</> :
            <div className="side-card-body" tabIndex={0}>{c.body}</div>}
        </div>
        {!p.max && (docked?["w"]:directions).map(edge=><div key={edge} className={"ws-grip "+edge}
          style={{cursor:edge+"-resize"}} onPointerDown={e=>start(e,p,edge)}/>)}
      </section>;
    })}
    </PanelDeck>
  </aside>
  </>;
}
