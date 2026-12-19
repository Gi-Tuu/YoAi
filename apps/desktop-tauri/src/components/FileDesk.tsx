import {useEffect,useRef,useState} from "react";
import {fileMime,showReader,usePanelField,type ReadView} from "../lib/panels";
import {ipc} from "../lib/ipc";
import {Markdown} from "./Markdown";
import type {FileEntry} from "../types/ipc";

function Preview({doc,close}:{doc:ReadView;close?:()=>void}){
  const [raw,setRaw]=useState(false);
  const ext=doc.path.split(".").pop()?.toLowerCase()??"";
  const md=["md","markdown"].includes(ext);
  const lang=["tsx","jsx","ts","js","py","json","yaml","html","css","java","rs","sql","sh","cpp","go","xml","toml"].includes(ext)?ext:"";
  const fence="~".repeat((doc.text.match(/~{3,}/g)??[]).reduce((n,s)=>Math.max(n,s.length+1),3));
  return <div className="tool-file-content">
    <div className="tool-file-head">
      <span title={doc.path}>{doc.path}{doc.truncated?" · 部分内容":""}</span>
      {(md||lang)&&<button onClick={()=>setRaw(!raw)}>{raw?"预览":"原文"}</button>}
      {close&&<><button title="独立预览" onClick={()=>showReader(doc)}>↗</button><button title="关闭预览" onClick={close}>×</button></>}
    </div>
    <div className="file-page">{doc.text.includes("\0")?"二进制文件暂不支持文本预览":!raw&&(md||lang)?
      <Markdown local text={md?doc.text:fence+lang+"\n"+doc.text+"\n"+fence}/>:<pre>{doc.text||"空文件"}</pre>}</div>
  </div>;
}

export function Reader(){
  const [doc]=usePanelField<ReadView|null>("reader","document",null);
  return doc?<Preview key={doc.path} doc={doc}/>:null;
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
  const [doc,preview]=usePanelField<ReadView|null>("files","content",null);
  const [,remember]=usePanelField("files","drag",{token:"",root:"",path:""});
  const request=useRef({path:"",pop:false});
  const crumbs=path.split("/").filter(Boolean);
  const list=(p:string)=>void ipc.listFiles(p).catch(e=>report(String(e)));
  useEffect(()=>ipc.onMessage(m=>{
    if(m.type==="file.tree"){
      setBase({root:m.root,label:m.label});
      fill(prev=>({...prev,[m.path]:m.entries}));
    }
    if(m.type==="file.content"&&m.root===base.root&&request.current.path===m.path){
      const next={path:m.path,text:m.content,truncated:m.truncated};
      preview(next);
      if(request.current.pop)showReader(next);
      request.current={path:"",pop:false};
    }
  }),[base.root]);
  useEffect(()=>{
    if(!ready)return;
    if(session!==owner){setOwner(session);go("")}
    else {setOwner(session);list(path)}
  },[ready,session]);
  function go(p:string){
    request.current={path:"",pop:false};preview(null);setPath(p);search("");list(p);
  }
  function rows(dir:string,level:number):React.ReactNode{
    return tree[dir]?.map(item=>{
      const opened=open.includes(item.path);
      if(query&&!item.is_dir&&!item.name.toLowerCase().includes(query.toLowerCase()))return null;
      return <div key={item.path}>
        <button className="tool-entry" data-path={item.path} aria-expanded={item.is_dir?opened:undefined}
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
              request.current={path:item.path,pop:false};
              void ipc.readFile(item.path).catch(e=>report(String(e)));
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
  return <div className="tool-files">
    <div className="tool-pathbar">
      <button title={base.root||"当前文件根目录"} onClick={()=>go("")}>{base.label}</button>
      {crumbs.map((name,i)=><span key={i}> / <button onClick={()=>go(crumbs.slice(0,i+1).join("/"))}>{name}</button></span>)}
      <button title="刷新目录" onClick={()=>{list(path);open.forEach(list)}}>↻</button>
    </div>
    <div className="file-index">
      <input type="search" aria-label="筛选文件" placeholder="筛选已展开目录中的文件" value={query} onChange={e=>search(e.target.value)}/>
      <div className="tool-tree">{tree[path]?.length?rows(path,0):<div className="tool-empty">{tree[path]?"这个目录是空的。":"正在读取目录…"}</div>}</div>
    </div>
    {doc&&<Preview key={doc.path} doc={doc} close={()=>preview(null)}/>}
  </div>;
}
