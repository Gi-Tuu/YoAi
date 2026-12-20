import {useEffect,useRef,useState} from "react";
import type {KnowledgeEntry as Entry,KnowledgeStateMsg as State,KnowledgeVersion} from "../types/ipc";
import {ipc} from "../lib/ipc";
import {originOf} from "./memoryFlight";
import {normalized,reviewGroups,suggestions} from "./memoryMatching";
import "./memoryReview.css";

export type Review={kind:"纠正"|"合并"|"冲突"|"历史"|"待整理";items:Entry[]};
const label=(data:State,e:Entry)=>e.scope==="global"?"个人":data.projects.find(p=>p.id===e.scope)?.name??e.scope;

function converge(root:HTMLElement,dark:boolean){
  const target=root.querySelector(".rev-destination")?.getBoundingClientRect()??root.getBoundingClientRect();
  const endX=target.left+target.width/2,endY=Math.min(innerHeight-104,target.top+target.height/2);
  const sources=Array.from(root.querySelectorAll(".rev-original:not([data-off=true])")).slice(0,12);
  const layer=document.createElement("div");
  layer.className="rev-particles";root.appendChild(layer);
  sources.forEach((el,i)=>{
    const r=el.getBoundingClientRect(),dx=r.left+r.width/2-endX,dy=Math.max(70,r.top+r.height/2)-endY;
    for(let j=0;j<15;j++){
      const p=document.createElement("i");layer.append(p);
      p.style.background=dark?(j%3?"#ffe0ac":"#ffb77b"):"#173b33";
      if(dark)p.style.boxShadow="0 0 9px #ffa454";
      p.animate(Array.from({length:58},(_,k)=>{
        const t=k/57,u=1-t,angle=t*t*6.8;
        const x=dark?(dx*Math.cos(angle)-dy*.53*Math.sin(angle))*u:dx*u*u+Math.sin(t*6+i)*34*t*u*4;
        const y=dark?(dy*Math.cos(angle)+dx*.67*Math.sin(angle))*u:dy*(1-t*t);
        const scatter=Math.sin(j*11)*u*14;
        return {transform:"translate("+(endX+x+scatter)+"px,"+(endY+y+Math.cos(j*5)*u*13)+"px) scale("+
          (j===0?1.55:j*.06+.14)+")",opacity:Math.min(t*9,1,u*12)};
      }),{duration:850,delay:j*11,fill:"both"});
    }
  });
  const pulse=document.createElement("b");layer.append(pulse);
  pulse.style.left=endX+"px";pulse.style.top=endY+"px";
  pulse.animate([{transform:"scale(.1)",opacity:0},{opacity:1,offset:.23},{transform:"scale(6)",opacity:0}],{duration:490,delay:790,fill:"both"});
}

