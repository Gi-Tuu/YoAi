import {useEffect} from "react";
import {ipc} from "../lib/ipc";

export function originOf(id:string){
  try{return localStorage.getItem("yoai-origin:"+id)}catch{return null}
}

// Animate only the receipt for the conversation on screen. Never change scroll position.
export function useMemoryFlight(session:string|undefined,dark:boolean,enabled:boolean){
  useEffect(()=>{
    const live=new Set<HTMLElement>();
    const off=ipc.onMessage(m=>{
      if(m.type!=="knowledge.changed"||!m.session_id||!m.entry_ids?.length||!m.saved?.length)return;
      let fresh=false;
      for(const id of m.entry_ids){
        if(!id||originOf(id))continue;
        fresh=true;
        try{localStorage.setItem("yoai-origin:"+id,m.session_id)}catch{/* optional index */}
      }
      if(!fresh||!enabled||!m.scope||m.scope==="global"||session!==m.session_id||
        document.hidden||window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)return;
      const find=(key:string,value?:string)=>Array.from(document.querySelectorAll<HTMLElement>("[data-"+key+"]"))
        .find(el=>el.getAttribute("data-"+key)===value);
      const end=find("memory-project",m.scope);
      const start=find("memory-run",m.run_id)??document.querySelector(".composer-field");
      if(!end||!start||!end.animate)return;
      const a=start.getBoundingClientRect(),b=end.getBoundingClientRect();
      const rail=end.closest(".rail-folder")?.parentElement;
      const x=b.left+b.width/2,y=b.top+b.height/2;
      if(!b.width||!rail||!end.contains(document.elementFromPoint(x,y)))return;
      const sx=a.left+Math.min(65,a.width*.3),sy=Math.max(80,Math.min(innerHeight-95,a.bottom-22));
      const color=dark?"#ffd7a2":"#233f38";
      for(let i=0;i<16;i++){
        const dot=document.createElement("i");
        dot.className="memory-flight";
        dot.style.cssText="position:fixed;left:-5px;top:-5px;width:10px;height:10px;border-radius:50%;pointer-events:none;z-index:9999;background:"+color+
          (dark?";box-shadow:0 0 7px #fff2cf,0 0 16px #ee9247":"");
        live.add(dot);document.body.append(dot);
        const anim=dot.animate(Array.from({length:42},(_,j)=>{
          const t=j/41,u=1-t,arc=4*t*u;
          const px=sx*u+x*t+arc*26,py=sy*u+y*t-arc*(Math.min(122,Math.min(sy,y)*.75)+Math.sin(i*7)*i);
          return {transform:"translate("+px+"px,"+py+"px) scale("+(i?(.75-i*.035):1.1)+")",
            opacity:Math.min(1,t*9,u*12)*(1-i/16)};
        }),{delay:i*12,duration:880,easing:"cubic-bezier(.38,0,.25,1)",fill:"both"});
        anim.onfinish=()=>{
          dot.remove();live.delete(dot);
          if(!i)end.animate([{transform:"scale(1)"},{transform:"scale(.86)",offset:.12},
            {transform:"scale(1.22)",color,filter:"drop-shadow(0 0 6px "+color+")"},{transform:"scale(1)"}],500);
        };
      }
    });
    return ()=>{off();for(const el of live){el.getAnimations().forEach(a=>a.cancel());el.remove()}};
  },[dark,enabled,session]);
}
