import {memo,useCallback,useEffect,useLayoutEffect,useRef,useState} from "react";
import type {FileChangeRecord as RecordItem} from "../types/ipc";
import {DiffLines,fileType} from "./diffLines";
import {FilePreviewBox} from "./FileRenderPreview";
import {previewKindOf} from "../lib/previewFile";
import {useStickyHeaderClip} from "../lib/useStickyHeaderClip";
import "./inlineChanges.css";

type Actions={download:(r:RecordItem)=>void;revert?:(id:string)=>void};
const Diff=memo(DiffLines);
function Card({r,auto,motion,download,revert,manual,onToggle}:Actions&{
  r:RecordItem;auto:boolean;motion:boolean;manual?:boolean;onToggle:(open:boolean)=>void
}){
  const open=manual??auto;
  const [mounted,mount]=useState(open);
  const [split,compare]=useState(false);
  const [context,expand]=useState(false);
  const [limit,setLimit]=useState(160);
  const [copied,setCopied]=useState("");
  const scroll=useRef<HTMLDivElement>(null);
  const headRef=useRef<HTMLDivElement>(null);
  const code=r.diff??[];
  const type=fileType(r.path);
  const file=r.path.split(/[\\/]/).pop()||r.path;
  const created=r.action==="create";
  const canPreview=previewKindOf(r.path)!=="none";
  const [showPreview,setShowPreview]=useState(canPreview&&created&&(previewKindOf(r.path)==="html"||previewKindOf(r.path)==="svg"));
  useStickyHeaderClip(headRef,scroll,open&&!showPreview);
  useLayoutEffect(()=>{
    if(open){mount(true);return}
    if(!mounted)return;
    const timer=setTimeout(()=>mount(false),motion?340:0);
    return ()=>clearTimeout(timer);
  },[open,motion,mounted]);
  useEffect(()=>{
    if(!copied)return;
    const timer=setTimeout(()=>setCopied(""),1400);
    return ()=>clearTimeout(timer);
  },[copied]);
  async function copy(){
    try{
      const content=created&&r.after!=null?r.after:code.map(op=>
        (op.kind==="add"?"+":op.kind==="remove"?"-":" ")+op.text).join("\n");
      await navigator.clipboard.writeText(content);setCopied("已复制");
    }catch{setCopied("复制失败")}
  }
  function inspect(){
    if(open&&manual===undefined)onToggle(true);
  }
  function togglePreview(e:{stopPropagation:()=>void}){
    e.stopPropagation();
    const next=!showPreview;
    setShowPreview(next);
    if(next&&!open)onToggle(true);
  }
  const onMore=useCallback(()=>setLimit(n=>n+200),[]);
  const onExpand=useCallback(()=>{
    expand(true);
    requestAnimationFrame(()=>{
      const box=scroll.current,change=box?.querySelector<HTMLElement>('[data-kind=add],[data-kind=remove]');
      if(box&&change)box.scrollTop=Math.max(0,change.offsetTop-90);
    });
  },[]);
  return <section className="ink-change" data-open={open} data-auto={auto&&manual===undefined}>
    <div className="ink-top" ref={headRef}>
      <div className="ink-top-row">
        <button className="ink-toggle" onClick={()=>onToggle(!open)} aria-expanded={open} title={r.path}>
          <span className="ink-icon" style={{color:type.color}} aria-hidden="true">{type.badge}</span>
          <span className="ink-path"><span>{r.path.slice(0,-file.length)}</span><b>{file}</b></span>
          {created&&<small className="ink-new-tag">新建</small>}
          <span className="ink-plus">+{r.added}</span><span className="ink-minus">−{r.removed}</span>
        </button>
        <div className="ink-quick">
          {canPreview&&<button className="ink-qbtn ink-preview-q" aria-pressed={showPreview&&open} title="渲染预览文件实际效果" onClick={togglePreview}>{showPreview&&open?"代码":"预览"}</button>}
          {open&&code.length>0&&!created&&<button className="ink-qbtn" aria-pressed={split} title="左右对照" onClick={()=>compare(!split)}>{split?"合并查看":"左右对照"}</button>}
          {open&&(!!code.length||r.after!=null)&&<button className="ink-qbtn" title="复制内容" onClick={()=>void copy()}>{copied||"复制"}</button>}
          {open&&created&&<button className="ink-qbtn" title="下载文件" disabled={r.after==null} onClick={()=>download(r)}>下载</button>}
          {open&&revert&&<button className="ink-qbtn" title="撤销这次改动" onClick={()=>revert(r.id)}>撤销</button>}
          <button className="ink-chevron" onClick={()=>onToggle(!open)} aria-label={open?"收起":"展开"} aria-expanded={open}>
            <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="m3 6 5 5 5-5" fill="none" stroke="currentColor" strokeWidth="1.6"/></svg>
          </button>
        </div>
      </div>
      {open&&(auto&&manual===undefined||manual)&&<div className="ink-top-meta">
        {auto&&manual===undefined?<button onClick={()=>onToggle(true)}>保持展开</button>:<span>已保持展开</span>}
      </div>}
    </div>
    <div className="ink-fold" aria-hidden={!open}>
      <div>
      {(open||mounted)&&<div className="ink-sheet" onPointerDown={inspect} onWheel={inspect}
        ref={el=>{if(el)el.inert=!open}}>
        {showPreview&&canPreview?<FilePreviewBox path={r.path} fallbackAfter={r.after}/>:<>
        <div className="ink-scroll" ref={scroll} tabIndex={open?0:-1} aria-label={file+" 改动"}>
          {split&&<div className="ink-pair ink-labels"><span>修改前</span><span>修改后</span></div>}
          {code.length?<Diff ops={code} language={type.language} split={split} limit={limit} context={context}
            more={onMore} expand={onExpand}/>:<div className="ink-empty">{created?r.after??"未提供文件内容":"没有可展示的行级差异"}</div>}
        </div>
        </>}
      </div>}
      </div>
    </div>
  </section>;
}

export function InlineChanges({records,live,motion,download,revert}:Actions&{
  records:RecordItem[];live?:boolean;motion:boolean
}){
  const [manual,setManual]=useState<Record<string,boolean>>({});
  const [all,showAll]=useState(false);
  const last=records.at(-1);
  // A fast tool result and final can arrive in one IPC batch. Archives omit live entirely.
  const [active,setActive]=useState(()=>live||(live===false&&last&&Math.abs(Date.now()-Date.parse(last.at))<2500)?last?.id:undefined);
  const prior=useRef(last?.id);
  useLayoutEffect(()=>{
    const arrived=live!==undefined&&prior.current!==last?.id&&!!last;
    if(live||arrived)setActive(last?.id);
    prior.current=last?.id;
    if(live||(!active&&!arrived))return;
    const timer=setTimeout(()=>setActive(undefined),1650);
    return ()=>clearTimeout(timer);
  },[live,last?.id,active]);
  const grouped=records.length>3;
  return <>
    {grouped&&<button className="ink-group" aria-expanded={all} onClick={()=>showAll(!all)}>
      {all?"收起列表":"查看全部 "+records.length+" 条改动"}</button>}
    {records.map(r=>{
      const auto=active===r.id;
      if(grouped&&!all&&!manual[r.id]&&!auto&&r!==last)return null;
      return <Card key={r.id} r={r} auto={auto} motion={motion} download={download} revert={revert}
        manual={manual[r.id]} onToggle={value=>setManual(prev=>({...prev,[r.id]:value}))}/>;
    })}
  </>;
}
