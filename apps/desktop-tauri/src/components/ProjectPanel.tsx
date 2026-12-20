import { useLayoutEffect, useEffect, useRef, useState, type DragEvent, type ReactNode } from "react";
import { open } from "@tauri-apps/plugin-dialog";
import { ipc } from "../lib/ipc";
import { destinations, type Destination } from "../lib/sidebar";
import type { ProjectInfo, SessionInfo } from "../types/ipc";
import "./ConversationRail.css";

const paths={
  chat:"M14 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-8M17 3l4 4-10 10-5 1 1-5Z",
  goals:"M2 19 10 5l4 7 2-3 6 10ZM7 11l3 2 3-2",
  galaxy:"M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M5 10C-5 21 9 17 16 13S24 4 18 6",
  knowledge:"M12 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0M19 8a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M15 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M7 20a2 2 0 1 1-4 0 2 2 0 1 1 4 0M8 7l6 1M14 9l-6 6M10 18l5-1",
  schedule:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l4 2",
  business:"M3 7h18v13H3ZM8 7V4h8v3M3 12h18M10 12v2h4v-2",
  comms:"M3 4h18v16H3ZM3 5l9 8 9-8",
  more:"M3 3h7v7H3ZM14 3h7v7h-7ZM3 14h7v7H3ZM14 14h7v7h-7Z",
  search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6",
  folder:"M2 19V5h7l2 3h11v11ZM2 10h20",
  open:"M3 18V5h7l2 3h8v3M3 19l3-8h16l-3 8Z",
  thread:"M4 16a9 8 0 1 1 4 3l-5 2Z",
  model:"M12 2l9 5v10l-9 5-9-5V7ZM3 7l9 5 9-5M12 12v10",
  usage:"M4 20V9M12 20V3M20 20v-6",
  mcp:"M8 3v5m8-5v5M5 8h14v4a7 7 0 0 1-14 0ZM12 19v3",
  skill:"M12 2l3 7 7 3-7 3-3 7-3-7-7-3 7-3Z",
  boundary:"M12 2l9 4v6q0 6-9 10-9-4-9-10V6ZM8 12l3 3 5-6",
  meta:"M4 20V5M4 15q14 0 14-11M13 8l5-4 3 6",
  settings:"M3 7h7m4 0h7M3 17h11m4 0h3M10 4v6m7 4v6",
};
function Icon({name}:{name:string}){
  return <svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor"
    strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name as keyof typeof paths]??paths.settings}/></svg>;
}

interface Props {
  projects: ProjectInfo[]; sessions: SessionInfo[]; currentSessionId: string;
  ready:boolean;busy:boolean;onError:(message:string)=>void;
  space?:string;
  onSpace?:(id:string,source:HTMLElement)=>void;
  onSearch?:()=>void;
  onNew?:(source:HTMLElement,request:()=>Promise<void>)=>void;
  onPick?:(id:string,source:HTMLElement)=>void;
  onEdit?:(action:"rename"|"delete",s:SessionInfo)=>void;
  sessionLabel?:(s:SessionInfo)=>string;
}

