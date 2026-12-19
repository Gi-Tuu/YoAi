import { DeskMark } from "./DeskMark";
import type { DeliveryCommand } from "./FileChanges";
import { createPortal } from "react-dom";
import { QueueContext, QueueList } from "./Queue";
import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { PointerEvent, ReactNode } from "react";
import { nativePanels, popOut, useDetached } from "../lib/panels";
import "./Workspace.css";

type Box = { left: number; top: number; width: number; height: number };
type Panel = Box & { id: string; split?: number; slot?: number; weight?: number; max?: boolean };
type Target = "split" | "return" | "desktop" | null;
type Gesture = {
  pointer: number; x: number; y: number; edge: string; original: Panel;
  start: Box; next?: Panel; target?: Target; fromTile: boolean;
};
export interface Card {
  id: string; title: string; panelTitle?: string; count?: number;
  icon?: string; width?: number; height?: number; body: ReactNode;
  /** 不在右侧图版栏单独占格（由「工具」小窗里的入口打开）。 */
  dockHidden?: boolean;
}
const OpenCardContext = createContext<(id: string) => void>(() => {});
export const useOpenCard = () => useContext(OpenCardContext);
const key = "yoai.workspace.v1";
const clamp = (n: number, max: number, min = 0) => Math.min(max, Math.max(min, n));
const symbols: Record<string,string> = { facts: "◇", goals: "⚑", memory: "✧" };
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
type Layout={name:string;windows:Panel[];external:string[]};
const layoutStore="yoai.workspace.saved";
function layouts():Layout[]{
  try{
    const saved=JSON.parse(localStorage.getItem(layoutStore)??"[]");
    return saved.filter((l:Layout)=>typeof l.name==="string"&&Array.isArray(l.windows)&&Array.isArray(l.external));
  }catch{return []}
}
const directions = ["n","ne","e","se","s","sw","w","nw"];

function load(cards: Card[]): Panel[] {
  try {
    const list: Panel[] = JSON.parse(localStorage.getItem(key) ?? "[]");
    return list.filter(p => !["reader","delivery"].includes(p.id) && cards.some(c => c.id === p.id) &&
      [p.left,p.top,p.width,p.height,p.split ?? 0,p.slot ?? 0,p.weight ?? 1].every(Number.isFinite));
  } catch { return []; }
}

function snap(n: number, stops: number[]) {
  return stops.reduce((best, v) => Math.abs(v-n) <= 9 &&
    (best === n || Math.abs(v-n) < Math.abs(best-n)) ? v : best, n);
}

