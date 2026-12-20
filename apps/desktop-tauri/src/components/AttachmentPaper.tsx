import {useLayoutEffect,useRef} from "react";
import {createPortal} from "react-dom";
import type {AttachmentInfo} from "../types/ipc";
import "./attachmentPaper.css";

export function sizeLabel(n:number){
  return n<1024?n+" B":n<1048576?(n/1024).toFixed(1)+" KB":(n/1048576).toFixed(1)+" MB";
}
export function fileStatus(file:AttachmentInfo){
  return !file.content.trim()?"未提取文本":file.truncated?"仅部分文本":"已提取文本";
}

export function PaperPreview({file,close,remove}:{file:AttachmentInfo;close:()=>void;remove:()=>void}){
  const ref=useRef<HTMLDialogElement>(null);
  useLayoutEffect(()=>{
    const dialog=ref.current!;
    if(dialog.showModal)dialog.showModal();else dialog.open=true;
    return ()=>dialog.close?.();
  },[]);
  return createPortal(<dialog ref={ref} className="paper-preview" aria-label="附件预览" onCancel={close}
    onClick={e=>{if(e.target===e.currentTarget)close()}}>
    <section>
      <div className="paper-meta">
        <div><strong>{file.name}</strong><small>{sizeLabel(file.size)}　·　{fileStatus(file)}</small></div>
        <button type="button" aria-label="关闭附件预览" onClick={close}>×</button>
      </div>
      {file.content.trim()?<pre tabIndex={0}>{file.content.trim()}</pre>:
        <p>附件已在本机登记。此次仅发送文件名和登记说明，模型不会收到文件内容。</p>}
      {file.truncated&&<small>文件较长，仅发送上方已提取的部分。</small>}
      <div className="paper-buttons">
        <button type="button" onClick={remove}>移除附件</button>
        <button type="button" onClick={close}>返回输入</button>
      </div>
    </section>
  </dialog>,document.body);
}

export function PaperGate({drag,reading}:{drag:boolean;reading:string}){
  if(!drag&&!reading)return null;
  return <div className="paper-gate" role="status" data-drag={drag}>
    <div aria-hidden="true">{Array.from({length:7},(_,i)=><i key={i}/>)}</div>
    <span>{drag?"松开添加附件":reading}</span>
  </div>
}

// 在编辑区外绘制，避免装饰节点参与正文序列化或被滚动区域裁掉。
export function scatterPaper(chip:HTMLElement,enter:boolean){
  if(!chip.animate||document.documentElement.dataset.taskMotion==="false"||
    window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)return;
  const box=chip.getBoundingClientRect();
  if(!box.width)return;
  const dark=document.documentElement.dataset.theme==="dark";
  const count=dark?14:4;
  if(enter)chip.animate([
    {opacity:0,transform:dark?"scale(.76)":"perspective(320px) translateY(-16px) rotateX(62deg) rotateZ(-6deg)"},
    {opacity:1,transform:"translateY(2px) scale(1.025)",offset:.72},
    {opacity:1,transform:"none"}
  ],{duration:420,easing:"cubic-bezier(.18,.72,.25,1)"});
  for(let i=0;i<count;i++){
    const part=document.createElement("i");
    part.className="paper-flake";
    const fraction=(i+.5)/count;
    const x=box.left+box.width*fraction;
    const dx=(fraction-.5)*84+Math.random()*22-11;
    const dy=-30-Math.random()*55;
    const spin=dx*2.4;
    part.style.left=x+"px";part.style.top=(box.top+box.height*.5)+"px";
    document.body.append(part);
    const animation=part.animate([
      {opacity:0,transform:"translate(-50%,-50%) scale(.3)"},
      {opacity:.92,transform:"translate("+dx*.55+"px,"+dy*.67+"px) rotate("+spin*.42+"deg)",offset:.42},
      {opacity:0,transform:"translate("+dx+"px,"+dy+"px) rotate("+spin+"deg) scale(.45)"}
    ],{duration:380+Math.random()*210,delay:Math.random()*55,direction:enter?"reverse":"normal",
       easing:"ease-out",fill:"both"});
    animation.onfinish=animation.oncancel=()=>part.remove();
  }
}
