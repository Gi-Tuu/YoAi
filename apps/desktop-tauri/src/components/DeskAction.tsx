import {useCallback,useEffect,useRef,useState} from "react";
import "./DeskAction.css";

// A quick reply still gets a complete animation. Only the matching receipt can finish it.
export function useDeskAction(){
  const [phase,setPhase]=useState("");
  const timer=useRef<number>();
  const pending=useRef("");
  const begin=useCallback((name:string)=>{
    window.clearTimeout(timer.current);
    pending.current=name;
    setPhase(name+":wait");
    timer.current=window.setTimeout(()=>{pending.current="";setPhase("")},15000);
  },[]);
  const finish=useCallback((name:string,ok=true)=>{
    if(!name||pending.current!==name)return;
    pending.current="";
    window.clearTimeout(timer.current);
    setPhase(ok?name+":done":"");
    timer.current=window.setTimeout(()=>setPhase(""),1250);
  },[]);
  useEffect(()=>()=>window.clearTimeout(timer.current),[]);
  return {begin,finish,phase};
}

export function DeskAction({phase,name}:{phase:string;name:string}){
  const refresh=name==="refresh";
  const mode=phase.startsWith(name+":")?phase.split(":")[1]:"idle";
  return <svg viewBox="0 0 32 32" className="desk-action" data-mode={mode} aria-hidden="true">
    <g className="da-symbol" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round">
      <path d={refresh?"M26 14a10 10 0 1 0-2 8M26 6v8h-8":"M6 16l7 7L26 9"}/>
    </g>
    <g className="da-world" fill="currentColor">
      <g className="da-planet" transform="rotate(-24 16 16)">
        <circle cx="16" cy="16" r="9"/>
        <path d="M7 13C-13 20 45 20 25 13" fill="none" stroke="var(--bg)" strokeWidth="3"/>
        <path d="M7 13C-13 21 45 21 25 13" fill="none" stroke="currentColor" strokeWidth="1.4"/>
      </g>
      <g className="da-flower">
        {Array.from({length:6},(_,i)=><ellipse key={i} cx="16" cy="8" rx="3.3" ry="5.8" transform={`rotate(${60*i} 16 16)`}/>)}
        <circle cx="16" cy="16" r="2.5"/>
      </g>
    </g>
    <g className="da-dust" fill="currentColor">
      {Array.from({length:9},(_,i)=><circle key={i} cx="16" cy={i%2?2:5} r={i%2?1.3:.9} transform={`rotate(${40*i} 16 16)`}/>)}
    </g>
  </svg>
}
