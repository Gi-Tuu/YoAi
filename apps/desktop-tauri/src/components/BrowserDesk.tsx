import {useState} from "react";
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
  const [busy,wait]=useState("");
  const tab=tabs.find(t=>t.id===selected)??tabs[0]!;
  const url=tab.urls[tab.at]??"";
  function update(changes:Partial<Tab>){put(tabs.map(t=>t.id===tab.id?{...t,...changes}:t))}
  function go(raw:string,at?:number){
    const next=safeUrl(raw);
    if(!next){report("请输入 http:// 或 https:// 开头的网址");return}
    const urls=at==null?[...tab.urls.slice(0,tab.at+1),next].slice(-60):tab.urls;
    update({urls,rev:tab.rev+1,at:at??urls.length-1,draft:next});
    report("");toggle(false);wait(tab.id);
  }
  function bookmark(){
    const list=marks.includes(url)?marks.filter(m=>m!==url):[url,...marks];
    try{localStorage.setItem(shelf,JSON.stringify(list));mark(list)}
    catch{report("无法保存收藏")}
  }
  return <div className="tool-browser">
    <div className="web-tabs">
      {tabs.map(t=><div key={t.id} data-picked={t===tab}>
        <button title={t.urls[t.at]||"新标签"} onClick={()=>{pick(t.id);toggle(false)}}>{title(t.urls[t.at]??"")}</button>
        <button aria-label="关闭标签" onClick={()=>{
          const list=tabs.filter(x=>x!==t);
          if(!list.length)list.push(blank());
          if(tab===t)pick(list[Math.max(0,tabs.indexOf(t)-1)]!.id);
          put(list);
        }}>×</button>
      </div>)}
      <button aria-label="新建标签" onClick={()=>{const t=blank();put([...tabs,t]);pick(t.id);toggle(false)}}>＋</button>
    </div>
    <div className="tool-urlbar" data-loading={busy===tab.id}>
      <button title="后退" disabled={tab.at<=0} onClick={()=>go(tab.urls[tab.at-1]!,tab.at-1)}>‹</button>
      <button title="前进" disabled={tab.at>=tab.urls.length-1} onClick={()=>go(tab.urls[tab.at+1]!,tab.at+1)}>›</button>
      <input value={tab.draft} onChange={e=>update({draft:e.target.value})} onKeyDown={e=>{if(e.key==="Enter"&&!e.nativeEvent.isComposing)go(tab.draft)}} placeholder="https://…" aria-label="网址"/>
      <button onClick={()=>go(tab.draft)}>打开</button>
      <button title={marks.includes(url)?"取消收藏":"收藏当前网址"} disabled={!url} onClick={bookmark}>{marks.includes(url)?"★":"☆"}</button>
    </div>
    <div className="web-meta">
      <button aria-expanded={menu} onClick={()=>toggle(!menu)}>收藏 · {marks.length}</button>
      <button disabled={!url} onClick={()=>void ipc.openExternal(url).catch(e=>report(String(e)))}>系统打开</button>
    </div>
    {menu&&<div className="web-marks">{marks.length?marks.map(m=><button key={m} title={m} onClick={()=>go(m)}>{m}</button>):"点击星标收藏当前网址"}</div>}
    {tabs.map(t=>t.urls[t.at]&&<iframe key={t.id+":"+t.rev} hidden={tab!==t}
      src={t.urls[t.at]} title={tab===t?"内置浏览器":title(t.urls[t.at]!)} className="tool-frame"
      onLoad={()=>wait(id=>id===t.id?"":id)} sandbox="allow-scripts allow-same-origin allow-forms allow-popups"/>)}
    {!url&&<div className="tool-empty">输入网址开始浏览。无法嵌入的网页可用「系统打开」。</div>}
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

