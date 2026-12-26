import { InlineChanges } from "./InlineChanges";
import { FilePreviewBox } from "./FileRenderPreview";
import { previewKindOf } from "../lib/previewFile";
import { EmptyState } from "./EmptyState";
/** 产物 / 文件改动卡片（对齐主流 IDE Agent 的 change set UI）。
 *  - 产物：新建文件，可预览/下载（图1）
 *  - 改动：已有文件修改，逐文件 +X/-Y，点击开展行级 diff（图2）
 *  数据来自 snapshot.artifacts / snapshot.changes 与 file.changed 事件。 */

import "./delivery.css";
import { createContext, useContext, useState, type PointerEvent } from "react";
import type { FileChangeRecord, DiffOp } from "../types/ipc";

const nameOf = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() || path;

export type Delivery={session:string;name:string;run:string;records:FileChangeRecord[];motion:boolean;readonly?:boolean};
export type DeliveryCommand={mode:"grab"|"split"|"desktop"|"open";pointer?:PointerEvent};
export const DeliveryContext=createContext<{
  view:Delivery|null;
  choose?:(run:string)=>void;
  revert:(session:string,id:string)=>void;
} | null>(null);

export function FileGroup({records,embedded=false,inline=false,live,motion=true}:{records:FileChangeRecord[];embedded?:boolean;inline?:boolean;live?:boolean;motion?:boolean}){
  const ctx=useContext(DeliveryContext);
  const [undo,ask]=useState("");
  const first=records[0];
  if(!first)return null;
  const selected=records.find(r=>r.id===undo);
  const launch=(mode:DeliveryCommand["mode"],pointer?:PointerEvent)=>{
    if(pointer&&pointer.button!==0)return;
    ctx?.choose?.(first.run_id);
    window.dispatchEvent(new CustomEvent<DeliveryCommand>("yoai:delivery",{detail:{mode,pointer}}));
  }
  const revert=ctx&&(!embedded||!ctx.view?.readonly)?ask:undefined;
  return <section className="delivery" data-motion={motion&&ctx?.view?.motion!==false} data-inline={inline}>
    {!embedded&&<div className="delivery-bar">
      <button className="delivery-handle" title="拖动整组文件，拖到右边分屏，拖出窗口独立使用"
        onPointerDown={e=>launch("grab",e)} onClick={e=>{if(!e.detail)launch("open")}}><span>⠿</span> 本轮文件 · {records.length}</button>
      <button title="整组右侧分屏" onClick={()=>launch("split")}>◫</button>
      <button title="整组独立到桌面" onClick={()=>launch("desktop")}>↗</button>
    </div>}
    {inline?<InlineChanges records={records} live={live} motion={motion} download={download} revert={revert}/>:<>
    <Artifacts records={records.filter(r=>r.action==="create")} onRevert={revert}/>
    <Changes records={records.filter(r=>r.action==="patch"||r.action==="patch_text")} onRevert={revert}/>
    </>}
    {selected&&revert&&<div className="delivery-confirm" role="group" aria-label="确认撤销">
      <strong>{selected.action==="create"?"将删除新建文件":"将恢复到这次修改前"}</strong>
      <code>{selected.path}</code>
      {selected.action!=="create"&&<small>移除新增的 {selected.added} 行，恢复删除的 {selected.removed} 行</small>}
      <div><button onClick={()=>ask("")}>取消</button>
      <button onClick={()=>{ask("");ctx?.revert(selected.session_id,selected.id)}}>{selected.action==="create"?"确认删除":"确认恢复"}</button></div>
    </div>}
  </section>;
}

export function DeliveryPanel(){
  const view=useContext(DeliveryContext)?.view;
  return <div className="delivery-body">
    {view&&<div className="delivery-source">{view.name}{view.readonly?" · 已切换会话，仅供查阅":""}</div>}
    {view?.records.length?<FileGroup key={view.session+":"+view.run} records={view.records} embedded/>:
      <EmptyState kind="file" text="暂无文件，可从对话中拖入整组产物。"/>}
  </div>;
}

function DiffView({ ops }: { ops: DiffOp[] }) {
  if (!ops?.length) return <div className="diff-empty">（无行级 diff 数据）</div>;
  return (
    <div className="diff-body">
      {ops.map((op, i) => (
        <div key={i} className={`diff-line diff-${op.kind}`}>
          <span className="diff-sign">{op.kind === "add" ? "+" : op.kind === "remove" ? "-" : " "}</span>
          <span className="diff-num">{op.new_line ?? op.old_line ?? ""}</span>
          <code className="diff-text">{op.text}</code>
        </div>
      ))}
    </div>
  );
}

