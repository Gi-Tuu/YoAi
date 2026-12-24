import { EmptyState } from "./EmptyState";
import {useEffect,useRef,useState} from "react";
import {fileMime,showReader,usePanelField,type ReadView} from "../lib/panels";
import {ipc} from "../lib/ipc";
import {Markdown} from "./Markdown";
import type {FileEntry} from "../types/ipc";

export function Preview({doc,close,standalone=true}:{doc:ReadView;close?:()=>void;standalone?:boolean}){
  const [raw,setRaw]=useState(false);
  const [size,scale]=useState(14);
  const [wrap,setWrap]=useState(true);
  const [copied,copy]=useState("");
  useEffect(()=>{
    if(!copied)return;
    const timer=window.setTimeout(()=>copy(""),1800);
    return ()=>clearTimeout(timer);
  },[copied]);
  const page=useRef<HTMLDivElement>(null);
  const progress=useRef<HTMLDivElement>(null);
  const binary=doc.text.includes("\0");
  useEffect(()=>{
    const el=page.current;
    if(!el)return;
    const measure=()=>{
      const max=el.scrollHeight-el.clientHeight;
      if(progress.current)progress.current.style.transform="scaleX("+(max>0?el.scrollTop/max:0)+")";
    };
    measure();
    const watcher=typeof ResizeObserver==="undefined"?null:new ResizeObserver(measure);
    watcher?.observe(el);
    if(el.firstElementChild)watcher?.observe(el.firstElementChild);
    el.addEventListener("scroll",measure);
    return ()=>{watcher?.disconnect();el.removeEventListener("scroll",measure)};
  },[size,wrap,raw,doc.text]);
  const ext=doc.path.split("/").pop()?.match(/\.([^.]+)$/)?.[1]?.toLowerCase()??"";
  const md=["md","markdown"].includes(ext);
  const lang=["tsx","jsx","ts","js","py","json","yaml","html","css","java","rs","sql","sh","cpp","go","xml","toml"].includes(ext)?ext:"";
  const fence="~".repeat((doc.text.match(/~{3,}/g)??[]).reduce((n,s)=>Math.max(n,s.length+1),3));
  return <div className="tool-file-content">
    <div className="tool-file-head">
      <span title={doc.path}>{doc.path}{doc.truncated?" · 部分内容":""}</span>
      {(md||lang)&&<button onClick={()=>setRaw(!raw)}>{raw?"预览":"原文"}</button>}
      {close&&<>{standalone&&<button title="独立预览" onClick={()=>showReader(doc)}>↗</button>}<button title="关闭预览" onClick={close}>×</button></>}
    </div>
    <div className="file-progress" ref={progress}/>
    <div className="file-page" ref={page} data-wrap={wrap} style={{fontSize:size}}>{binary?"二进制文件暂不支持文本预览":!raw&&(md||lang)?
      <Markdown local text={md?doc.text:fence+lang+"\n"+doc.text+"\n"+fence}/>:<pre>{doc.text||"空文件"}</pre>}</div>
    {!binary&&<div className="file-read-controls">
      <span>{ext.toUpperCase().slice(0,9)||"文本"} · {doc.text?doc.text.split("\n").length:0} 行</span>
      <button title="减小字号" disabled={size<=11} onClick={()=>scale(size-1)}>A−</button>
      <button title="增大字号" disabled={size>=24} onClick={()=>scale(size+1)}>A＋</button>
      {(!md||raw)&&<button aria-pressed={wrap} title="自动换行" onClick={()=>setWrap(!wrap)}>换行</button>}
      <button title="复制已载入的文件内容" onClick={()=>void navigator.clipboard.writeText(doc.text)
        .then(()=>copy("已复制")).catch(()=>copy("复制失败"))}>{copied||"复制"}</button>
    </div>}
  </div>;
}

export function Reader(){
  const [doc]=usePanelField<ReadView|null>("reader","document",null);
  return doc?<Preview key={doc.path} doc={doc}/>:<p className="reader-empty">在「查看文件」中选择文件，即可在这里预览。</p>;
}

function glyph(name:string){
  if(/\.(tsx?|jsx?|py|rs|java|go|cpp|css|html)$/i.test(name))return "‹›";
  if(/\.(json|toml|ya?ml)$/i.test(name))return "{}";
  if(/\.(csv|xlsx?)$/i.test(name))return "⊞";
  if(/\.(png|jpg|svg|webp)$/i.test(name))return "◩";
  return "▤";
}

