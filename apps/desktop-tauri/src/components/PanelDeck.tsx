import {panelDust} from "./panelDust";
import {cloneElement,useLayoutEffect,useReducer,useRef,type ReactElement,type RefObject} from "react";

type Flight={closing:boolean;tracks:Animation[];stop:()=>void};
const duration=880;
const parents:Record<string,string>={
  facts:"memoryHub",memory:"memoryHub",goals:"memoryHub",files:"fileHub",reader:"fileHub",delivery:"fileHub"
};

function flight(panel:HTMLElement,dock:HTMLElement,id:string,closing:boolean,seed?:HTMLElement):Flight|null{
  const tile=(key:string)=>dock.querySelector<HTMLElement>('[data-tile="'+key+'"]');
  const button=tile(id)??tile(parents[id]??"tools");
  const surface=panel.querySelector<HTMLElement>(".side-card-surface");
  if(!button||!surface)return null;
  const source=seed?.isConnected&&!closing?seed:button;
  const rect=source.getBoundingClientRect();
  const bounds=panel.getBoundingClientRect();
  if(!bounds.width||!bounds.height||!rect.width)return null;
  const dark=document.documentElement.dataset.theme==="dark";
  const options:KeyframeAnimationOptions={duration,fill:"both",easing:"linear"};
  const tracks=[
    panel.animate([{opacity:0},{offset:.55,opacity:0},{offset:.75,opacity:.94},{opacity:1}],options),
    surface.animate([{opacity:0},{offset:.63,opacity:0},{offset:.81,opacity:.74},{opacity:1}],options),
    (source.querySelector("svg")??source).animate([{opacity:1},{offset:.14,opacity:0},{offset:.64,opacity:0},{opacity:1}],options)
  ];
  panel.dataset.flying="true";
  const remove=panelDust(panel,source,tracks[0]!,duration,dark);
  return {closing,tracks,stop:()=>{
    remove();
    tracks.forEach(a=>{a.onfinish=null;a.cancel()});
    delete panel.dataset.flying;
  }};
}

// Keep the original keyed nodes (including iframes) alive until they reach the dock.
export function PanelDeck({root,children,skip,seeds}:{
  root:RefObject<HTMLElement>;children:ReactElement[];skip:string[];seeds?:Map<string,HTMLElement>
}){
  const kept=useRef(new Map<string,ReactElement>());
  const running=useRef(new Map<string,Flight>());
  const [,refresh]=useReducer(n=>n+1,0);
  const nodes=new Map(children.map(node=>[String(node.key),node]));
  const closing=new Set<string>();
  const enabled=typeof Element!=="undefined"&&typeof Element.prototype.animate==="function"&&
    !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches&&localStorage.getItem("yoai-chat-motion")!=="off";
  if(enabled)for(const [id,node] of kept.current){
    if(skip.includes(id)||nodes.has(id)&&!nodes.get(id)?.props.hidden)continue;
    closing.add(id);
    nodes.set(id,cloneElement(node,{"data-returning":"true","aria-hidden":true,"data-split":false,inert:""}));
  }
  useLayoutEffect(()=>{
    const host=root.current;
    const dock=host?.querySelector<HTMLElement>(".ws-dock");
    if(!host||!dock)return;
    for(const [id,f] of running.current){
      if(!enabled||!nodes.has(id)||skip.includes(id)){
        f.stop();running.current.delete(id);
      }
    }
    for(const [id] of kept.current)if(!nodes.has(id))kept.current.delete(id);
    for(const [id,node] of nodes){
      const exit=closing.has(id),known=kept.current.has(id);
      if(node.props.hidden){kept.current.delete(id);continue}
      if(!exit)kept.current.set(id,node);
      const current=running.current.get(id);
      if(current?.closing===exit||(!current&&!exit&&known))continue;
      const panel=host.querySelector<HTMLElement>('[data-window-id="'+id+'"]');
      const seed=seeds?.get(id);
      seeds?.delete(id);
      if(!enabled||skip.includes(id)||!panel)continue;
      host.dataset.morph="true";
      const f=current??flight(panel,dock,id,exit,seed);
      if(!f){
        if(exit){kept.current.delete(id);refresh()}
        continue;
      }
      f.closing=exit;
      running.current.set(id,f);
      for(const a of f.tracks){
        if(!current&&exit)a.currentTime=duration;
        a.playbackRate=exit?-1.12:1;
        a.play();
      }
      f.tracks[0]!.onfinish=()=>{
        if(running.current.get(id)!==f||f.closing!==exit)return;
        running.current.delete(id);
        f.stop();
        if(!running.current.size)delete host.dataset.morph;
        if(exit){kept.current.delete(id);refresh()}
      };
    }
    if(!running.current.size)delete host.dataset.morph;
  });
  useLayoutEffect(()=>()=>{
    for(const f of running.current.values())f.stop();
    running.current.clear();kept.current.clear();
  },[]);
  return Array.from(nodes.values()).sort((a,b)=>String(a.key).localeCompare(String(b.key)));
}
