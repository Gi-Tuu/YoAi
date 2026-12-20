import {useMemo,useEffect,useRef,useState} from "react";
import {ipc} from "../lib/ipc";
import type {FileContentMsg,FileTreeMsg,KnowledgeEntry,ProjectInfo,SessionInfo} from "../types/ipc";
import {ProjectVista,growth} from "./ProjectVista";
import {Preview} from "./FileDesk";
import {EmptyState} from "./EmptyState";
import "./projectSpace.css";

function date(value?:string){
  if(!value||!Number.isFinite(Date.parse(value)))return "";
  return new Date(value).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false});
}

function ProjectFiles({id}:{id:string}){
  const [dir,go]=useState("");
  const [target,open]=useState("");
  const [query,search]=useState("");
  const [rev,refresh]=useState(0);
  const [tree,setTree]=useState<FileTreeMsg>();
  const [doc,read]=useState<FileContentMsg>();
  const [error,fail]=useState("");
  useEffect(()=>{
    const ticket=crypto.randomUUID();
    fail("");read(undefined);
    if(!target)setTree(undefined);
    const timer=setTimeout(()=>fail("等待文件响应超时"),15000);
    const off=ipc.onMessage(m=>{
      if(m.type!=="project.file"||m.ticket!==ticket||m.project_id!==id)return;
      clearTimeout(timer);
      const data=m.result;
      fail(data.type==="error"?data.message:"");
      if(data.type==="file.tree")setTree(data);
      if(data.type==="file.content")read(data);
    });
    void ipc.send({v:1,type:target?"fs.read":"fs.list",project_id:id,ticket,path:target||dir})
      .catch(e=>{clearTimeout(timer);fail(String(e))});
    return ()=>{clearTimeout(timer);off()};
  },[id,dir,target,rev]);
  function folder(path:string){search("");open("");go(path)}
  const crumbs=dir.split("/").filter(Boolean);
  const entries=tree?.entries.filter(e=>e.name.toLowerCase().includes(query.trim().toLowerCase()));
  return <section className="space-files">
    <div className="space-crumbs">
      <button onClick={()=>folder("")}>项目根目录</button>
      {crumbs.map((name,i)=><button key={i} onClick={()=>folder(crumbs.slice(0,i+1).join("/"))}> / {name}</button>)}
      <button onClick={()=>refresh(v=>v+1)}>刷新</button>
    </div>
    <div className="space-reader" data-open={!!target||!tree}>
      <div className="space-index">
        <input type="search" aria-label="筛选当前目录" placeholder="筛选当前目录" value={query} onChange={e=>search(e.target.value)}/>
        {entries?.map(e=><button key={e.path} aria-current={target===e.path} onClick={()=>e.is_dir?folder(e.path):open(e.path)}>
          <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
            <path d={e.is_dir?"M2 5H10L13 8H22V20H2ZM2 11H22":"M5 3H14L19 8V21H5ZM14 3V8H19M8 12H16M8 16H14"}/>
          </svg>{e.name}</button>)}
        {tree&&!entries?.length&&<EmptyState kind="file" text={query?"没有匹配文件":"这是一个空目录"}/>}
        {tree&&tree.entries.length>=500&&<small>当前仅列出前 500 项</small>}
      </div>
      <div className="space-sheet">
        {target&&<button className="space-back" onClick={()=>open("")}>← 返回目录</button>}
        {error?<EmptyState kind="error" text={error} retry={()=>refresh(v=>v+1)}/>:
          target&&doc?<Preview standalone={false} key={doc.path} close={()=>open("")} doc={{path:doc.path,text:doc.content,truncated:doc.truncated}}/>:
          <EmptyState kind="file" loading={!tree||!!target} text={!tree||target?"正在读取…":"选择文件，在这里阅读"} hint="只读预览，不会切换当前会话"/>}
      </div>
    </div>
  </section>;
}

type Props={project:ProjectInfo;sessions:SessionInfo[];dark:boolean;motion:boolean;busy:boolean;current?:string;
  enter:(id:string,source:HTMLElement)=>void;create:(source:HTMLElement)=>void;
  edit:(kind:"rename"|"delete",s:SessionInfo)=>void};

