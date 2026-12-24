import { EmptyState } from "./EmptyState";
import {useEffect,useLayoutEffect,useMemo,useRef,useState} from "react";
import {createPortal} from "react-dom";
import {destinations,isWorkspace,type Destination} from "../lib/sidebar";
import {ipc} from "../lib/ipc";
import type {SnapshotMsg,SearchResults} from "../types/ipc";
import "./palette.css";

const categories=["全部","对话","项目","文件","记忆","工作区","设置","指令"] as const;
type Category=typeof categories[number];
export type Action=
  | {kind:"chat";sid:string;idx?:number;query?:string}
  | {kind:"page";id:Destination}
  | {kind:"goal";id:string}
  | {kind:"tool";id:string}
  | {kind:"file";path:string}
  | {kind:"theme"|"new"}
  | {kind:"project";id:string};
type Item={type:Category;title:string;note:string;action:Action};
const shortcuts:Item[]=[
  {type:"指令",title:"新建会话",note:"开始新聊天",action:{kind:"new"}},
  {type:"指令",title:"切换主题",note:"水墨 / 星海",action:{kind:"theme"}},
  ...[["terminal","终端"],["browser","浏览器"],["files","文件管理"]].map(([id,name]):Item=>({
    type:"指令",title:"打开"+name,note:"工作区工具",action:{kind:"tool",id:id!}
  })),
];
function excerpt(text:string,q:string){
  const i=q?text.toLowerCase().indexOf(q):-1;
  if(i<0)return text.slice(0,148);
  const a=Math.max(0,i-32),b=i+q.length+76;
  return <>{a>0&&"…"}{text.slice(a,i)}<mark>{text.slice(i,i+q.length)}</mark>{text.slice(i+q.length,b)}{b<text.length&&"…"}</>;
}
export function Palette({snap,busy,compact,close,choose,motion}:{
  snap:SnapshotMsg|null;busy:boolean;compact:boolean;motion:boolean;close:()=>void;choose:(action:Action)=>void;
}){
  const [value,set]=useState("");
  const [tab,select]=useState<Category>("全部");
  const [index,point]=useState(0);
  const [project,limit]=useState("");
  const [answer,accept]=useState<SearchResults|null>(null);
  const [detail,inspect]=useState<Item|null>(null);
  const [file,read]=useState("");
  const [content,preview]=useState("");
  useEffect(()=>{
    if(!file)return;
    let live=true;
    const off=ipc.onMessage(m=>{
      if(m.type==="file.content"&&m.path===file)preview((m.content||"空文件")+(m.truncated?"\n… 仅显示部分内容":""));
      if(m.type==="error"&&m.stage==="file")preview(m.message);
    });
    void ipc.readFile(file).catch(e=>{if(live)preview(String(e))});
    return ()=>{live=false;off()};
  },[file]);
  const [pending,wait]=useState(false);
  const [error,fail]=useState("");
  const input=useRef<HTMLInputElement>(null),list=useRef<HTMLDivElement>(null);
  const commands=value.trimStart().startsWith(">");
  const type=commands?"指令":tab;
  const q=value.trim().replace(/^>/,"").trim().toLowerCase();
  const scope=type==="文件"?"files":type==="对话"?"messages":type==="全部"?"all":"";
  const sid=snap?.current_id;
  useLayoutEffect(()=>{
    const old=document.activeElement;
    input.current?.focus();
    return ()=>{if(old instanceof HTMLElement&&old.isConnected)old.focus({preventScroll:true})};
  },[]);
  useEffect(()=>{
    accept(null);fail("");wait(false);
    if(!q||!scope||!sid)return;
    const ticket=crypto.randomUUID();
    wait(true);
    let sent=false;
    const off=ipc.onMessage(m=>{
      if(m.type==="search.results"&&m.ticket===ticket){sent=false;accept(m);wait(false)}
    });
    let live=true;
    const timer=setTimeout(()=>{
      sent=true;
      void ipc.send({v:1,type:"search.local",scope,query:q,ticket}).catch(()=>{
        if(live){wait(false);fail("本地搜索暂时不可用")}
      });
    },190);
    return ()=>{
      live=false;clearTimeout(timer);off();
      if(sent)void ipc.send({v:1,type:"search.local",scope,query:"",ticket}).catch(()=>{});
    };
  },[q,scope,sid]);
  const items=useMemo(()=>{
    const result:Item[]=[];
    const add=(item:Item)=>{if(type==="全部"||type===item.type)result.push(item)};
    const matches=(s:string)=>s.toLowerCase().includes(q);
    const sessions=snap?.sessions??[];
    const names=new Map(sessions.map(s=>[s.id,s.name]));
    const projects=new Map(snap?.projects?.map(p=>[p.id,p.name]));
    if(type==="指令")shortcuts.filter(i=>matches(i.title+i.note)).forEach(add);
    for(const s of sessions){
      if(project&&project!==s.project_id)continue;
      const label=projects.get(s.project_id??"")??"会话";
      if(matches(s.name+" "+label))add({type:"对话",title:s.name,note:label,action:{kind:"chat",sid:s.id}});
      if(!q&&!project&&type==="全部"&&result.length>=10)break;
    }
    for(const p of snap?.projects??[])if(matches(p.name+" "+p.path))
      add({type:"项目",title:p.name,note:p.path,action:{kind:"project",id:p.id}});
    if(q&&(type==="全部"||type==="对话")){
      const hits=[...(snap?.history??[])].reverse().filter(h=>h.idx!=null&&matches(h.text))
        .slice(0,60).map(h=>({sid:sid!,idx:h.idx!,role:h.role,text:h.text}));
      for(const hit of [...hits,...(answer?.hits??[])]){
        if((!names.has(hit.sid)&&hit.sid!==sid)||project&&!sessions.some(s=>s.id===hit.sid&&s.project_id===project))continue;
        add({type:"对话",title:names.get(hit.sid)??"当前会话",note:(hit.role==="user"?"我":"YoAi")+" · "+hit.text,
          action:{kind:"chat",sid:hit.sid,idx:hit.idx,query:q}});
      }
    }
    for(const path of answer?.files??[])add({type:"文件",title:path.split("/").pop()!,note:path,action:{kind:"file",path}});
    for(const [key,text] of Object.entries(snap?.facts??{}))if(matches(key+" "+text))
      add({type:"记忆",title:key,note:text,action:{kind:"tool",id:"facts"}});
    for(const g of snap?.goals??[])if(matches(g.title))
      add({type:"记忆",title:g.title,note:"长期目标",action:{kind:"goal",id:g.id}});
    if(type==="全部"&&!q)shortcuts.forEach(add);
    for(const d of destinations){
      const title=d.label, note="hint" in d?d.hint:"设置";
      if(matches((type==="指令"?"打开":"")+title+" "+note))add({type:type==="指令"?"指令":isWorkspace(d.id)?"工作区":"设置",title:(type==="指令"?"打开":"")+title,note,action:{kind:"page",id:d.id}});
    }
    return result;
  },[type,snap,q,answer,project,sid,commands]);
  const active=Math.min(index,items.length-1);
  useLayoutEffect(()=>{if(list.current)list.current.scrollTop=0},[type,q,project]);
  useLayoutEffect(()=>{list.current?.children[active]?.scrollIntoView?.({block:"nearest"})},[active]);
  function filter(next:Category){
    read("");inspect(null);select(next);point(0);limit("");if(commands)set(value.trimStart().slice(1));input.current?.focus();
  }
  const blocked=(a:Action)=>busy&&(a.kind==="new"||a.kind==="chat"&&a.sid!==sid);
  function run(item?:Item){
    if(!item||blocked(item.action))return;
    const a=item.action;
    if(a.kind==="project"){filter("对话");limit(a.id);set("");return}
    if(a.kind==="file"){
      preview("");read(a.path);return;
    }
    if(compact&&item.type==="记忆"){inspect(item);return}
    choose(a);
  }
  const info=project?snap?.projects?.find(p=>p.id===project)?.name:"";
  return createPortal(<div className="finder-veil" data-small={compact} data-motion={motion}
    onMouseDown={e=>{if(e.target===e.currentTarget)close()}}>
    <section className="finder" role="dialog" aria-modal="true" aria-label="全局搜索"
      onKeyDown={e=>{
        if(e.nativeEvent.isComposing)return;
        if(e.key==="Escape"){e.stopPropagation();e.preventDefault();if(file||detail){read("");inspect(null);input.current?.focus()}else close();return}
        if(file||detail){if(e.key==="Tab"){e.preventDefault();input.current?.focus()}return}
        if(e.key==="ArrowDown"||e.key==="ArrowUp"){
          e.preventDefault();if(items.length)point((active+items.length+(e.key==="ArrowDown"?1:-1))%items.length);
        }
        if(e.key==="Tab"){
          e.preventDefault();filter(categories[(categories.indexOf(type)+(e.shiftKey?-1:1)+categories.length)%categories.length]!);
        }
      }}>
      <div className="finder-field">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>
        <input ref={input} role="combobox" aria-label="全局搜索" aria-controls="finder-list" aria-expanded="true"
          aria-activedescendant={active>=0?"hit-"+active:undefined} autoComplete="off" maxLength={120}
          placeholder={type==="文件"?"搜索当前工作区的文件名或路径":info?"在 "+info+" 里搜索":"搜索对话、文件、记忆…  输入 > 执行指令"}
          value={value} onChange={e=>{read("");inspect(null);set(e.target.value);point(0)}}
          onKeyDown={e=>{if(!detail&&!file&&e.key==="Enter"&&!e.nativeEvent.isComposing){e.preventDefault();run(items[active])}}}/>
        <button onClick={close} aria-label="关闭搜索">Esc</button>
      </div>
      <div className="finder-tabs">{categories.map(c=><button key={c} aria-pressed={type===c} onClick={()=>filter(c)}>{c}</button>)}</div>
      {info&&<button className="finder-project" onClick={()=>limit("")}>{info} ×</button>}
      {file&&<div className="finder-file"><button onClick={()=>{read("");input.current?.focus()}}>← {file}</button><pre>{content||"正在读取…"}</pre></div>}
      {detail&&<div className="finder-file"><button onClick={()=>{inspect(null);input.current?.focus()}}>← {detail.title}</button>
        <pre>{detail.note}</pre><button onClick={()=>choose(detail.action)}>在主窗口打开 ↗</button></div>}
      <div hidden={!!file||!!detail} className="finder-results" ref={list} role="listbox" id="finder-list">
        {items.map((item,i)=><button key={i} id={"hit-"+i} role="option" aria-selected={i===active}
          aria-disabled={blocked(item.action)} onClick={()=>run(item)} onMouseDown={e=>e.preventDefault()}
          onPointerMove={e=>{if(e.pointerType==="mouse"&&(e.movementX||e.movementY))point(i)}}>
          <small>{item.type}</small><span><b>{excerpt(item.title,q)}</b>
            <em>{blocked(item.action)?"任务结束后可切换会话":excerpt(item.note,q)}</em></span>
          <i>{i===active?"↵":""}</i>
        </button>)}
        {!items.length&&<EmptyState kind={error?"error":"search"} loading={pending} text={pending?"检索中…":type==="文件"&&!q?"输入文件名或路径":error||"没有匹配的结果"}/>}
      </div>
      <footer><span role="status">{detail?"记忆":file?"文本预览":pending?"正在搜索…":error||(answer?.partial?"部分结果 · 可缩小范围":items.length+" 项")}</span>
        <span>{file||detail?"Esc 返回":"↑ ↓ 选择　Tab 分类　↵ 打开"}</span></footer>
    </section>
  </div>,document.body);
}

export function focusMessage(log:HTMLElement,target:HTMLElement,q:string,motion:boolean){
  const body=target.querySelector(".user-msg,.final-answer,.md-body")??target;
  const walker=document.createTreeWalker(body,NodeFilter.SHOW_TEXT);
  let match:Range|undefined;
  for(let n=walker.nextNode();n&&q;n=walker.nextNode()){
    const text=n.textContent??"";
    const i=text.toLowerCase().indexOf(q);
    if(i<0||i+q.length>text.length)continue;
    match=document.createRange();
    match.setStart(n,i);match.setEnd(n,i+q.length);break;
  }
  const r=match?.getBoundingClientRect?.()??target.getBoundingClientRect();
  log.scrollTop+=r.top-log.getBoundingClientRect().top-log.clientHeight*.34;
  const reduce=window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
  if(motion&&!reduce)target.animate?.([{backgroundColor:"var(--accent-soft)"},{backgroundColor:"transparent"}],1600);
  if(match&&typeof Highlight!=="undefined"&&CSS.highlights){
    const ink=new Highlight(match);
    CSS.highlights.set("finder-match",ink);
    setTimeout(()=>{if(CSS.highlights.get("finder-match")===ink)CSS.highlights.delete("finder-match")},4200);
  }
}
