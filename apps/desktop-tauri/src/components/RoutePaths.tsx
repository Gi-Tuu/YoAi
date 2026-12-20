import {useLayoutEffect,useMemo,useRef} from "react";
import type {GoalInfo} from "../types/ipc";
import type {Forecast} from "./RoutePlanner";

export function marks(g:GoalInfo){
  const count=(g.steps?.length??0)+1;
  const fixed=(g.route_marks??[0]).slice(0,count);
  const base=fixed.at(-1)!,remaining=count+1-fixed.length;
  return fixed.concat(Array.from({length:remaining},(_,i)=>base+(1-base)*(i+1)/remaining));
}

type Segment={fork:number;lane:number};
type Pt={x:number;y:number};
export function displacement(branches:Segment[]){
  const parts:{fork:number;lane:number;start:number}[]=[];
  const offset=(u:number)=>{
    for(let i=parts.length-1;i>=0;i--){
      const {fork,lane,start}=parts[i]!;
      if(u<fork)continue;
      const t=(u-fork)/(1-fork);
      const height=Math.abs(lane)===2?Math.sign(lane)*70:lane*57;
      const arc=Math.sin(Math.PI*t);
      return start*(1-t*t*(3-2*t))+Math.min(1,4*(1-fork))*height*arc*(Math.abs(lane)===2?Math.cos(2*Math.PI*t):1);
    }
    return 0;
  };
  for(const s of branches){
    const start=offset(s.fork);
    parts.push({...s,start});
  }
  return offset;
}
function sample(point:(u:number)=>Pt,from=0){
  let d="";
  for(let i=0;i<=240;i++){
    const p=point(from+(1-from)*i/240);
    d+=(i?"L":"M")+p.x.toFixed(2)+" "+p.y.toFixed(2);
  }
  return d;
}
export function buildPath(base:string,key:string){
  const branches=JSON.parse(key) as Segment[];
  const path=document.createElementNS("http://www.w3.org/2000/svg","path");
  path.setAttribute("d",base);
  const length=path.getTotalLength();
  function route(parts:Segment[]){
    const shift=displacement(parts);
    return (u:number)=>{
      const a=path.getPointAtLength(Math.min(1,Math.max(0,u))*length);
      return {x:a.x,y:Math.max(48,Math.min(306,a.y+shift(u)))};
    };
  }
  const point=route(branches);
  const last=branches.at(-1);
  return {point,history:()=>branches.map((s,i)=>sample(route(branches.slice(0,i)),s.fork)),main:branches.length?sample(point):base,
    archived:last?sample(route(branches.slice(0,-1)),last.fork):"",
    adopted:last?sample(point,last.fork):"",
    ahead:(fork:number,lane:number,count:number)=>{
      const future=route([...branches,{fork,lane}]);
      return {d:sample(future,fork),dots:Array.from({length:count},(_,i)=>future(fork+(1-fork)*(i+1)/(count+1)))};
    }};
}

export function FuturePath({paths,fork,view,dark,motion}:{paths:ReturnType<typeof buildPath>;fork:number;view:Forecast;dark:boolean;motion:boolean}){
  const tip=useRef<SVGGElement>(null),ghost=useRef<SVGGElement>(null),line=useRef<SVGPathElement>(null);
  const future=useMemo(()=>paths.ahead(fork,view.lane,Math.min(100,view.count)),[fork,view.lane,view.count,paths]);
  useLayoutEffect(()=>{
    const path=line.current!,brush=tip.current!;
    if(!motion||window.matchMedia("(prefers-reduced-motion: reduce)").matches)return;
    const start=performance.now(),length=path.getTotalLength();
    let frame=0;
    function draw(now:number){
      const t=Math.max(0,Math.min(1,(now-start)/1080)),s=length*(1-(1-t)**2);
      const a=path.getPointAtLength(s),b=path.getPointAtLength(s+1);
      brush.setAttribute("transform","translate("+a.x+" "+a.y+") rotate("+(Math.atan2(b.y-a.y,b.x-a.x)*180/Math.PI)+")");
      brush.style.opacity=String(Math.min(1,Math.sin(Math.PI*t)*3));
      path.style.strokeDasharray=(s/length)+" 1";
      if(t<1)frame=requestAnimationFrame(draw);
    }
    draw(start);
    return ()=>{cancelAnimationFrame(frame);path.style.strokeDasharray="";brush.style.opacity="0"};
  },[future.d,motion]);
  useLayoutEffect(()=>{
    const path=line.current!,actor=ghost.current!;
    const length=path.getTotalLength(),start=performance.now();
    const animate=motion&&!window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let frame=0;
    const step=(now:number)=>{
      const t=animate?Math.max(0,Math.min(1,(now-start)/(dark?2650:4400))):.6;
      const pos=length*(dark?t*t*(3-2*t):t);
      const p=path.getPointAtLength(pos),q=path.getPointAtLength(Math.min(length,pos+2));
      const angle=Math.atan2(q.y-p.y,q.x-p.x)*180/Math.PI;
      actor.setAttribute("transform","translate("+p.x+" "+p.y+") rotate("+(dark?angle:0)+")");
      if(!dark){
        const dx=6*Math.sin(pos/4.6);
        actor.querySelector("path")!.setAttribute("d","M0-13L"+(2+dx)+" 0 M0-13L"+(-2-dx)+" 0");
      }
      if(t<1&&animate&&view.play)frame=requestAnimationFrame(step);
    };
    if(view.play)step(start);
    return ()=>cancelAnimationFrame(frame);
  },[future,view,dark,motion]);
  return <g className="future-path" pointerEvents="none" color={dark?"#ffbc7c":"#265641"}>
    <path ref={line} d={future.d} className="branch-line" pathLength="1" fill="none" stroke="currentColor" strokeWidth={dark?1.7:3.3}/>
    <g ref={tip} opacity="0" fill="currentColor">
      {dark?<><circle r="9" opacity=".2"/><circle r="3" fill="#fff8e6"/><path d="M0-2L-45 0L0 2Z"/></>:
        <><ellipse rx="11" ry="6" opacity=".42"/><path d="M5-1Q-1-6-16-3L-34-1L-17-1L-30 3L-11 2Q3 6 5-1Z"/>
        {Array.from({length:16},(_,i)=><ellipse key={i} cx={-2-i*2.2} cy={Math.sin(i*17)*6} rx={i%3+1} ry=".75" opacity=".5"/>)}</>}
    </g>
    {future.dots.map(({x,y},i)=><g key={i} transform={"translate("+x+" "+y+")"} fill="none" stroke="currentColor" opacity=".72">
      {dark?<><circle r="9"/><ellipse rx="16" ry="5" transform="rotate(-25)"/></>:<path d="M0 0v-32l-11 17h6l-10 10h29L5-15h6L0-32"/>}
    </g>)}
    <g ref={ghost} className="forecast-ghost" opacity={view.play?.82:0} fill="currentColor">
      {dark?<><path d="M16 0L-10-9L-5 0L-10 9Z" fill="#ffead2"/><path className="forecast-flame" d="M-8-3L-38 0L-8 3" opacity=".8"/></>:
        <g stroke="currentColor" strokeWidth="3" strokeLinecap="round"><path fill="none"/><path d="M-5-13L-3-26H3L6-13ZM-3-24L9-17L10-23M10-25L13 0"/><circle cy="-32" r="4"/><path d="M-9-35L1-41L10-35Z"/></g>}
    </g>
  </g>;
}