function Menu({label,children,trigger="…",className=""}:{label:string;children:ReactNode;trigger?:ReactNode;className?:string}){
  const [pos,setPos]=useState<{left:number;top:number}|null>(null);
  const host=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const row=host.current?.closest<HTMLElement>(".rail-row");
    if(!row)return;
    function open(e:MouseEvent){
      e.preventDefault();
      setPos({left:e.clientX,top:e.clientY});
    }
    row.addEventListener("contextmenu",open);
    return ()=>row.removeEventListener("contextmenu",open);
  },[]);
  useLayoutEffect(()=>{
    const pop=host.current?.querySelector<HTMLElement>(".rail-pop");
    if(!pop||!pos)return;
    pop.style.left=Math.max(6,Math.min(innerWidth-pop.offsetWidth-8,pos.left))+"px";
    pop.style.top=Math.max(6,Math.min(innerHeight-pop.offsetHeight-8,pos.top))+"px";
    pop.querySelector<HTMLButtonElement>("button:enabled")?.focus({preventScroll:true});
  },[pos]);
  useEffect(()=>{
    if(!pos)return;
    const close=()=>setPos(null);
    const outside=(e:Event)=>{
      if(e.target instanceof Element&&e.target.closest(".auto-orbit"))return;
      if(!host.current?.contains(e.target as Node))close();
    };
    const key=(e:KeyboardEvent)=>{
      if(e.key==="Escape"){close();host.current?.querySelector("button")?.focus();return}
      const options=Array.from(host.current?.querySelectorAll<HTMLElement>(".rail-pop button:enabled,.rail-pop summary")??[])
        .filter(el=>el.matches("summary")||!el.closest("details:not([open])"));
      if(!options.length||!["ArrowDown","ArrowUp","Home","End"].includes(e.key))return;
      e.preventDefault();
      const i=options.indexOf(document.activeElement as HTMLButtonElement);
      options[e.key==="Home"?0:e.key==="End"?options.length-1:(i+options.length+(e.key==="ArrowDown"?1:-1))%options.length]?.focus();
    };
    window.addEventListener("pointerdown",outside,true);
    window.addEventListener("focusin",outside);
    window.addEventListener("scroll",outside,true);
    window.addEventListener("resize",close);
    window.addEventListener("keydown",key);
    return ()=>{
      window.removeEventListener("pointerdown",outside,true);
      window.removeEventListener("focusin",outside);
      window.removeEventListener("scroll",outside,true);
      window.removeEventListener("resize",close);
      window.removeEventListener("keydown",key);
    };
  },[pos]);
  return <div className={"rail-options "+className} ref={host}>
    <button aria-label={label} title={label} aria-expanded={!!pos} onClick={e=>{
      const r=e.currentTarget.getBoundingClientRect();
      setPos(pos?null:{left:r.right+3,top:Math.max(8,Math.min(innerHeight-(className?345:156),r.top-4))});
    }}>{trigger}</button>
    {pos&&<div className="rail-pop" role="menu" style={pos} onClick={e=>{if((e.target as Element).closest("button"))setPos(null)}}>{children}</div>}
  </div>;
}

// Only drags started by this list are accepted. Never expose session names or paths.
function useRailDrag<T extends string>(items:T[], reorder:(items:T[])=>void,
  move?:(session:string,project:string)=>void){
  const source=useRef<T|null>(null);
  const marker=useRef<HTMLElement|null>(null);
  function clear(){
    if(marker.current)delete marker.current.dataset.drop;
    marker.current=null;
  }
  function location(e:DragEvent<HTMLElement>,target:T){
    const from=source.current;
    if(!from||from===target)return;
    const rect=e.currentTarget.getBoundingClientRect();
    const y=(e.clientY-rect.top)/rect.height;
    const sortable=items.includes(from)&&items.includes(target);
    if(move&&from.startsWith("s:")&&target.startsWith("p:")&&(!sortable||(y>.25&&y<.75)))return "inside";
    if(sortable)return y<.5?"before":"after";
  }
  return (id:T,draggable=true)=>({
    draggable,
    onDragStart(e:DragEvent<HTMLElement>){
      if(!draggable){e.preventDefault();return}
      source.current=id;
      e.dataTransfer.effectAllowed="move";
      e.dataTransfer.setData("application/x-yoai-rail","1");
    },
    onDragOver(e:DragEvent<HTMLElement>){
      const pos=location(e,id);
      if(!pos)return;
      e.preventDefault();
      e.dataTransfer.dropEffect="move";
      if(marker.current!==e.currentTarget){clear();marker.current=e.currentTarget}
      e.currentTarget.dataset.drop=pos;
    },
    onDragLeave(e:DragEvent<HTMLElement>){
      if(marker.current===e.currentTarget&&!e.currentTarget.contains(e.relatedTarget as Node|null))clear();
    },
    onDragEnd(){clear();source.current=null},
    onDrop(e:DragEvent<HTMLElement>){
      const from=source.current,pos=location(e,id);
      clear();source.current=null;
      if(!from||!pos)return;
      e.preventDefault();
      if(pos==="inside"){move?.(from.slice(2),id.slice(2));return}
      const next=items.filter(x=>x!==from);
      next.splice(next.indexOf(id)+(pos==="after"?1:0),0,from);
      reorder(next);
    }
  });
}

