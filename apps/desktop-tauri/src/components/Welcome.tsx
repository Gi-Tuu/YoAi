import {memo,useEffect,useLayoutEffect,useRef,useState,type ReactNode} from "react";
import {Landscape} from "./Landscape";
import "./reading.css";

const Sky=memo(function Sky({dark}:{dark:boolean}){
  const noise=(i:number)=>Math.abs(Math.sin(i*135.9)*391.37)%1;
  return <div className="dawn-art" aria-hidden="true">
    {dark?<><div className="dawn-dust"/>
      {Array.from({length:96},(_,i)=><i key={i} style={{left:noise(i)*100+"%",top:noise(i+101)*94+"%",
        opacity:.25+noise(i+201)*.72,animationDuration:2+noise(i+310)*5+"s",animationDelay:-noise(i+413)*7+"s"}}/>)}
      <div className="dawn-world"/><div className="dawn-comet"/></>
      :<><Landscape dark={false}/><div className="dawn-mist"/></>}
  </div>;
});

export function Welcome({active,dark,motion,children}:{active:boolean;dark:boolean;motion:boolean;children:ReactNode}){
  const [shown,show]=useState(active);
  const [hour,setHour]=useState(()=>new Date().getHours());
  const root=useRef<HTMLDivElement>(null);
  useLayoutEffect(()=>{
    if(active){show(true);setHour(new Date().getHours());return}
    if(!shown)return;
    if(!motion||window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches){show(false);return}
    const timer=setTimeout(()=>show(false),640);
    return ()=>clearTimeout(timer);
  },[active,motion,shown]);
  useEffect(()=>{
    if(!active)return;
    const id=setInterval(()=>setHour(new Date().getHours()),60000);
    return ()=>clearInterval(id);
  },[active]);
  useLayoutEffect(()=>{if(root.current)root.current.inert=!active},[active,shown]);
  if(!active&&!shown)return null;
  const greeting=hour<5?"夜深了":hour<11?"早上好":hour<14?"中午好":hour<18?"下午好":"晚上好";
  return <div ref={root} className="empty dawn" data-leaving={!active} data-moving={motion}
    data-time={hour<10?"morning":hour>=17?"dusk":"day"} aria-hidden={!active}
    onPointerMove={e=>{
      if(!motion||e.pointerType!=="mouse")return;
      const r=e.currentTarget.getBoundingClientRect();
      e.currentTarget.style.setProperty("--drift",((e.clientX-r.left)/r.width-.5)*16+"px");
    }} onPointerLeave={e=>e.currentTarget.style.removeProperty("--drift")}>
    <Sky dark={dark}/>
    <div className="dawn-copy">
      <p className="empty-title">{greeting}，{hour<5?"还有什么想法？":"今天想做点什么？"}</p>
      {children}
    </div>
  </div>;
}
