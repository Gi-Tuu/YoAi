import {DeskScene} from "./DeskMark";
import {useEffect,useRef,useState} from "react";
import {usePanelField} from "../lib/panels";
import {ipc} from "../lib/ipc";

type Tab={id:string;urls:string[];at:number;draft:string;rev:number};
const blank=(id=crypto.randomUUID() as string):Tab=>({id,urls:[],at:-1,draft:"",rev:0});
const title=(url:string)=>url?new URL(url).hostname:"新标签";
const shelf="yoai.browser.bookmarks";
function saved():string[]{
  try{return JSON.parse(localStorage.getItem(shelf)??"[]").filter((v:unknown)=>typeof v==="string"&&safeUrl(v))}
  catch{return []}
}

export function BrowserDesk({report}:{report:(s:string)=>void}){
  const [tabs,put]=usePanelField<Tab[]>("browser","tabs",[blank("first")]);
  const [selected,pick]=usePanelField("browser","active","first");
  const [marks,mark]=useState(saved);
  const [menu,toggle]=useState(false);
  const [busy,wait]=useState<Record<string,number>>({});
  const [closed,keep]=useState<Tab[]>([]);
  const address=useRef<HTMLInputElement>(null);
  const strip=useRef<HTMLDivElement>(null);
  const tab=tabs.find(t=>t.id===selected)??tabs[0]!;
  const url=tab.urls[tab.at]??"";
  useEffect(()=>{
    strip.current?.querySelector("[data-picked=true]")?.scrollIntoView?.({block:"nearest",inline:"nearest"});
  },[tab.id]);
  useEffect(()=>{
    const sync=(e:StorageEvent)=>{if(e.key===shelf)mark(saved())};
    window.addEventListener("storage",sync);
    return ()=>window.removeEventListener("storage",sync);
  },[]);
  function add(t=blank()){
    put([...tabs,t]);pick(t.id);toggle(false);
    if(!t.urls.length)address.current?.focus();
  }
  function update(changes:Partial<Tab>){put(tabs.map(t=>t.id===tab.id?{...t,...changes}:t))}
  function go(raw:string,at?:number){
    const value=raw.trim();
    const next=safeUrl(/^[\w.-]+\.[a-z]{2,}([:/?#]|$)/i.test(value)?"https://"+value:value);
    if(!next){report("请输入有效域名或 HTTP / HTTPS 网址");return}
    const urls=at==null?[...tab.urls.slice(0,tab.at+1),next].slice(-60):tab.urls;
    update({urls,rev:tab.rev+1,at:at??urls.length-1,draft:next});
    report("");toggle(false);wait(old=>({...old,[tab.id]:tab.rev+1}));
  }
  function bookmark(){
    const list=marks.includes(url)?marks.filter(m=>m!==url):[url,...marks];
    try{localStorage.setItem(shelf,JSON.stringify(list));mark(list)}
    catch{report("无法保存收藏")}
  }
  return <div className="tool-browser">
    <div className="web-tabs" ref={strip}>
      {tabs.map(t=><div key={t.id} data-picked={t===tab}>
        <button aria-pressed={tab===t} title={t.urls[t.at]||"新标签"} onClick={()=>{pick(t.id);toggle(false)}}>{title(t.urls[t.at]??"")}</button>
        <button aria-label="关闭标签" onClick={()=>{
          if(t.urls.length)keep(old=>[t,...old].slice(0,8));
          wait(old=>{const next={...old};delete next[t.id];return next});
          const list=tabs.filter(x=>x!==t);
          if(!list.length)list.push(blank());
          if(tab===t)pick(list[Math.max(0,tabs.indexOf(t)-1)]!.id);
          put(list);
        }}>×</button>
      </div>)}
      <button className="desk-new-tab" aria-label="新建标签" onClick={()=>add()}>＋</button>
    </div>
    <div className="tool-urlbar" data-loading={busy[tab.id]===tab.rev}>
      <button title="后退" disabled={tab.at<=0} onClick={()=>go(tab.urls[tab.at-1]!,tab.at-1)}>‹</button>
      <button title="前进" disabled={tab.at>=tab.urls.length-1} onClick={()=>go(tab.urls[tab.at+1]!,tab.at+1)}>›</button>
      <button title="刷新网页" disabled={!url} onClick={()=>go(url,tab.at)}>↻</button>
      <input ref={address} onFocus={e=>e.target.select()} value={tab.draft} onChange={e=>update({draft:e.target.value})} onKeyDown={e=>{if(e.key==="Escape")update({draft:url});if(e.key==="Enter"&&!e.nativeEvent.isComposing)go(tab.draft)}} placeholder="https://…" aria-label="网址"/>
      <button onClick={()=>go(tab.draft)}>打开</button>
      <button title={marks.includes(url)?"取消收藏":"收藏当前网址"} disabled={!url} onClick={bookmark}>{marks.includes(url)?"★":"☆"}</button>
    </div>
    <div className="web-meta">
      <button aria-expanded={menu} onClick={()=>toggle(!menu)}>收藏 · {marks.length}</button>
      {closed.length>0&&<button title={closed[0]?.urls[closed[0].at]} onClick={()=>{add(closed[0]);keep(closed.slice(1))}}>恢复标签</button>}
      <button title="网页无法嵌入时，在系统浏览器打开" disabled={!url} onClick={()=>void ipc.openExternal(url).catch(e=>report(String(e)))}>系统打开</button>
    </div>
    {menu&&<div className="web-marks">{marks.length?marks.map(m=><button key={m} title={m} onClick={()=>go(m)}>{m}</button>):"点击星标收藏当前网址"}</div>}
    {tabs.map(t=>t.urls[t.at]&&<iframe key={t.id+":"+t.rev} hidden={tab!==t}
      src={t.urls[t.at]} title={tab===t?"内置浏览器":title(t.urls[t.at]!)} className="tool-frame"
      onLoad={()=>wait(old=>{
        if(old[t.id]!==t.rev)return old;
        const next={...old};delete next[t.id];return next;
      })} sandbox="allow-scripts allow-same-origin allow-forms allow-popups"/>)}
    {!url&&<div className="desk-start">
      <DeskScene kind="browser"/>
      <strong>浏览网页</strong><small>输入网址，或从收藏中打开</small>
      {!menu&&marks.length>0&&<div className="desk-links">{marks.slice(0,5).map(m=>
        <button key={m} title={m} onClick={()=>go(m)}>{title(m)}</button>)}</div>}
    </div>}
  </div>;
}
function safeUrl(raw: string): string | null {
  try {
    const url = new URL(raw.trim());
    if(url.username||url.password)return null;
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

