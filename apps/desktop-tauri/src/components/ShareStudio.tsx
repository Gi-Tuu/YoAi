import {useEffect,useMemo,useRef,useState} from "react";
import {invoke} from "@tauri-apps/api/core";
import {author,bytes,html,layout,markdown,mask,paint,pdfBytes,type Entry,type Format,type Folio,type Page} from "../lib/folio";
import "./shareStudio.css";

function Sheet({folio,page}:{folio:Folio;page:Page}){
  const ref=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const el=ref.current!;
    const obs=new IntersectionObserver(([entry])=>{
      if(entry?.isIntersecting)el.replaceChildren(paint(folio,page));
      else el.replaceChildren();
    },{rootMargin:"400px"});
    obs.observe(el);
    return ()=>{obs.disconnect();el.replaceChildren()};
  },[folio,page]);
  return <div ref={ref} style={{aspectRatio:"1080/"+page.height}} aria-label={`第 ${page.index+1} 页`}/>;
}
const formats={png:"PNG 长图",pdf:"PDF",html:"HTML",md:"Markdown"};
export function ShareStudio({messages,dark,close,only}:{messages:Entry[];only?:number;dark:boolean;close:(saved?:string)=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const [chosen,setChosen]=useState(()=>messages.map((_,i)=>only===undefined||i===only));
  const [format,choose]=useState<Format>("png");
  const [night,theme]=useState(dark);
  const [title,rename]=useState("对话摘录");
  const [hide,redact]=useState(false),[time,stamp]=useState(true);
  const [busy,saving]=useState(false),[error,report]=useState("");
  useEffect(()=>{const el=dialog.current!;el.showModal();el.querySelector(".folio-pick label:has(:checked)")?.scrollIntoView?.({block:"nearest"});return ()=>el.close()},[]);
  const folio=useMemo(()=>({
    dark:night,title:hide?mask(title.trim()||"对话摘录"):title.trim()||"对话摘录",
    rows:messages.filter((_,i)=>chosen[i]).map(m=>({role:m.role,text:hide?mask(m.text):m.text,at:time?m.at:undefined}))
  }),[messages,chosen,night,title,hide,time]);
  const preview=useMemo(()=>{
    try{
      if(!folio.rows.length)return {error:"请勾选要分享的消息"};
      if(format==="html")return {text:html(folio)};
      if(format==="md")return {text:markdown(folio)};
      return {pages:layout(folio,format==="pdf")};
    }catch(e){return {error:String(e)}}
  },[folio,format]);
  async function save(){
    saving(true);report("");
    try{
      const data=preview.text!==undefined?new TextEncoder().encode(preview.text):
        format==="pdf"?await pdfBytes(folio,preview.pages!):await bytes(paint(folio,preview.pages![0]!),"image/png");
      const path=await invoke<string|null>("save_folio",data,{headers:{"x-folio-format":format}});
      if(path)close(path);
    }catch(e){report(String(e))}
    finally{saving(false)}
  }
  const count=folio.rows.length;
  return <dialog className="folio-modal" ref={dialog} aria-label="分享与导出" onCancel={e=>{e.preventDefault();if(!busy)close()}}>
    <header><strong>分享与导出</strong><small>仅保存到本机</small><button disabled={busy} aria-label="关闭" onClick={()=>close()}>×</button></header>
    <div className="folio-main" {...(busy?{inert:""}:{})}>
      <aside>
        <input aria-label="标题" placeholder="对话摘录" maxLength={32} value={title} onChange={e=>rename(e.target.value)}/>
        <div className="folio-count"><b>已选 {count} / {messages.length}</b>
          <button onClick={()=>setChosen(messages.map(()=>count!==messages.length))}>{count===messages.length?"清空":"全选"}</button>
          <button onClick={()=>setChosen(messages.map(m=>m.role==="assistant"))}>只选回答</button></div>
        <div className="folio-pick">{messages.map((m,i)=><label key={i}>
          <input type="checkbox" checked={chosen[i]} onChange={()=>setChosen(old=>old.map((c,j)=>j===i?!c:c))}/>
          <span><b>{author(m)}</b> <small>{time&&m.at}</small><span>{hide?mask(m.text.slice(0,300)):m.text.slice(0,300)}</span></span>
        </label>)}</div>
        <label><input type="checkbox" checked={time} onChange={()=>stamp(!time)}/> 显示消息时间</label>
        <label><input type="checkbox" checked={hide} onChange={()=>redact(!hide)}/> 遮盖常见敏感信息</label>
        <small>{hide?"尝试隐藏邮箱、手机号和常见密钥，请核对预览。":"仅含消息正文，不附带思考、工具日志或附件文件。"}</small>
      </aside>
      <section>
        <div className="folio-skins">{format!=="md"&&[false,true].map(n=><button key={String(n)} aria-pressed={night===n} onClick={()=>theme(n)}>{n?"星际档案":"水墨长卷"}</button>)}
          <small>{format==="pdf"?`图像 PDF · ${preview.pages?.length||0} 页`:format==="md"?"Markdown 原文":"实时预览"}</small></div>
        <div className="folio-preview" key={format}>
          {preview.error?<p>{preview.error}</p>:format==="html"?<iframe sandbox="" title="网页预览" srcDoc={preview.text}/>:format==="md"?<pre>{preview.text}</pre>:preview.pages?.map(p=><Sheet key={p.index} folio={folio} page={p}/>)}
        </div>
      </section>
    </div>
    {error&&<div role="alert">{error}</div>}
    <footer>{(Object.keys(formats) as Format[]).map(k=><button key={k} disabled={busy} aria-pressed={format===k} onClick={()=>{choose(k);report("")}}>{formats[k]}</button>)}
      <button className="folio-save" disabled={busy||!!preview.error} onClick={save}>{busy?"正在保存…":"导出 "+format.toUpperCase()}</button>
    </footer>
  </dialog>
}
