import { useState, useEffect } from "react";
import type { RunState } from "../hooks/useTaskStream";
import "./approval.css";

const titles: Record<string,string> = {
  file_write:"写入文件",file_patch:"修改文件",file_create:"新建文件",file_delete:"删除文件",
  file_read:"读取文件",shell_run:"运行命令",request_capability:"申请使用能力",
};

function format(raw:string) {
  try { return JSON.stringify(JSON.parse(raw),null,2); }
  catch { return raw; }
}

function Application({item,receipt,answer}:{
  item?:RunState["approval"];receipt?:RunState["receipt"];answer:(allow:boolean)=>void
}) {
  const [original,forget] = useState(item);
  const [fresh] = useState(!receipt);
  const data = item ?? original;
  useEffect(()=>{
    if (!receipt || !original) return;
    const timer=window.setTimeout(()=>forget(null),1100);
    return ()=>clearTimeout(timer);
  },[receipt,original]);
  const [waiting,wait] = useState(false);
  const [slow,delay] = useState(false);
  useEffect(()=>{
    if(!waiting)return;
    const timer=window.setTimeout(()=>{wait(false);delay(true)},6000);
    return ()=>clearTimeout(timer);
  },[waiting]);
  function choose(allow:boolean) {
    if(waiting||!item)return;
    wait(true);delay(false);answer(allow);
  }
  return <section className={receipt?"signed-slip":"permit"} aria-label="工具执行审批"
      data-new={fresh} data-allow={receipt?.allow}>
    {data && <div className="permit-fold" aria-hidden={!!receipt}><div>
    <header><span>{receipt?"审批结果":"等待你的授权"}</span><code>{data.tool}</code></header>
    <strong>{titles[data.tool] ?? "调用工具"}</strong>
    <p>{data.question}</p>
    {data.detail && <details open><summary tabIndex={receipt?-1:0}>操作参数</summary><pre>{format(data.detail)}</pre>
      {data.detail.length>=800 && <small>参数可能未完整显示，请核实后再决定。</small>}</details>}
    </div></div>}
    {receipt?<div className="permit-result" role="status">
      <span>{titles[receipt.tool]??receipt.tool}</span>
      <b>{receipt.allow?"已授权":"已拒绝"}</b>
      <i aria-hidden="true"><em>{receipt.allow?"准":"止"}</em></i>
    </div>:
    <footer>
      <small role="status">{waiting?"等待确认…":slow?"尚未收到确认，请检查连接":"仅限此次操作"}</small>
      <button disabled={waiting} onClick={()=>choose(false)}>拒绝</button>
      <button disabled={waiting} onClick={()=>choose(true)}>允许执行</button>
    </footer>}
  </section>
}

export function Approval({item,receipt,answer}:{
  item:RunState["approval"]|undefined; receipt:RunState["receipt"];answer:(allow:boolean)=>void
}) {
  const cards = [];
  if(receipt) cards.push(<Application key={receipt.seq} receipt={receipt} answer={answer}/>);
  if(item) cards.push(<Application key={item.seq} item={item} answer={answer}/>);
  return <>{cards}</>;
}
