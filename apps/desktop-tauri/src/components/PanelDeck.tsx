import {cloneElement,useLayoutEffect,useReducer,useRef,type ReactElement,type RefObject} from "react";

type Flight={closing:boolean;tracks:Animation[];stop:()=>void};
const duration=420;
const parents:Record<string,string>={
  facts:"memoryHub",memory:"memoryHub",goals:"memoryHub",files:"fileHub",reader:"fileHub",delivery:"fileHub"
};

function flight(panel:HTMLElement,dock:HTMLElement,id:string,closing:boolean):Flight|null{
  const tile=(key:string)=>dock.querySelector<HTMLElement>('[data-tile="'+key+'"]');
  const button=tile(id)??tile(parents[id]??"tools");
  const surface=panel.querySelector<HTMLElement>(".side-card-surface");
  const icon=panel.querySelector<HTMLElement>(".ws-seed");
  if(!button||!surface||!icon)return null;
  const bounds=panel.getBoundingClientRect(),rail=dock.getBoundingClientRect();
  const rect=(button.querySelector("svg")??button).getBoundingClientRect();
  if(!bounds.width||!bounds.height||!rect.width)return null;
  const dx=rect.left+rect.width/2-bounds.left-bounds.width/2;
  const dy=Math.min(rail.bottom-12,Math.max(rail.top+12,rect.top+rect.height/2))-bounds.top-bounds.height/2;
  const dark=document.documentElement.dataset.theme==="dark";
  const frames:Keyframe[]=[],glyph:Keyframe[]=[];
  // Width leads height. The near edge follows the icon while the far edge unfolds.
  for(let i=0;i<=24;i++){
    const t=i/24, arc=Math.sin(Math.PI*t);
    const x=t+.11*arc,y=t-.09*arc;
    const sx=32/bounds.width*(1-x)+x,sy=32/bounds.height*(1-y)+y;
    const r=11+4*t;
    frames.push({
      transform:"translate("+dx*(1-x)+"px,"+(dy*(1-y)-Math.min(18,Math.abs(dy)*.09+5)*arc)+"px) scale("+sx+","+sy+")",
      borderRadius:r/sx+"px / "+r/sy+"px",
      opacity:Math.min(1,t*7)
    });
    glyph.push({transform:"scale("+1/sx+","+1/sy+")",opacity:Math.max(0,1-t*1.9)});
  }
  const options:KeyframeAnimationOptions={duration,fill:"both",easing:"cubic-bezier(.28,.05,.23,1)"};
  const tracks=[
    panel.animate(frames,options),
    icon.animate(glyph,options),
    surface.animate([{opacity:0},{offset:.24,opacity:0},{offset:.85,opacity:1},{opacity:1}],options),
    panel.animate([{backgroundColor:dark?"#604131":"#a7bbb0"},{backgroundColor:"var(--bg)",offset:.6},{backgroundColor:"var(--bg)"}],options),
    button.animate([{scale:"1"},{offset:.18,scale:".88"},{offset:.44,scale:"1.07"},{scale:"1"}],options)
  ];
  panel.dataset.flying="true";
  return {closing,tracks,stop:()=>{
    tracks.forEach(a=>{a.onfinish=null;a.cancel()});
    delete panel.dataset.flying;
  }};
}

// Keep the original keyed nodes (including iframes) alive until they reach the dock.
export function PanelDeck({root,children,skip}:{
  root:RefObject<HTMLElement>;children:ReactElement[];skip:string[]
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
      if(!enabled||!nodes.has(id)||skip.includes(id)||(!f.closing&&host.dataset.drag==="true")){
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
      if(!enabled||skip.includes(id)||!panel)continue;
      if(!exit&&host.dataset.drag==="true")continue;
      host.dataset.morph="true";
      const f=current??flight(panel,dock,id,exit);
      if(!f){
        if(exit){kept.current.delete(id);refresh()}
        continue;
      }
      f.closing=exit;
      running.current.set(id,f);
      for(const a of f.tracks){
        if(!current&&exit)a.currentTime=duration;
        a.playbackRate=exit?-1.32:1;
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
