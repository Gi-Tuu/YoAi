import { sceneFrames } from "../lib/sceneFrames";
import {useLayoutEffect,useRef,useState} from "react";
import type {Expedition,TeamLane} from "../types/ipc";

export const readyToJoin=(team:Expedition)=>team.branches.every(b=>!b.required||b.done.every(Boolean));

function Scout({lane,index,n,dark,motion}:{lane:TeamLane;index:number;n:number;dark:boolean;motion:boolean}){
  const y=170+(index-(n-1)/2)*(n===2?153:240/(n-1));
  const route="M93 180C215 180 212 "+y+" 377 "+y+"S653 "+(y-6)+" 720 "+y+"Q811 "+y+" 875 179";
  const path=useRef<SVGPathElement>(null),actor=useRef<SVGGElement>(null),ink=useRef<SVGPathElement>(null);
  const fraction=lane.done.filter(Boolean).length/lane.done.length;
  const last=useRef(fraction);
  const [home,setHome]=useState(fraction===1);
  const [lighting,light]=useState(false);
  const color=(dark?["#ffba81","#a2d4df","#d4bafa","#ffdf9f"]:["#ab3828","#1c6358","#735123","#465680"])[index];
  useLayoutEffect(()=>{
    const p=path.current!,a=actor.current!,len=p.getTotalLength();
    const from=last.current;
    const animate=motion&&!matchMedia("(prefers-reduced-motion: reduce)").matches;
    const duration=animate&&fraction!==from?650+Math.abs(fraction-from)*(dark?1100:1700):0;
    const start=performance.now();
    if(fraction!==1){setHome(false);light(false)}
    const frames=sceneFrames(p.ownerSVGElement??p);
    const tick=(now:number)=>{
      const elapsed=Math.max(0,now-start),t=duration?Math.min(1,elapsed/duration):1;
      const u=from+(fraction-from)*t*t*(3-2*t);
      last.current=u;
      const dist=(.12+.88*u)*len;
      const pos=p.getPointAtLength(dist),prev=p.getPointAtLength(dist-2);
      const angle=Math.atan2(pos.y-prev.y,pos.x-prev.x)*180/Math.PI;
      const mix=Math.max(0,(u-.78)/.22)**2;
      const phase=index*Math.PI*2/n+(animate?now/4800:0);
      const x=pos.x+mix*(dark?Math.cos(phase)*57:(index%2?1:-1)*(28+Math.floor(index/2)*19));
      const h=pos.y+mix*(dark?Math.sin(phase)*31:Math.floor(index/2)*10);
      const tangent=Math.atan2(31*Math.cos(phase),-57*Math.sin(phase))*180/Math.PI;
      const rot=angle+mix*((tangent-angle+540)%360-180);
      a.setAttribute("transform","translate("+x+" "+h+") rotate("+(dark?rot:0)+")");
      ink.current!.style.strokeDasharray=(dist/len)+" 1";
      if(!dark){
        const s=6*Math.sin(dist/4.5)*Math.sin(t*Math.PI);
        a.querySelector(".feet")!.setAttribute("d","M0-13L"+(4+s)+" 0M0-13L"+(-4-s)+" 0");
      }
      if(t===1&&fraction===1){
        setHome(true);
        if(duration&&elapsed<duration+200)light(true);
      }
      if(t<1||dark&&fraction===1&&animate)frames.request(tick);
    };
    tick(start);
    return frames.stop;
  },[fraction,dark,motion,route,n,index]);
  return <g color={color}>
    <path ref={path} d={route} fill="none" stroke="currentColor" opacity=".45" strokeDasharray={lane.required?"5 5":"1 8"} strokeWidth="2"/>
    <path ref={ink} d={route} fill="none" stroke="currentColor" opacity=".9" strokeWidth="2.8" pathLength="1"/>
    <g transform={"translate(470 "+y+")"}><circle r="7" fill="currentColor"/>
      <text y="-15" textAnchor="middle" fontSize="16" fill="currentColor" fontWeight="600">{index+1} · {lane.name.slice(0,14)}{lane.name.length>14?"…":""}</text>
    </g>
    <g ref={actor} className="team-scout" data-home={home} fill="currentColor">
      {lighting&&dark&&<circle className="docking-signal" r="11" stroke="currentColor" fill="none"/>}
      {dark?<><path d="M-6-3L-27 0L-6 3Z" opacity=".72"/><path d="M15 0L-10-8L-6 0L-10 8Z" stroke="#fff7de" strokeWidth="1.3"/><circle r="2" fill="#fff"/></>:
        <g transform={index%2?"scale(-1 1)":undefined}><g className={lighting?"kneel":""} stroke="#243833" strokeWidth="2.8" strokeLinecap="round">
          <path className="feet" fill="none"/><path d="M-5-12L-3-25H3L6-12Z"/><circle cy="-30" r="4" fill="#deb991"/>
          <path d="M-11-32L0-39L10-32Z" fill="#aa8154"/><path d="M3-22L10-18M11-23L13 0" fill="none"/>
          <rect x="-10" y="-25" width="6" height="11" rx="2"/>
          {lighting&&<path className="tinder" d="M9-18L32-11" stroke="#ef7628" strokeWidth="2"/>}
        </g></g>}
    </g>
    {home&&!dark&&<g transform="translate(875 179)" className="camp" style={{animationDelay:lighting?".38s":"0s"}}>
      <circle cy="-11" r={32+index*3} fill="#ef9c44" opacity=".12"/>
      <path d="M-11 2L10-4M-11-4L11 2" stroke="#603c27" strokeWidth="4" strokeLinecap="round"/>
      <g className="camp-light"><path d="M0-2Q-14-5-6-20L-4-13Q4-22 0-32Q18-10 5-2Z" fill="#c8441f"/>
        <path d="M0-3Q-7-8 2-18Q1-12 6-10L3-3Z" fill="#ffdc76"/>
        <circle className="ember" cy="-25" r="2" fill="#e25425" style={{animationDelay:index*.37+"s"}}/></g>
    </g>}
  </g>;
}
export function TeamScene({team,dark,motion}:{team:Expedition;dark:boolean;motion:boolean}){
  return <g className="team-scene" data-move={motion}>
    {dark?<g transform="translate(875 179)">
      <ellipse rx="57" ry="31" fill="none" stroke="#ffe7cb" opacity=".4"/>
      <g transform="rotate(-18)"><path d="M-36 0H36" stroke="#f9d9b4" strokeWidth="4"/>
      {[-36,12].map(x=><g key={x} transform={"translate("+x+" -10)"}><rect width="24" height="20" fill="#45677e" stroke="#f6bb97"/><path d="M8 0v20M16 0v20M0 10h24" stroke="#9bc3d8"/></g>)}
      <circle r="14" stroke="#ffdcab" fill="#403741" strokeWidth="3"/><circle r="6" fill={readyToJoin(team)?"#fff1c9":"#d58d68"}/></g>
    </g>:<path d="M830 181l11-32 17 32M914 181l-13-32-15 32M801 185h141" fill="#bb986e" stroke="#5f5440" strokeWidth="2"/>}
    {team.branches.map((lane,index)=><Scout key={team.id+index} lane={lane} index={index} n={team.branches.length} motion={motion} dark={dark}/>)}
    <g transform="translate(93 180)">{dark?<path d="M23 0L-18-17L-8 0L-18 17Z" fill="#efd7af"/>:<path d="M-23 1L0-37L25 1Z M0-37V1" stroke="#34483e" strokeWidth="3" fill="#b89968"/>}</g>
    <text x="875" y="248" textAnchor="middle" fill={dark?"#ffddb4":"#233d34"} fontSize="16">{dark?"空间站":"汇合营地"}</text>
  </g>;
}