export function FileDesk({ready,report,session}:{session:string;ready:boolean;report:(msg:string)=>void}){
  const [base,setBase]=useState({root:"",label:"工作区"});
  const [owner,setOwner]=usePanelField("files","owner","");
  const [path,setPath]=usePanelField("files","path","");
  const [tree,fill]=useState<Record<string,FileEntry[]>>({});
  const [open,expand]=useState<string[]>([]);
  const [query,search]=useState("");
  const [reading,loading]=useState("");
  const [error,fail]=useState("");
  const [focus,zen]=useState(false);
  const [doc,preview]=usePanelField<ReadView|null>("files","content",null);
  const [,stagePreview]=usePanelField<ReadView|null>("reader","document",null);
  const [,remember]=usePanelField("files","drag",{token:"",root:"",path:""});
  const request=useRef({path:"",pop:false});
  const crumbs=path.split("/").filter(Boolean);
  const list=(p:string)=>{
    fail("");
    void ipc.listFiles(p).catch(e=>fail(String(e)));
  };
  useEffect(()=>ipc.onMessage(m=>{
    if(m.type==="error"&&m.stage==="file"&&!m.ticket){
      loading("");fail(m.message);request.current={path:"",pop:false};
    }
    if(m.type==="file.tree"){
      setBase({root:m.root,label:m.label});
      fill(prev=>({...prev,[m.path]:m.entries}));
    }
    if(m.type==="file.content"&&m.root===base.root&&request.current.path===m.path){
      const next={path:m.path,text:m.content,truncated:m.truncated};
      loading("");fail("");preview(next);
      if(request.current.pop)showReader(next);
      else stagePreview(next);
      request.current={path:"",pop:false};
    }
  }),[base.root]);
  useEffect(()=>{
    if(!ready)return;
    if(session!==owner){setOwner(session);go("")}
    else {setOwner(session);list(path)}
  },[ready,session]);
  function go(p:string){
    request.current={path:"",pop:false};loading("");zen(false);expand([]);preview(null);setPath(p);search("");list(p);
  }
  const matches=(item:FileEntry)=>item.name.toLowerCase().includes(query.trim().toLowerCase());
  function count(dir:string):number{
    return tree[dir]?.reduce((n,item)=>n+(item.is_dir?(open.includes(item.path)?count(item.path):0):Number(matches(item))),0)??0;
  }
  function rows(dir:string,level:number):React.ReactNode{
    return tree[dir]?.map(item=>{
      const opened=open.includes(item.path);
      if(query&&!item.is_dir&&!matches(item))return null;
      return <div key={item.path}>
        <button className="tool-entry" data-path={item.path} aria-current={doc?.path===item.path} aria-expanded={item.is_dir?opened:undefined}
          title={item.is_dir?"单击展开，双击进入目录":"双击独立预览 · 拖到输入框添加附件"}
          style={{paddingLeft:8+level*14}} draggable={!item.is_dir}
          onDragStart={e=>{
            const token=crypto.randomUUID();
            remember({token,path:item.path,root:base.root});
            e.dataTransfer.effectAllowed="copy";
            e.dataTransfer.setData(fileMime,token);
          }}
          onClick={()=>{
            if(item.is_dir){
              expand(old=>opened?old.filter(x=>x!==item.path):[...old,item.path]);
              if(!opened)list(item.path);
            }else{
              loading(item.path);fail("");request.current={path:item.path,pop:false};
              void ipc.readFile(item.path).catch(e=>{
                if(request.current.path===item.path){loading("");fail(String(e));report(String(e))}
              });
            }
          }}
          onDoubleClick={()=>{
            if(item.is_dir)go(item.path);
            else if(doc?.path===item.path)showReader(doc);
            else request.current.pop=true;
          }}>
          <span className="tool-entry-icon">{item.is_dir?opened?"▾":"▸":glyph(item.name)}</span>{item.name}
        </button>
        {opened&&rows(item.path,level+1)}
      </div>
    });
  }
  const total=query?count(path):0;
  return <div className="tool-files" data-focus={focus&&!!doc}>
    <div className="tool-pathbar">
      <button title={base.root||"当前文件根目录"} onClick={()=>go("")}>{base.label}</button>
      <div className="file-crumbs">{crumbs.map((name,i)=><span key={i}> / <button onClick={()=>go(crumbs.slice(0,i+1).join("/"))}>{name}</button></span>)}</div>
      {reading&&<button title="取消预览" onClick={()=>{request.current={path:"",pop:false};loading("")}}>取消</button>}
      {doc&&!reading&&<button className="file-focus" aria-pressed={focus} onClick={()=>zen(!focus)}>{focus?"目录":"专注"}</button>}
      <button title="刷新目录" onClick={()=>{list(path);open.forEach(list)}}>↻</button>
    </div>
    <div className="file-index">
      <input type="search" aria-label="筛选文件" placeholder="筛选已展开目录中的文件" value={query} onChange={e=>search(e.target.value)}/>
      {query&&<small className="file-count">{total?total+" 个匹配文件":"没有匹配的文件"}</small>}
      <div className="tool-tree">{error&&!tree[path]?<EmptyState kind="error" text="读取目录失败" retry={()=>list(path)}/>:tree[path]?.length?rows(path,0):<EmptyState kind="file" loading={!tree[path]} text={tree[path]?"这个目录是空的。":"正在读取目录…"}/>}</div>
    </div>
    {error&&<div className="file-alert" role="alert">{error}<button aria-label="关闭文件提示" onClick={()=>fail("")}>×</button></div>}
    {reading?<div className="tool-file-content"><EmptyState loading kind="file" text={"正在读取 "+reading}/></div>:
      doc&&<Preview key={doc.path} doc={doc} close={()=>{preview(null);zen(false)}}/>}
  </div>;
}
