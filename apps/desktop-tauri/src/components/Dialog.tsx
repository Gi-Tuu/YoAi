/** 轻量模态对话框：输入 / 确认 / 单选。WebView2 下 window.prompt/confirm
 *  行为不可靠，统一用内联模态。 */

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

function Sheet({title,onCancel,children}:{title:string;onCancel:()=>void;children:ReactNode}){
  const card=useRef<HTMLDivElement>(null);
  useLayoutEffect(()=>{
    const previous=document.activeElement;
    card.current?.querySelector<HTMLElement>("input,button:not(:disabled)")?.focus();
    return ()=>{if(previous instanceof HTMLElement&&previous.isConnected)previous.focus({preventScroll:true})};
  },[]);
  return <div className="modal-overlay" onMouseDown={e=>{if(e.currentTarget===e.target)onCancel()}}>
    <div className="modal-card" ref={card} role="dialog" aria-label={title} aria-modal="true"
      onKeyDown={e=>{
        if(e.nativeEvent.isComposing)return;
        if(e.key==="Escape"){e.stopPropagation();onCancel()}
        if(e.key!=="Tab")return;
        const buttons=Array.from(e.currentTarget.querySelectorAll<HTMLElement>("input,button:not(:disabled)"));
        if(e.shiftKey&&buttons[0]===document.activeElement){e.preventDefault();buttons.at(-1)?.focus()}
        else if(!e.shiftKey&&buttons.at(-1)===document.activeElement){e.preventDefault();buttons[0]?.focus()}
      }}>
      <div className="modal-title">{title}</div>
      {children}
    </div>
  </div>;
}

interface ModalInputProps {
  title: string;
  placeholder?: string;
  initial?: string;
  detail?: string;
  okLabel?: string;
  secondaryLabel?: string;
  onSecondary?: (value: string) => void;
  onOk: (value: string) => void;
  onCancel: () => void;
}

export function ModalInput({ title, placeholder, initial = "", onOk, onCancel, detail, okLabel, secondaryLabel, onSecondary }: ModalInputProps) {
  const [value, setValue] = useState(initial);
  const ref = useRef<HTMLInputElement | null>(null);
  useEffect(() => { ref.current?.focus(); ref.current?.select(); }, []);
  return (
    <Sheet title={title} onCancel={onCancel}>
        {detail && <p className="modal-detail">{detail}</p>}
        <input ref={ref} className="modal-input" value={value}
               placeholder={placeholder}
               onChange={(e) => setValue(e.target.value)}
               onKeyDown={(e) => {
                 if (!e.nativeEvent.isComposing && e.key === "Enter" && value.trim()) onOk(value.trim());

               }} />
        <div className="modal-actions">
          <button onClick={onCancel}>取消</button>
          {secondaryLabel && onSecondary && <button disabled={!value.trim()} onClick={() => onSecondary(value.trim())}>{secondaryLabel}</button>}
          <button className="primary" disabled={!value.trim()} onClick={() => onOk(value.trim())}>{okLabel || "确定"}</button>
        </div>
    </Sheet>
  );
}

interface ModalConfirmProps {
  title: string;
  text: string;
  detail?: string;
  okLabel?: string;
  onOk: () => void;
  onCancel: () => void;
}

export function ModalConfirm({ title, text, detail, okLabel = "确定", onOk, onCancel }: ModalConfirmProps) {
  return (
    <Sheet title={title} onCancel={onCancel}>
        <p className="modal-text">{text}</p>
        {detail && <p className="modal-detail">{detail}</p>}
        <div className="modal-actions">
          <button onClick={onCancel}>取消</button>
          <button className="danger" onClick={onOk}>{okLabel}</button>
        </div>
    </Sheet>
  );
}

interface ModalSelectProps {
  title: string;
  options: { value: string; label: string }[];
  onOk: (value: string) => void;
  onCancel: () => void;
}

export function ModalSelect({ title, options, onOk, onCancel }: ModalSelectProps) {
  return (
    <Sheet title={title} onCancel={onCancel}>
        <div className="modal-options">
          {options.length === 0 && <div className="modal-text">（无可选项）</div>}
          {options.map((o) => (
            <button key={o.value} className="modal-option" onClick={() => onOk(o.value)}>{o.label}</button>
          ))}
        </div>
        <div className="modal-actions">
          <button onClick={onCancel}>取消</button>
        </div>
    </Sheet>
  );
}