export function MemoryReview({data,initial,close,dark,motion,done,inbox,chat,openSession}:{
  data:State;initial:Review;close:()=>void;dark:boolean;motion:boolean;done:(id:string)=>void;
  inbox?:()=>void;chat?:string;openSession?:(id:string)=>void
}){
  const [review,show]=useState(initial);
  const {kind,items}=review;
  const [picked,pick]=useState(chat?items.slice(0,1):items);
  const first=picked[0];
  const [body,write]=useState(chat?chat.replace(/^(不对|你记错了|记错了|纠正记忆|更正记忆)[，,：:！!。\s]*/,"").split(/(?:其实|我自己还是|应该改成|应该是)/).pop()??"":first?.content??"");
  const [title,name]=useState(first?.title??"");
  const [overrides,override]=useState<Record<string,boolean>>({});
  const links=first?.fact_keys??[];
  const personal=first?.scope==="global"?(data.personal??[]):[];
  const visibleFacts=personal.filter(f=>links.includes(f.key)||!data.entries.some(e=>e.id!==first?.id&&e.fact_keys?.includes(f.key)));
  const related=visibleFacts.filter(f=>links.includes(f.key)||normalized(f.key)===normalized(first?.title??"")||
    (!!normalized(f.value)&&normalized(f.value)===normalized(first?.content??"")));
  const checked=(key:string)=>overrides[key]??links.includes(key);
  const syncing=visibleFacts.filter(f=>checked(f.key));
  const [reason,why]=useState("理解有误");
  const [conditions,limit]=useState<Record<string,string>>({});
  const [manual,compare]=useState<Entry[]>([]);
  const [version,preview]=useState<KnowledgeVersion>();
  const [error,fail]=useState("");
  const [busy,lock]=useState(false);
  const panel=useRef<HTMLDivElement>(null);
  const release=useRef<()=>void>(()=>{});
  useEffect(()=>()=>release.current(),[]);
  const ids=picked.map(e=>e.id);
  const affected=data.edges.filter(e=>ids.includes(e.source)!==ids.includes(e.target));
  const names=new Set(affected.map(e=>ids.includes(e.source)?e.target:e.source));
  const versions=data.versions?.filter(v=>v.ids.includes(first?.id??""))??[];
  const groups=kind==="待整理"?reviewGroups(data):null;
  const audits=groups?data.entries.filter(e=>e.scope==="global"&&data.personal?.some(f=>
    e.fact_keys?.includes(f.key)?e.content!==f.value:!e.fact_keys?.length&&
      (normalized(e.title)===normalized(f.key)||!!normalized(f.value)&&normalized(e.content)===normalized(f.value)))):[];
  function choose(next:Entry[]){
    pick(next);name(next[0]?.title??"");write(next.map(e=>e.content).join("\n"));fail("");
  }
  function submit(action:string,targets=picked){
    if(busy||!targets.length)return;
    lock(true);fail("");
    const target=targets[0]!;
    const keys=action==="undo"?Object.keys(version?.fact_restore??{}):action==="correct"?syncing.map(f=>f.key):[];
    const facts=Object.fromEntries(keys.map(key=>[key,personal.find(f=>f.key===key)?.stamp??""]));
    const timer=window.setTimeout(()=>reject("未收到保存回执，请刷新后核对。"),12000);
    function reject(text:string){release.current();lock(false);fail(text)}
    const off=ipc.onMessage(m=>{
      if(m.type==="error"&&m.stage==="knowledge")reject(m.message);
      if(m.type!=="knowledge.ack"||m.command!=="knowledge.revise"||m.id!==target.id)return;
      if(!m.ok){reject(m.message??"未保存");return}
      release.current();
      const el=panel.current;
      if(!el||!motion||!el.animate||window.matchMedia?.("(prefers-reduced-motion: reduce)").matches){
        done(target.id);return;
      }
      el.dataset.success=action;
      if(keys.length){el.dataset.linked="true";el.querySelector(".rev-twins")?.scrollIntoView?.({block:"nearest"})}
      if(action==="merge")converge(el,dark);
      const delay=setTimeout(()=>done(target.id),action==="merge"?1280:keys.length?980:560);
      release.current=()=>clearTimeout(delay);
    });
    release.current=()=>{off();clearTimeout(timer)};
    void ipc.send({v:1,type:"knowledge.revise",ids:targets.map(e=>e.id),scope:data.scope,action,
      stamps:Object.fromEntries(targets.map(e=>[e.id,e.stamp??""])),reason,title,content:body,
      version:version?.id,conditions,facts}).catch(e=>reject(String(e)));
  }
  function factRow(f:NonNullable<State["personal"]>[number]){
    return <div className="rev-fact" key={f.key}>
      <label><input type="checkbox" checked={checked(f.key)}
        onChange={e=>override({...overrides,[f.key]:e.target.checked})}/>
        {f.key} · {links.includes(f.key)?"已关联":"待核对"}</label>
      <p>{f.value}{checked(f.key)&&body!==f.value&&<b> → {body}</b>}</p>
      {body!==f.value&&<button type="button" onClick={()=>{write(f.value);override({...overrides,[f.key]:true})}}>采用事实值</button>}
    </div>
  }
  return <div className={"rev-shade"+(chat?" chat-fix":"")} data-dark={dark}>
    <div ref={panel} className="rev-paper" role="dialog" aria-label={chat?"对话纠正":kind+"记忆"}>
      <header><div><small>{chat?"对话中发现纠正意图 · 尚未发送":first?label(data,first):"仅给出建议 · 确认后才会修改"}</small>
        <h3>{kind}{kind==="待整理"?"":kind==="历史"?"版本":"记忆"}</h3></div>
        <button disabled={busy} onClick={close} aria-label="关闭整理">×</button></header>
      <div className="rev-body"><fieldset disabled={busy}>
      {groups&&<>
        {!!data.candidates?.length&&<button onClick={inbox}>待确认 · {data.candidates.length} 条　›</button>}
        {!!audits.length&&<section><h4>双库待核对 · {audits.length} 条</h4>
          {audits.map(e=><button className="rev-row" key={e.id} onClick={()=>{
            show({kind:"纠正",items:[e]});choose([e]);
          }}><small>{e.fact_keys?.length?"关联值不同":"可能对应个人事实"}</small>{e.title}　›</button>)}
        </section>}
        <details><summary>手动选择要比较的记忆</summary>
          <div className="rev-compare">{data.entries.map(e=><label key={e.id}>
            <input type="checkbox" disabled={!!manual.length&&manual[0]?.scope!==e.scope}
              checked={manual.includes(e)} onChange={()=>compare(manual.includes(e)?manual.filter(x=>x!==e):[...manual,e])}/>
            {label(data,e)} · {e.title}</label>)}</div>
          <div className="rev-buttons">{(["合并","冲突"] as const).map(type=><button key={type}
            disabled={manual.length<2||type==="冲突"&&manual.length!==2}
            onClick={()=>{show({kind:type,items:manual});choose(manual)}}>{type==="冲突"?"对照两条":"预览合并"}</button>)}</div>
        </details>
        {(["冲突","合并"] as const).map(type=>{
          const list=type==="冲突"?groups.conflicts:groups.duplicates;
          return <section key={type}><h4>{type==="冲突"?"可能冲突":"疑似重复"} · {list.length} 组</h4>
            {!list.length&&<small>当前范围没有发现需要处理的条目</small>}
            {list.map(group=><button className="rev-row" key={group.map(x=>x.id).join()} onClick={()=>{
              show({kind:type,items:group});choose(group);
            }}><small>{label(data,group[0]!)} · {group.length} 条</small>{group.map(x=>x.title).join("　/　")}　›</button>)}</section>
        })}
      </>}
      {chat&&<p>原话 · {chat}</p>}
      {chat&&items.length>1&&<select aria-label="要纠正的记忆" value={first?.id} onChange={e=>{
        const item=items.find(x=>x.id===e.target.value)!;pick([item]);override({});name(item.title);
      }}>{items.map(e=><option key={e.id} value={e.id}>{label(data,e)} · {e.title}</option>)}</select>}
      <div className="rev-pair">
        {(chat?picked:items).map((e,i)=>{
          const sid=originOf(e.id);
          return <div className="rev-original" key={e.id} data-off={!ids.includes(e.id)}>
            <strong>{kind==="合并"&&<input type="checkbox" aria-label={"选择"+e.title} checked={ids.includes(e.id)}
              onChange={()=>choose(items.filter(x=>x.id===e.id?!ids.includes(e.id):ids.includes(x.id)))}/>}{e.title}</strong>
            <p>{e.content}</p><small>{label(data,e)} · {e.created_at?.slice(0,10)} {e.paused?" · 已暂停":""}</small>
            {sid&&openSession&&<button onClick={()=>openSession(sid)}>来源 ↗</button>}
            {kind==="冲突"&&<><button onClick={()=>submit("keep",[e,items[1-i]!])}>只保留这条</button>
              <input placeholder="适用条件" value={conditions[e.id]??""} onChange={ev=>limit({...conditions,[e.id]:ev.target.value})}/></>}
          </div>
        })}
      </div>
      {kind==="冲突"&&<div className="rev-buttons">
        <small>只保留一条会将另一条归入历史。暂停后，两条都不会作为知识库依据。</small>
        <button onClick={()=>submit("pause")}>暂停两条</button>
        <button disabled={!items.every(e=>conditions[e.id]?.trim())} onClick={()=>submit("separate")}>分情况成立</button>
        <button onClick={()=>{show({kind:"合并",items});choose(items)}}>重新描述</button>
      </div>}
      {kind==="历史"&&<>
        {!versions.length&&<p>还没有可回溯的版本</p>}
        {versions.map((v,i)=><div className="rev-past" key={v.id}><small>{new Date(v.at).toLocaleString()} · {v.reason}</small>
          {v.items.map(e=><p key={e.id}><b>{e.title}</b>　{e.content}</p>)}
          {!i&&<button onClick={()=>preview(v)}>预览恢复</button>}</div>)}
        {version&&<div className="rev-destination">撤销「{version.reason}」，恢复 {version.items.length} 条原始记忆及当时的关联。后续有改动时将阻止覆盖。
          {Object.entries(version.fact_restore??{}).map(([key,value])=><p key={key}>个人事实 · {key}　{personal.find(f=>f.key===key)?.value??"已不存在"} → {value}</p>)}
          <button onClick={()=>submit("undo")}>确认恢复</button></div>}
      </>}
      {(kind==="纠正"||kind==="合并")&&<div className="rev-destination">
        {kind==="纠正"?<div className="rev-buttons">{["理解有误","偏好变化","限定条件"].map(v=><button key={v} aria-pressed={reason===v} onClick={()=>why(v)}>{v}</button>)}</div>
          :<small>合并预览 · {ids.length} 条 → 1 条 · {new Set(picked.flatMap(e=>e.tags)).size} 个标签</small>}
        {kind==="合并"&&<small>保留 {new Set(picked.flatMap(e=>e.origins??[e.id])).size} 个来源 · 自动汇集外部关系，重叠内容请在下方删改。</small>}
        <label>标题<input value={title} onChange={e=>name(e.target.value)}/></label>
        <label>{reason==="限定条件"?"写清适用范围和结论":"生效内容"}<textarea rows={3} value={body} onChange={e=>write(e.target.value)}/></label>
        <small>原内容仅存入历史。{reason==="偏好变化"?"新偏好从确认时生效。":""}</small>
      </div>}
      {kind==="纠正"&&visibleFacts.length>0&&<section className="rev-sync">
        <strong>个人事实 · 同步 {syncing.length} 项</strong>
        <div className="rev-twins" aria-hidden="true"><i/><b/><i/></div>
        <small>勾选的事实将使用上方生效内容。取消勾选仅修改知识库。</small>
        {related.map(factRow)}
        {visibleFacts.length>related.length&&<details><summary>手动关联其他个人事实</summary>
          {visibleFacts.filter(f=>!related.includes(f)).map(factRow)}</details>}
      </section>}
      {kind==="纠正"&&links.some(key=>!personal.some(f=>f.key===key))&&<p>存在缺失或非文本的关联事实，本次不会改写这些值。</p>}
      {names.size>0&&<details><summary>涉及 {names.size} 条关联 · 不改写关联正文</summary>
        {data.entries.filter(e=>names.has(e.id)).map(e=><p key={e.id}>{e.title}</p>)}</details>}
      </fieldset></div>
      {error&&<p role="alert">{error}</p>}
      <footer><button disabled={busy} onClick={close}>{chat?"返回输入框":"关闭"}</button>
        {(kind==="合并"||kind==="纠正")&&<button className="rev-confirm"
          disabled={busy||!title.trim()||!body.trim()||(kind==="纠正"&&title===first?.title&&body===first?.content&&!syncing.some(f=>!links.includes(f.key)||f.value!==body))||(kind==="合并"&&picked.length<2)}
          onClick={()=>submit(kind==="合并"?"merge":"correct",kind==="纠正"?picked.slice(0,1):picked)}>确认{kind}</button>}
      </footer>
    </div>
  </div>
}

