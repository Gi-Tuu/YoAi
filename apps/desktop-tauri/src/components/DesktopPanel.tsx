import { transferMotion } from "./panelTransfer";
import { DeskMark } from "./DeskMark";
import { useLayoutEffect, useEffect, useRef, useState, type PointerEvent } from "react";
import { invoke } from "@tauri-apps/api/core";
import { emit, listen } from "@tauri-apps/api/event";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { connectPanel, frameKey, panelId, runFromPanel, type Packet } from "../lib/panels";
import { ipc } from "../lib/ipc";
import type { RuntimeMsg, SnapshotMsg } from "../types/ipc";
import type { RunState } from "../hooks/useTaskStream";
import type { Card } from "./Workspace";

export function usePanelPacket() {
  const [packet,setPacket]=useState<Packet>();
  useEffect(()=>{
    const stop=connectPanel(value=>{
      document.documentElement.dataset.theme=value.theme;
      setPacket(value);
    });
    return stop;
  },[]);
  return {delivery:packet?.delivery,queue:packet?.queue,ready:!!packet?.ready, snap:(packet?.snap??null) as SnapshotMsg|null,
    runs:new Map(packet?.runs) as Map<string,RunState>, onRunCommand:runFromPanel};
}

export function DesktopPanel({card,onFilesOpen,notice}:{
  card:Card;onFilesOpen?:(open:boolean)=>void;notice?:string;
}) {
  const win=getCurrentWindow();
  const [top,setTop]=useState(false);
  const [over,setOver]=useState(false);
  const [error,setError]=useState("");
  const drag=useRef<{pointer:number;offset:number[];origin:number[];moved:boolean;busy:boolean}|null>(null);
  const report=(e:unknown)=>setError(String(e));
  useEffect(()=>{
    let live=true;
    let timer: ReturnType<typeof setTimeout>;
    const save=()=>{
      clearTimeout(timer);
      timer=setTimeout(async()=>{
        if(!live || await win.isMaximized() || await win.isMinimized()) return;
        const pos=await win.outerPosition();
        localStorage.setItem(frameKey(panelId),JSON.stringify({
          width:window.innerWidth,height:window.innerHeight,saved:[pos.x,pos.y]
        }));
      },200);
    };
    const handles=[win.onMoved(save),win.onResized(save)];
    save();
    // 独立面板窗口不走 App.tsx 的 ipc.connect()（避免重复 hello 抢占主会话），
    // 因此在此订阅 runtime://message 并把本窗口用到的回包/广播注入本地 ipc 单例。
    {
      const allowTypes = (panelId === "files" || panelId === "browser")
        ? ["file.tree","file.content","browser.opened","error","workbench.reply","workbench.changed"]
        : ["workbench.reply", "workbench.changed"];
      handles.push(listen<RuntimeMsg>("runtime://message",({payload:m})=>{
        if (live && allowTypes.includes(m.type)) ipc.inject(m);
      }).then(off=>{
        if (live && (panelId === "files" || panelId === "browser")) onFilesOpen?.(panelId==="files");
        return off;
      }));
    }
    return ()=>{ live=false;clearTimeout(timer);handles.forEach(h=>void h.then(remove=>remove())); };
  },[onFilesOpen]);
  const desk=useRef<HTMLElement>(null);
  const docking=useRef(false);
  useLayoutEffect(()=>{
    void emit("workspace://mounted-"+panelId).catch(report);
    if(!transferMotion())return;
    const frame=requestAnimationFrame(()=>{
      desk.current?.animate([
        {clipPath:"inset(3% 2% 5% round 20px)",transform:"scale(.975)",opacity:.72},
        {clipPath:"inset(0 round 0px)",transform:"scale(1)",opacity:1}
      ],{duration:285,easing:"cubic-bezier(.18,.8,.28,1)"});
    });
    return ()=>cancelAnimationFrame(frame);
  },[]);
  const dock=()=>{
    if(docking.current)return;
    docking.current=true;
    void invoke("panel_return").catch(e=>{docking.current=false;report(e)});
  };
  function move(e:PointerEvent) {
    const g=drag.current;
    if(!g || g.pointer!==e.pointerId || g.busy) return;
    if(!g.moved && Math.hypot(e.screenX-g.origin[0]!,e.screenY-g.origin[1]!)<5) return;
    g.moved=true;g.busy=true;
    void invoke<boolean>("panel_move",{offset:g.offset}).then(inside=>{
      if(drag.current===g) setOver(inside);
    }).catch(report).finally(()=>{g.busy=false;});
  }
  function finish(e:PointerEvent,cancel=false) {
    const g=drag.current;
    if(!g || g.pointer!==e.pointerId) return;
    drag.current=null;setOver(false);
    if(!cancel && g.moved) void invoke<boolean>("panel_move",{offset:g.offset})
      .then(inside=>{if(inside) void dock();}).catch(report);
  }
  return <section ref={desk} data-magnet={over} className="ws-panel desktop-panel" aria-label={card.title}>
    <div className="side-card-surface">
      <header onPointerDown={e=>{
        if(e.button!==0 || (e.target as Element).closest("button")) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        drag.current={pointer:e.pointerId,offset:[e.clientX,e.clientY],origin:[e.screenX,e.screenY],moved:false,busy:false};
      }} onPointerMove={move} onPointerUp={e=>finish(e)} onLostPointerCapture={e=>finish(e,true)}
        onPointerCancel={e=>finish(e,true)}
        onDoubleClick={e=>{if(!(e.target as Element).closest("button")) void win.toggleMaximize().catch(report);}}>
        <strong><DeskMark id={card.id}/>{over?"松开吸附到右侧":card.title} {card.count??""}</strong>{card.headerAction}
        <div className="ws-buttons">
          <button type="button" className="panel-orb" aria-label="窗口操作" title="窗口操作" onClick={e=>e.currentTarget.focus()}/>
          <button title="吸附回工作台" onClick={dock}><DeskMark compact id="dock"/></button>
          <button title="置顶" aria-pressed={top} onClick={()=>void win.setAlwaysOnTop(!top).then(()=>setTop(!top)).catch(report)}><DeskMark compact id="pin"/></button>
          <button title="最小化" onClick={()=>void win.minimize().catch(report)}><DeskMark compact id="minimize"/></button>
          <button title="最大化或还原" onClick={()=>void win.toggleMaximize().catch(report)}><DeskMark compact id="maximize"/></button>
          <button title="关闭并收回" onClick={()=>void win.close().catch(report)}><DeskMark compact id="close"/></button>
        </div>
      </header>
      {(error || notice) && <div className="tool-notice">{error||notice}</div>}
      {card.icon ? card.body : <div className="side-card-body">{card.body}</div>}
    </div>
  </section>;
}