export function ProjectSpace({project,sessions,dark,motion,busy,current,enter,create,edit}:Props){
  const key="yoai.project.vista."+project.id;
  const [variant,setVariant]=useState(()=>{
    try{return Number(localStorage.getItem(key))||0}catch{return 0}
  });
  const [storageError,warn]=useState(false);
  function rotate(step:number){
    const next=(variant+step+12)%12;
    setVariant(next);
    try{localStorage.setItem(key,String(next));warn(false)}catch{warn(true)}
  }
  const [tab,choose]=useState("对话");
  const [query,search]=useState("");
  const [notes,store]=useState<KnowledgeEntry[]>();
  const [links,setLinks]=useState(0);
  const [error,fail]=useState("");
  const [version,refresh]=useState(0);
  const banner=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const id=project.id;
    fail("");
    const timer=setTimeout(()=>fail("未收到项目记忆，请重试"),12000);
    const request=()=>void ipc.getKnowledgeState(id).catch(e=>fail(String(e)));
    const off=ipc.onMessage(m=>{
      if(m.type==="knowledge.changed"&&m.scope===id)request();
      if(m.type!=="knowledge.state"||m.scope!==id&&!(m.error&&!m.scope))return;
      clearTimeout(timer);fail(m.error??"");
      if(!m.error){
        const entries=m.entries.filter(e=>e.scope===id);
        const ids=new Set(entries.map(e=>e.id));
        setLinks((m.edges??[]).filter(e=>ids.has(e.source)&&ids.has(e.target)).length);
        store(entries);
      }
    });
    request();
    return ()=>{off();clearTimeout(timer)};
  },[project.id,version]);
  const recent=(s:SessionInfo)=>s.last_active||s.created_at||"";
  const sorted=sessions.filter(s=>s.project_id===project.id).sort((a,b)=>(Date.parse(recent(b))||0)-(Date.parse(recent(a))||0));
  const latest=sorted[0];
  const growthKey="yoai-peak:"+project.id;
  const peak=useMemo(()=>{
    try{
      const peaks=[growthKey,"yoai-milestone:"+project.id+":true","yoai-milestone:"+project.id+":false"]
        .map(key=>JSON.parse(localStorage.getItem(key)??"null")??{});
      return {level:Math.max(...peaks.map(p=>p.level??0)),rings:Math.max(...peaks.map(p=>p.rings??0))};
    }
    catch{return {}}
  },[growthKey,notes]);
  const level=Math.max(peak.level??0,growth(sorted.length,notes?.length??0));
  const decisions=notes?.filter(n=>n.kind==="decision").length??0;
  const rings=Math.min(3,Math.max(peak.rings??0,Math.floor(level/2),decisions));
  const seenKey="yoai-milestone:"+project.id+":"+dark;
  const milestone=useMemo(()=>{
    try{return JSON.parse(localStorage.getItem(seenKey)??"null")??{}}
    catch{return {}}
  },[seenKey]);
  useEffect(()=>{
    if(!notes)return;
    try{
      localStorage.setItem(growthKey,JSON.stringify({level,rings}));
      localStorage.setItem(seenKey,JSON.stringify({level,rings,links,decisions}));
    }catch{/* no persistence */}
  },[seenKey,notes,level,rings,links,decisions]);
  const match=(value:string)=>value.toLowerCase().includes(query.toLowerCase().trim());
  const rows=sorted.filter(s=>match(s.name));
  const visible=notes?.filter(n=>match([n.title,n.content,...n.tags].join(" ")));
  const count=notes?String(notes.length)+(notes.length===400?"+":""):error?"—":"…";
  return <main className="project-space" aria-label="项目空间">
    <div className="space-inner">
      <div ref={banner} className="space-cover" onPointerMove={e=>{
        if(!motion)return;
        const rect=e.currentTarget.getBoundingClientRect();
        e.currentTarget.style.setProperty("--shift",((e.clientX-rect.left)/rect.width-.5)*9+"px");
      }} onPointerLeave={()=>banner.current?.style.removeProperty("--shift")}>
        <ProjectVista previous={milestone} decisions={decisions} links={links} rings={rings} seed={project.id+":"+variant} dark={dark} level={level} motion={motion}/>
        <div className="space-caption">
          <small><i>{Array.from(project.name)[0]}</i>项目空间</small>
          <h1>{project.name}</h1>
          <div className="space-location" title={project.path}>{project.path}</div>
          <div className="space-stats" title={dark?"会话和项目记忆逐渐形成卫星与星环":"会话和项目记忆逐渐长成山间松林"}>{sorted.length} 个会话　·　{count} 条项目记忆</div>
        </div>
        <div className="space-variants">
          <button aria-label="上一幅景色" onClick={()=>rotate(-1)}>‹</button>
          <button title="换一幅景色，不改变成长进度" onClick={()=>rotate(1)}>换景 · {variant+1}</button>
        </div>
      </div>
      {storageError&&<small role="status">本次换景未能保存到本机</small>}
      <div className="space-resume">
        {latest?<button disabled={busy&&latest.id!==current} onClick={e=>enter(latest.id,e.currentTarget)}>
          <small>继续上次工作　{date(recent(latest))}</small>
          <strong>{latest.name}　↗</strong></button>:<strong>开始第一次对话</strong>}
        <button className="space-compose" disabled={busy} onClick={e=>create(e.currentTarget)}>＋ 新对话</button>
      </div>
      <div className="space-tabs">
        {["对话","文件","项目记忆"].map(name=><button key={name} aria-pressed={tab===name} onClick={()=>{search("");choose(name)}}>{name}</button>)}
        {tab!=="文件"&&<input aria-label={"搜索项目"+tab} type="search" placeholder={tab==="对话"?"搜索会话名称":"搜索标题、正文或标签"} value={query} onChange={e=>search(e.target.value)}/>}
      </div>
      {tab==="文件"?<ProjectFiles id={project.id}/>:tab==="对话"?<section className="space-sessions">
        {rows.map(s=><div key={s.id}>
          <button className="space-session" disabled={busy&&current!==s.id} onClick={e=>enter(s.id,e.currentTarget)}>
            <span>{s.name}</span><time>{date(recent(s))}</time>
          </button>
          <button disabled={busy} onClick={()=>edit("rename",s)}>重命名</button>
          <button disabled={busy} onClick={()=>edit("delete",s)}>删除</button>
        </div>)}
        {!rows.length&&<EmptyState kind="search" text={query?"没有匹配的会话":"这个项目还没有会话"}/>}
      </section>:<section className="space-notes">
        {error?<EmptyState kind="error" text={error} retry={()=>refresh(v=>v+1)}/>:!visible?.length?
          <EmptyState kind="seed" loading={!notes} text={!notes?"正在读取项目记忆…":query?"没有匹配的记忆":"还没有收录项目记忆"}/>:
          visible.map(n=><details key={n.id}><summary>{n.pinned?"◆ ":""}{n.title}<small>{date(n.updated_at)}</small></summary>
          <p>{n.content}</p><small>{n.tags.map(t=>"#"+t).join("　")}</small></details>)}
      </section>}
    </div>
  </main>
}