function Row({ record, onRevert }: { record: FileChangeRecord; onRevert?: (id: string) => void }) {
  const [split,setSplit]=useState(false);
  const [open, setOpen] = useState(false);
  return (
    <div className="change-row">
      <button className="change-row-head" onClick={() => setOpen((v) => !v)}
              aria-expanded={open} title={record.path}>
        <span className="change-name">{nameOf(record.path)}</span>
        <span className="change-stat">
          <span className="stat-add">+{record.added}</span>
          <span className="stat-remove">-{record.removed}</span>
        </span>
        <span className="change-arrow">{open ? "▾" : "▸"}</span>
      </button>
      {open && (
        <div className="change-detail">
          <div className="change-path">{record.path}</div>
          {!!record.diff?.length&&<button className="diff-mode" aria-pressed={split} onClick={()=>setSplit(!split)}>{split?"合并查看":"左右对照"}</button>}
          {split?<div className="diff-pair"><div>修改前<DiffView ops={record.diff.filter(op=>op.kind!=="add").map(op=>({...op,new_line:op.old_line}))}/></div>
            <div>修改后<DiffView ops={record.diff.filter(op=>op.kind!=="remove")}/></div></div>:<DiffView ops={record.diff}/>}
          {onRevert && (
            <button className="change-revert-btn" onClick={() => onRevert(record.id)}
                    title="恢复到这次修改前的内容（文件之后被改过时会拒绝撤销）">
              撤销此改动
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function download(record: FileChangeRecord) {
  const blob = new Blob([record.after ?? ""], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = nameOf(record.path);
  a.click();
  URL.revokeObjectURL(url);
}

/** 产物列表：新建文件，可下载/撤销。 */
export function Artifacts({ records, onRevert }: { records: FileChangeRecord[]; onRevert?: (id: string) => void }) {
  if (!records.length) return null;
  return <section className="artifacts-panel" aria-label="产物">
    {records.map(r=><Product key={r.id} record={r} onRevert={onRevert}/>)}
  </section>;
}

function Product({record:r,onRevert}:{record:FileChangeRecord;onRevert?:(id:string)=>void}){
  const [open,toggle]=useState(false);
  const name=nameOf(r.path);
  const ext=name.includes(".")?name.split(".").pop()?.toUpperCase().slice(0,6):"TXT";
  return <div className="product">
    <div className="artifact-item">
      <button className="product-preview" title={r.path} aria-expanded={open} onClick={()=>toggle(!open)}>
        <span className="paper-case" aria-hidden="true">
          <span className="product-page">{ext}</span>
          {Array.from({length:16},(_,i)=><i key={i} style={{transform:"rotate("+i*137+"deg) translateX("+(22+i%5*5)+"px)",animationDelay:i*13+"ms"}}/>)}
        </span>
        <span className="artifact-meta"><strong>{name}</strong><small>{r.after==null?"内容未提供":r.after.length.toLocaleString()+" 字符"} · {open?"收起":(previewKindOf(r.path)!=="none"?"预览效果":"预览源码")}</small></span>
      </button>
      {onRevert&&<button className="artifact-download" title="撤销（删除这个新建文件）" onClick={()=>{toggle(true);onRevert(r.id)}}>↩</button>}
      <button className="artifact-download" title="下载产物" disabled={r.after==null} onClick={()=>download(r)}>↓</button>
    </div>
    {open&&previewKindOf(r.path)!=="none"&&<FilePreviewBox path={r.path} fallbackAfter={r.after}/>}
    {open&&previewKindOf(r.path)==="none"&&<div className="product-content"><code>{r.path}</code>
      <pre>{r.after==null?"未提供文件内容":r.after||"空文件"}</pre></div>}
  </div>;
}

/** 改动摘要：N 个文件已修改，逐文件 +X/-Y，点击开展行级 diff，可撤销单条。 */
export function Changes({ records, onRevert }: { records: FileChangeRecord[]; onRevert?: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  if (!records.length) return null;
  const totalAdd = records.reduce((n, r) => n + (r.added || 0), 0);
  const totalRemove = records.reduce((n, r) => n + (r.removed || 0), 0);
  return (
    <section className="changes-panel" aria-label="文件改动">
      <button className="changes-head" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <span>{records.length} 个文件已修改</span>
        <span className="changes-total">
          <span className="stat-add">+{totalAdd}</span>
          <span className="stat-remove">-{totalRemove}</span>
        </span>
        <span className="change-arrow">{open ? "▾" : "▸"}</span>
      </button>
      {open && (
        <div className="changes-list">
          {records.map((r) => <Row key={r.id} record={r} onRevert={onRevert} />)}
        </div>
      )}
    </section>
  );
}