export function ChatReview({text,project,close,done,dark,motion}:{
  text:string;project?:string;close:()=>void;done:()=>void;dark:boolean;motion:boolean
}){
  const [data,set]=useState<State>();
  const [error,fail]=useState("");
  useEffect(()=>{
    const timer=setTimeout(()=>fail("未收到记忆库响应"),8000);
    const off=ipc.onMessage(m=>{
      if(m.type==="knowledge.state"&&!m.scope){
        clearTimeout(timer);set(prev=>prev??m);if(m.error)fail(m.error);
      }
    });
    void ipc.getKnowledgeState("").catch(e=>fail(String(e)));
    return ()=>{off();clearTimeout(timer)};
  },[]);
  const rows=suggestions(text,data?.entries.filter(e=>e.scope==="global"||e.scope===project)??[]);
  if(data&&rows.length&&!error)return <MemoryReview data={data} initial={{kind:"纠正",items:rows}}
    chat={text} close={close} done={done} dark={dark} motion={motion}/>;
  return <div className="rev-shade chat-fix" data-dark={dark}><div className="rev-paper"><header>
    <span>{error||(data?"没有匹配的记忆，请修改描述或照常发送。":"正在查找相关记忆…")}</span>
    <button onClick={close}>返回输入框</button></header></div></div>
}