export function Workspace({ cards, onFilesOpen, toolNotice }: {
  cards: Card[]; onFilesOpen?: (opened: boolean) => void; toolNotice?: string;
}) {
  const root = useRef<HTMLElement>(null);
  const drag = useRef<Gesture | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>();
  const skipClick = useRef(false);
  const [size, setSize] = useState({ width: 1000, height: 640 });
  const [panels, setPanels] = useState(() => load(cards));
  const [hint,setHint] = useState<{ title:string; y:number }>();
  const [preview, setPreview] = useState("");
  const [hidden, setHidden] = useState(false);
  const [moving, setMoving] = useState<Panel>();
  const [target, setTarget] = useState<Target>(null);
  const W = Math.max(1, size.width - 76), H = Math.max(1, size.height - 16);
  const canSplit = W >= 684;
  const detached = useDetached();
  const [presets,store]=useState(layouts);
  const [menu,showMenu]=useState(false);
  const [name,rename]=useState("");
  const [switching,transition]=useState(false);
  const menuBox=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    if(!menu)return;
    function outside(e:Event){
      if(!menuBox.current?.contains(e.target as Node)&&!(e.target as Element).closest?.(".layout-toggle"))showMenu(false);
    }
    window.addEventListener("pointerdown",outside,true);
    return ()=>window.removeEventListener("pointerdown",outside,true);
  },[menu]);
  useEffect(()=>{
    if(!switching)return;
    const t=setTimeout(()=>transition(false),380);
    return ()=>clearTimeout(t);
  },[switching]);
  function remember(next:Layout[]){
    try{localStorage.setItem(layoutStore,JSON.stringify(next));store(next);rename("")}
    catch{setFailure("布局保存失败")}
  }
  function saveLayout(){
    const title=name.trim();
    if(!title||presets.some(l=>l.name===title))return;
    const keep=(id:string)=>!["queue","reader","delivery"].includes(id);
    remember([...presets,{name:title,windows:panels.filter(p=>keep(p.id)),external:detached.filter(keep)}]);
  }
  function arrange(windows:Panel[],external:string[]=[]){
    clear();setPreview("");setHidden(false);showMenu(false);transition(true);
    const known=windows.filter(p=>cards.some(c=>c.id===p.id));
    setPanels(old=>[...old.filter(p=>detached.includes(p.id)&&!known.some(w=>w.id===p.id)),...known]);
    for(const id of external){
      const p=known.find(w=>w.id===id);
      if(p&&!detached.includes(id))void popOut(id,{width:p.width,height:p.height},true).catch(e=>setFailure(String(e)));
    }
  }
  function preset(ids:string[],desktop=false){
    const list=ids.flatMap((id,i)=>{
      const c=cards.find(item=>item.id===id);
      if(!c)return [];
      return [{...initial(c),top:i*38,left:Math.max(0,W-(c.width??380)-i*42),
        split:desktop?undefined:.47,slot:i,weight:1}];
    });
    arrange(list,desktop?ids:[]);
  }
  const [failure,setFailure] = useState("");
  const queue=useContext(QueueContext);
  const count=queue?.items.length??0;
  const queueCard=cards.find(c=>c.id==="queue");
  const local = panels.filter(p=>!detached.includes(p.id) && (p.id!=="queue" || count>0));
  const visible = hidden ? [] : local;
  function detach(p:Panel) {
    clear(); setPreview(""); setHint(undefined); setFailure("");
    if(!detached.includes(p.id)) pin(p);
    void popOut(p.id,{width:p.width,height:p.height}).catch(e=>setFailure(String(e)));
  }
  function outside(e:PointerEvent) {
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
  const filesOpen = visible.some(p => p.id === "files") || preview === "files" || moving?.id === "files";
  useEffect(() => onFilesOpen?.(filesOpen), [filesOpen, onFilesOpen]);
  useEffect(() => {
    if (adjusting) return;
    try { localStorage.setItem(key, JSON.stringify(panels)); } catch { /* 临时布局 */ }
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
    const layout = root.current?.closest<HTMLElement>(".chat-layout");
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
    const tool = cards.find(c => c.id === p.id)?.icon;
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
    const handle=p.id==="delivery"&&fromTile?root.current:e.currentTarget;
    handle?.setPointerCapture(e.pointerId);
  }
  useLayoutEffect(()=>{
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
      const file=visible.find(p=>p.id==="files");
      const p=initial(c);
      if(file)p.left=Math.max(0,fit(file).left-p.width-10);
      if(detached.includes("reader"))detach(p);
      else pin(p);
    }
    window.addEventListener("yoai:read",read);
    window.addEventListener("yoai:delivery",launch);
    return ()=>{window.removeEventListener("yoai:delivery",launch);window.removeEventListener("yoai:read",read)};
  });
  function move(e: PointerEvent) {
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
      else if (x>=W-44 && x<=W+8 && rows.filter(row=>row.id!==p.id).length<capacity) {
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
    if (!g.next) {
      if(!cancel&&g.fromTile&&g.original.id==="delivery")pin(g.original);
      return;
    }
    skipClick.current=true;
    if (!cancel) {
      if (!g.edge && outside(e)) detach({...g.original,...fit({...g.original,max:false,split:undefined})});
      else if (g.target==="return") close(g.original.id);
      else if (g.target==="split") pin({...g.next,split:split?.split??.46,weight:g.original.weight},insert);
      else pin(g.next);
    }
    setMoving(undefined); setTarget(null);
  }
  // 指针捕获期间不重排节点，否则 WebView 会中断拖动并重新加载 iframe。
  const shown = local.map(p=>moving && p.id===moving.id ? moving : p);
  if (moving && !shown.includes(moving)) shown.push(moving);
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
  return <OpenCardContext.Provider value={openCard}>
  <aside ref={root} className="workspace" aria-label="会话资料与工具"
    data-switching={switching} data-drag={!!moving || adjusting} onPointerMove={move} onPointerUp={e=>end(e)}
    onPointerCancel={e=>end(e,true)} onLostPointerCapture={e=>end(e,true)}
    onPointerDownCapture={()=>{skipClick.current=false;}}
    onClickCapture={e=>{if(skipClick.current && e.detail){e.stopPropagation();skipClick.current=false;}}}>
    {!!count && queue?.slot && queueCard && !detached.includes("queue") &&
      !visible.some(p=>p.id==="queue") && createPortal(
        <QueueList grab={e=>start(e,initial(queueCard),"",true)}
          open={()=>openCard("queue")} pop={()=>detach(initial(queueCard))}/>,queue.slot)}
    <div className="ws-dock" data-drop={target==="return"}>
      {cards.filter(c => !c.dockHidden).map(c => {
        const external = detached.includes(c.id);
        const active = visible.find(p=>p.id===c.id);
        return <button key={c.id} data-tile={c.id} data-external={external} aria-expanded={external || !!active || preview===c.id}
          title={external?c.title+" · 显示独立窗口":c.title+" · 拖出应用可独立使用"} aria-label={c.title}
          onPointerEnter={e=>{
            if(e.pointerType==="touch" || drag.current) return;
            const rect=e.currentTarget.getBoundingClientRect();
            setHint({title:c.title,y:rect.top-root.current!.getBoundingClientRect().top+rect.height/2});
            if(!active && !external) hover(c.id);
          }}
          onPointerLeave={()=>{setHint(undefined);hover("");}}
          onPointerDown={e=>{if(!external)start(e,active??initial(c),"",true);}}
          onClick={()=>external ? detach(initial(c)) : pin(active??panels.find(p=>p.id===c.id)??initial(c))}>
          <span aria-hidden="true">{c.icon??symbols[c.id]}</span><span>{c.title}</span>
          {!!c.count && <small>{c.count}</small>}
        </button>;
      })}
      <button className="layout-toggle" aria-label="工作区布局" aria-expanded={menu} title="工作区布局" onClick={()=>showMenu(!menu)}>⊞</button>
      <button title="隐藏或恢复全部 · Ctrl+Shift+空格" aria-label={hidden?"恢复窗口":"隐藏窗口"} onClick={toggle}>{hidden?"◉":"◌"}</button>
      <button title="重置布局" aria-label="重置布局" onClick={()=>{clear();setPanels(panels.filter(p=>detached.includes(p.id)));setPreview("");setHidden(false);}}>↺</button>
    </div>
    {menu&&<div ref={menuBox} className="layout-menu" role="group" aria-label="选择工作区布局">
      <strong>工作区布局</strong>
      <button onClick={()=>preset(["files","terminal"])}>开发 <small>文件 / 终端</small></button>
      <button onClick={()=>preset(["browser"])}>调研 <small>浏览器</small></button>
      <button onClick={()=>preset(["files"])}>写作 <small>文件与预览</small></button>
      {nativePanels&&<button onClick={()=>preset(["browser","terminal"],true)}>自由 <small>桌面独立窗口</small></button>}
      {presets.map(l=><div key={l.name}><button onClick={()=>arrange(l.windows,l.external)}>{l.name}</button>
        <button aria-label={"移除布局 "+l.name} onClick={()=>remember(presets.filter(item=>item!==l))}>×</button></div>)}
      <form onSubmit={e=>{e.preventDefault();saveLayout()}}>
        <input aria-label="布局名称" placeholder="当前布局命名" value={name} maxLength={24} onChange={e=>rename(e.target.value)}/>
        <button disabled={!name.trim()||presets.some(l=>l.name===name.trim())}>保存</button>
      </form>
      <small>{presets.some(l=>l.name===name.trim())?"名称已使用":"切换保留独立窗口，临时文件组和队列不保存"}</small>
    </div>}
    {hint && !preview && !moving && <span className="ws-hint" style={{top:hint.y}}>{hint.title}</span>}
    {failure && <button className="ws-failure" onClick={()=>setFailure("")}>无法打开独立窗口 · {failure} ×</button>}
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
    {shown.map(p=>{
      const c=cards.find(item=>item.id===p.id)!;
      const pinned=visible.some(q=>q.id===p.id);
      const box=fit(p);
      const concealed=hidden && p.id!==preview && p.id!==moving?.id;
      const docked=!!p.split && rows.some(r=>r.id===p.id);
      const maximize=()=>pin({...p,max:!p.max});
      return <section key={p.id} hidden={concealed} aria-label={c.panelTitle??c.title} className="ws-panel"
        data-split={docked} data-pinned={pinned} data-max={p.max ? "true" : undefined} style={{...box,zIndex:moving?.id===p.id?18:layers.get(p.id)!+(docked?0:9)}}
        onPointerEnter={clear} onPointerLeave={()=>{if(!pinned) hover("");}}
        onClick={()=>pin(p)} onPointerDown={()=>{if(!drag.current) pin(p);}}
        onFocus={()=>{clear(); if(!pinned) pin(p);}}>
        <div className="side-card-surface">
          <header onPointerDown={e=>start(e,p)} title="拖动移动 · 双击放大"
            onDoubleClick={e=>{if(!(e.target as Element).closest("button")) maximize();}}>
            <strong><DeskMark id={c.id}/>{c.panelTitle??c.title} {c.count ?? ""}</strong>
            <div onClick={e=>e.stopPropagation()} className="ws-buttons">
              {nativePanels && <button title="独立到桌面" onClick={()=>detach(p)}>↗</button>}
              {(docked || stack.length<capacity) && <button title={docked?"退出分屏":"右侧分屏"} onClick={()=>pin({...p,max:false,slot:docked?undefined:p.slot,split:docked?undefined:split?.split??.46})}>◫</button>}
              <button title={p.max?"还原":"放大"} onClick={maximize}>{p.max?"❐":"□"}</button>
              <button aria-label={"收起"+c.title} onClick={()=>close(p.id)}>×</button>
            </div>
          </header>
          {c.icon ? <>{toolNotice && <div className="tool-notice">{toolNotice}</div>}{c.body}</> :
            <div className="side-card-body" tabIndex={0}>{c.body}</div>}
        </div>
        {!p.max && (docked?["w"]:directions).map(edge=><div key={edge} className={"ws-grip "+edge}
          style={{cursor:edge+"-resize"}} onPointerDown={e=>start(e,p,edge)}/>)}
      </section>;
    })}
  </aside>
  </OpenCardContext.Provider>;
}