export function Shortcuts({pins,reorder,page,go,weak,schedulerOff,offlineDemo}:{pins:Destination[];reorder:(items:Destination[])=>void;page:string;
  go:(id:Destination,source:HTMLElement)=>void;weak:number;schedulerOff:boolean;offlineDemo:boolean}){
  const drag=useRailDrag(pins,reorder);
  function action(id:Destination){
    const item=destinations.find(e=>e.id===id)!;
    const alert=id==="galaxy"&&weak?weak+" 项薄弱":id==="schedule"&&schedulerOff?"定时已关闭":id==="model"&&offlineDemo?"离线演示":"";
    return <button key={id} {...(pins.includes(id)?drag(id):{})} className="rail-link" data-page={id} aria-current={page===id?"page":undefined}
      title={item.label+(alert?" · "+alert:"")} onClick={e=>go(id,e.currentTarget)}>
      <Icon name={id}/>{item.label}{alert&&<i aria-hidden="true"/>}
    </button>;
  }
  return <>
    {pins.map(action)}
    <Menu label="更多" className="rail-more" trigger={<><Icon name="more"/>更多</>}>
      <button onClick={e=>go("general",e.currentTarget)}><Icon name="settings"/>自定义快捷入口</button>
      {destinations.filter(d=>!pins.includes(d.id)&&d.id!=="general").map(d=>action(d.id))}
    </Menu>
  </>;
}

const favoriteKey="yoai-conversation-favorites";
function readFavorites():string[]{
  try{
    const a:unknown=JSON.parse(localStorage.getItem(favoriteKey)??"[]");
    return Array.isArray(a)?[...new Set(a.filter((s):s is string=>typeof s==="string"))]:[];
  }catch{return []}
}

export function ProjectPanel({space,onSpace,projects,sessions,currentSessionId,ready,busy,onError,onSearch,onNew,onPick,onEdit,sessionLabel,children}:Props&{children?:ReactNode}){
  const [query,setQuery]=useState("");
  const [search,setSearch]=useState(false);
  const [favorites,setFavorites]=useState(readFavorites);
  const [expanded,setExpanded]=useState<Record<string,boolean>>({});
  const key=query.trim().toLowerCase();
  const current=sessions.find(s=>s.id===currentSessionId);
  const active=projects.find(p=>p.id===current?.project_id);
  const known=new Map(projects.map(p=>[p.id,p]));
  const pinned=new Set(favorites);
  const dialog=useRef<HTMLDialogElement>(null);
  const [pending,setPending]=useState<{sid:string;pid:string}|null>(null);
  const session=sessions.find(s=>s.id===pending?.sid);
  const project=known.get(pending?.pid??"");
  const drag=useRailDrag(favorites,setFavorites,ready&&!busy?(sid,pid)=>{
    if(sessions.find(s=>s.id===sid)?.project_id!==pid)setPending({sid,pid});
  }:undefined);
  useEffect(()=>{
    if(pending&&session&&project)dialog.current?.showModal();
    else dialog.current?.close();
  },[pending,session?.id,project?.id]);
  function confirmMove(){
    if(!session||!project||busy||!ready)return;
    setPending(null);
    void ipc.moveSession(session.id,project.id).then(()=>{
      setExpanded(old=>({...old,[project.id]:true}));
      setQuery("");setSearch(false);
    }).catch(e=>onError(String(e)));
  }
  useEffect(()=>{localStorage.setItem(favoriteKey,JSON.stringify(favorites))},[favorites]);
  useEffect(()=>{
    if(active)setExpanded(old=>({...old,[active.id]:true}));
  },[currentSessionId,active?.id]);
  const pin=(id:string)=><button onClick={()=>setFavorites(old=>old.includes(id)?old.filter(v=>v!==id):[...old,id])}>
    {pinned.has(id)?"取消置顶":"置顶"}</button>;
  function create(source:HTMLElement,request:()=>Promise<void>){
    setQuery("");setSearch(false);
    if(onNew)onNew(source,request);
    else void request().catch(e=>onError(String(e)));
  }
  async function pickFolder(source:HTMLElement){
    try{
      const path=await open({directory:true,multiple:false,title:"选择项目文件夹"});
      if(typeof path!=="string"||!path)return;
      const name=path.split(/[\\/]/).filter(Boolean).pop()||"项目";
      create(source,()=>ipc.createProject(name,path,name+" · 会话"));
    }catch(e){onError(String(e))}
  }
  function row(s:SessionInfo,nested=false){
    const parent=known.get(s.project_id??"");
    const activeRow=!space&&s.id===currentSessionId;
    return <li key={s.id} className="rail-row" {...drag("s:"+s.id,pinned.has("s:"+s.id)||(ready&&!busy))}>
      <button className="rail-pick" title={(parent?parent.name+" / ":"")+(sessionLabel?.(s)??s.name)}
        aria-current={activeRow?"true":undefined} disabled={busy&&!activeRow} onClick={e=>onPick?.(s.id,e.currentTarget)}>
        {!nested&&<Icon name="thread"/>}<span>{s.name}</span>
      </button>
      <Menu label={"会话操作 "+s.name}>
        {pin("s:"+s.id)}
        <button onClick={()=>void navigator.clipboard.writeText(s.name).catch(e=>onError(String(e)))}>复制会话名</button>
        {projects.some(p=>p.id!==s.project_id)&&<details className="move-options">
          <summary>移动到项目</summary>
          {projects.filter(p=>p.id!==s.project_id).map(p=><button key={p.id} disabled={!ready||busy} onClick={()=>setPending({sid:s.id,pid:p.id})}>{p.name}</button>)}
        </details>}
        <button disabled={busy} onClick={()=>onEdit?.("rename",s)}>重命名</button>
        <button className="rail-remove" disabled={busy} onClick={()=>onEdit?.("delete",s)}>删除会话</button>
      </Menu>
    </li>;
  }
  const inProject=new Map<string,SessionInfo[]>();
  const ordinary:SessionInfo[]=[],missing:SessionInfo[]=[];
  const pinnedRows=new Map<string,ReactNode>();
  for(const s of sessions){
    const p=known.get(s.project_id??"");
    if(key&&!s.name.toLowerCase().includes(key)&&!p?.name.toLowerCase().includes(key))continue;
    if(pinned.has("s:"+s.id)){pinnedRows.set("s:"+s.id,<ul key={"s:"+s.id}>{row(s)}</ul>);continue}
    if(p){
      const list=inProject.get(p.id)??[];
      list.push(s);inProject.set(p.id,list);
    }else if(s.mode==="project"||s.project_id)missing.push(s);
    else ordinary.push(s);
  }
  const folders:ReactNode[]=[];
  for(const p of projects){
    const rows=inProject.get(p.id)??[];
    if(key&&!rows.length&&!p.name.toLowerCase().includes(key))continue;
    const opened=!!key||(expanded[p.id]??(active?.id===p.id));
    const folder=<section key={"p:"+p.id} aria-label={p.name} className="rail-folder">
      <div className="rail-row" {...drag("p:"+p.id,pinned.has("p:"+p.id))}>
        {onSpace?<><button data-memory-project={p.id} className="space-folder" aria-label={(opened?"收起":"展开")+p.name+"会话"} aria-expanded={opened}
          onClick={()=>setExpanded(old=>({...old,[p.id]:!opened}))}><Icon name={opened?"open":"folder"}/></button>
          <button className="rail-pick space-name" aria-current={space===p.id?"page":undefined} title={p.path}
            onClick={e=>onSpace(p.id,e.currentTarget)}><span>{p.name}</span></button></>:
        <button className="rail-pick" title={p.path} aria-expanded={opened} onClick={()=>setExpanded(old=>({...old,[p.id]:!opened}))}>
          <Icon name={opened?"open":"folder"}/><span>{p.name}</span>
        </button>}
        <Menu label={"项目操作 "+p.name}>
          <button disabled={!ready||busy} onClick={e=>create(e.currentTarget,()=>ipc.newSessionInProject(p.id))}>新建项目会话</button>
          {pin("p:"+p.id)}
          <button className="rail-remove" title="保留已有会话" disabled={!ready||busy}
            onClick={()=>void ipc.deleteProject(p.id).catch(e=>onError(String(e)))}>移除项目，保留会话</button>
        </Menu>
      </div>
      {opened&&<ul>{rows.map(s=>row(s,true))}{!rows.length&&<li className="rail-empty">暂无未置顶会话</li>}</ul>}
    </section>;
    if(pinned.has("p:"+p.id))pinnedRows.set("p:"+p.id,folder);
    else folders.push(folder);
  }
  return <>
    {pending&&session&&project&&<dialog className="rail-confirm" ref={dialog} aria-labelledby="move-title" onCancel={()=>setPending(null)}>
      <strong id="move-title">移入「{project.name}」？</strong>
      <p>「{session.name}」将保留聊天记录，后续使用这个项目的记忆和文件读写工具。原有记忆不会迁移。</p>
      <code>{project.path}</code>
      {pinned.has("s:"+session.id)&&<p>此会话仍会显示在置顶区。</p>}
      <footer><button autoFocus onClick={()=>setPending(null)}>取消</button>
        <button disabled={busy||!ready} onClick={confirmMove}>确认移入</button></footer>
    </dialog>}
    <div className="rail-new">
      <button className="rail-link" data-page="chat" disabled={!ready||busy}
        onClick={e=>create(e.currentTarget,()=>ipc.createSession("新会话"))}><Icon name="chat"/>新对话</button>
      <button aria-label="搜索会话或项目" title="全局搜索 · Ctrl + K" onClick={onSearch??(()=>{setQuery("");setSearch(!search)})}><Icon name="search"/></button>
    </div>
    {search?<input autoFocus type="search" className="rail-search" aria-label="搜索会话或项目" placeholder="搜索会话或项目"
      value={query} onChange={e=>setQuery(e.target.value)} onKeyDown={e=>{if(e.key==="Escape"){setSearch(false);setQuery("")}}}/>:children}
    <section className="rail-history" aria-label="会话">
      {pinnedRows.size>0&&<section aria-label="置顶"><h3>置顶</h3>{favorites.map(id=>pinnedRows.get(id))}</section>}
      {(!key||folders.length>0)&&<section aria-label="项目">
        <h3>项目<button aria-label="创建项目" title="创建项目" disabled={!ready||busy} onClick={e=>void pickFolder(e.currentTarget)}>＋</button></h3>
        {folders}
      </section>}
      {missing.length>0&&<section aria-label="项目未关联"><h3>项目未关联</h3><ul>{missing.map(s=>row(s))}</ul></section>}
      {ordinary.length>0&&<section aria-label="普通会话"><h3>最近对话</h3><ul>{ordinary.map(s=>row(s))}</ul></section>}
      {key&&!pinnedRows.size&&!folders.length&&!ordinary.length&&!missing.length&&<p className="rail-empty">没有匹配的会话</p>}
    </section>
  </>;
}
