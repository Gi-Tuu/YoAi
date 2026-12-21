import { sceneFrames } from "../lib/sceneFrames";
import { useId, useLayoutEffect, useRef } from "react";
import "./SendMark.css";

interface Props {
  dark:boolean; busy:boolean; motion:boolean; canSend:boolean; queueBurst:number;
  onSend:()=>void; onStop:()=>void;
}
const tau=Math.PI*2;
const smooth=(x:number)=>x*x*(3-2*x);
const clamp=(x:number)=>Math.max(0,Math.min(1,x));
// Keep a single continuous silhouette. The sides bow outward as the tips pull in.
const samples=Array.from({length:96},(_,i)=>{
  const t=i*tau/96;
  const r=8.25/Math.cos((t+1e-6)%(tau/3)-Math.PI/3);
  return {x:Math.sin(t),y:-Math.cos(t),r};
});
function outline(p:number,dark:boolean) {
  return samples.map(({x,y,r})=>{
    const radius=r+((dark?8.25:10.8)-r)*p+1.6*Math.sin(Math.PI*p);
    return (24+radius*x).toFixed(2)+","+(24+radius*y+2*(1-p)).toFixed(2);
  }).join(" ");
}
// Every spark retains its destination. Half trace the edges, half fill the face.
const sparks=samples.map(({x,y,r},i)=>{
  const depth=i%2 ? Math.sqrt((i*.618034)%1) : 1;
  return {tx:x*r*depth,ty:y*r*depth+2,angle:i*2.39996,
    reach:16+10*((i*.3763)%1),delay:(i%7)*.014};
});
function drawNova(group:SVGGElement,t:number){
  const paths=["","",""];
  sparks.forEach(({tx,ty,angle,reach,delay},i)=>{
    const fly=clamp((t-.065-delay*.55)/.32);
    const gather=smooth(clamp((t-.32-delay)/.46));
    const radius=2+(reach-2)*(1-(1-fly)**3);
    const a=angle+.38*fly+.82*gather;
    const x=24+radius*Math.cos(a)*(1-gather)+tx*gather;
    const y=24+radius*Math.sin(a)*(1-gather)+ty*gather;
    paths[i%3]+="M"+x.toFixed(2)+" "+y.toFixed(2)+"h.01";
  });
  paths.forEach((path,i)=>group.children[i]!.setAttribute("d",path));
}
const stars=[[10,19,2.2],[36,21,2.6],[16,10,1.7],[30,38,1.9],[7,31,1.3],
  [40,29,.85],[17,37,.72],[30,11,.8],[12,24,.6],[23,40,.6]] as const;
function StarField(){
  return <g className="send-dark-stars" fill="#ffe7bb">
    {stars.map(([x,y,r],i)=><g key={i} transform={`translate(${x} ${y}) scale(${r})`}>
      <g className="star-glint" style={{animationDelay:-(i*.87)+"s",animationDuration:(2.1+i%4*.53)+"s"}}>
        {i<5?<path d="M0-1Q.1-.12 1 0Q.1.12 0 1Q-.1.12-1 0Q-.1-.12 0-1"/>:<circle r=".9"/>}
      </g>
    </g>)}
  </g>;
}
export function SendStopControls({dark,busy,motion,canSend,queueBurst,onSend,onStop}:Props) {
  const key=useId().replace(/:/g,"");
  const svg=useRef<SVGSVGElement>(null);
  const shape=useRef<SVGPolygonElement>(null);
  const nova=useRef<SVGGElement>(null);
  const orbit=useRef<SVGGElement>(null);
  const state=useRef({p:busy?1:0,angle:0,burst:queueBurst,until:0,boost:0,elapsed:0,from:0,goal:busy?1:0});
  const theme=dark?"dark":"light";
  useLayoutEffect(()=>{
    const root=svg.current!, s=state.current;
    const reduced=!motion || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const goal=busy?1:0;
    const frames=sceneFrames(root);
    let last=performance.now();
    if(s.goal!==goal){s.elapsed=0;s.from=s.p;s.goal=goal;}
    if(s.burst!==queueBurst){s.burst=queueBurst;s.until=last+980;}
    const duration=busy?610:dark?1160:720;
    function tick(){
      const now=performance.now();
      const dt=Math.max(0,Math.min(48,now-last));
      // Preserve the intermediate contours if the first paint stalls.
      s.elapsed=Math.min(duration,s.elapsed+dt);
      const t=reduced || s.from===goal?1:s.elapsed/duration;
      const burst=reduced || !busy?0:clamp((s.until-now)/980);
      const drive=smooth(clamp(burst*1.65));
      s.boost=reduced?0:s.boost+(drive-s.boost)*(1-Math.exp(-dt/66));
      const surge=s.boost;
      last=now;
      s.p=s.from+(goal-s.from)*smooth(t);
      const p=s.p;
      if(t<1 || root.dataset.settled!==String(goal) || root.dataset.themeName!==theme){
        shape.current!.setAttribute("points",outline(p,dark));
        root.dataset.settled=t===1?String(goal):"moving";
        root.dataset.themeName=theme;
        const phase=t===1 || s.from===goal ? busy?"stop":"send":busy?"enter":"finish";
        root.setAttribute("class","action-svg "+(phase==="stop"?(dark?"blackhole-art":"ink-sun-art"):phase+"-art-"+theme));
        const exploding=dark && phase==="finish";
        const fade=exploding?1-smooth(clamp(t/.16)):1;
        const solid=exploding?fade+smooth(clamp((t-.84)/.16)):1;
        root.style.setProperty("--solid",String(solid));
        root.style.setProperty("--disc",String(fade*smooth(clamp((p-.14)/.86))));
        if(exploding){
          drawNova(nova.current!,t);
          root.style.setProperty("--flash",String(smooth(clamp(t/.09))*(1-smooth(clamp((t-.09)/.19)))));
          root.style.setProperty("--debris",String(smooth(clamp(t/.1))*(1-smooth(clamp((t-.89)/.11)))));
        }
        root.style.setProperty("--mark",String(1-p));
        root.style.setProperty("--morph",String(p));
        root.style.setProperty("--scatter",String(busy?0:Math.sin(t*Math.PI)**2));
        root.style.setProperty("--radius",String(3+21*t));
      }
      const pulse=burst>0 && busy;
      if(root.parentElement!.classList.contains("is-burst")!==pulse)
        root.parentElement!.classList.toggle("is-burst",pulse);
      const orbitClass=(dark?"bh-orbit":"ink-orbit")+(pulse?(dark?" bh-burst-layer":" sun-burst-layer"):"");
      if(orbit.current!.getAttribute("class")!==orbitClass) orbit.current!.setAttribute("class",orbitClass);
      if(!reduced){
        s.angle=(s.angle+dt*(dark ? .052 : .042)*(1+7*surge)*p)%360;
        orbit.current!.setAttribute("transform","rotate("+s.angle+" 24 24)");
      }
      root.style.setProperty("--spin",s.angle+"deg");
      root.style.setProperty("--surge",String(1+.12*surge));
      if(!reduced && (busy || t<1))frames.request(tick);
    }
    tick();
    return frames.stop;
  },[busy,queueBurst,theme,dark,motion]);
  const stop=busy && !canSend;
  const label=stop?"停止":busy?"加入待发送队列":"发送";
  return <div data-motion={motion} className={"composer-actions "+(dark?"is-dark":"is-light")}>
    <button type="button" className={"action-square "+(busy?"stop":"send")} onClick={e=>{if(!stop)onSend();else if(e.detail<2)onStop();}}
      disabled={!busy&&!canSend} aria-label={label} title={stop?"停止当前任务":label}>
      <svg ref={svg} viewBox="0 0 48 48" aria-hidden="true">
        <defs>
          <radialGradient id={key+"-metal"} cx=".5" cy=".42" r=".66">
            <stop className="mark-core"/><stop offset=".58" className="mark-middle"/><stop offset="1" className="mark-edge"/>
          </radialGradient>
          <filter id={key+"-glow"} x="-80%" y="-80%" width="260%" height="260%">
            <feGaussianBlur stdDeviation="2.6"/>
          </filter>
          <radialGradient id={key+"-ring"}>
            <stop offset=".38" stopColor="#0c0908"/><stop offset=".5" stopColor="#ffda9b"/>
            <stop offset=".56" stopColor="#ef864d" stopOpacity=".74"/><stop offset="1" stopColor="#de6231" stopOpacity="0"/>
          </radialGradient>
          <linearGradient id={key+"-disc"}>
            <stop stopColor="#a63e24" stopOpacity="0"/><stop offset=".24" stopColor="#ef8d49"/>
            <stop offset=".4" stopColor="#fff5d1"/><stop offset=".65" stopColor="#f8b467"/>
            <stop offset="1" stopColor="#c34d21" stopOpacity="0"/>
          </linearGradient>
          <polygon id={key+"-shape"} ref={shape}/>
        </defs>
        <g className="mark-disc">
          {dark?<circle className="bh-halo" cx="24" cy="24" r="18" fill={`url(#${key}-ring)`}/>:<path d="M13 25C10 11 32 7 35 21M14 30Q19 38 29 34M32 32Q36 29 36 23" stroke="#ad402a" strokeWidth=".65" fill="none" strokeDasharray="12 1 2 .7"/>}
        </g>
        {dark&&<use className="send-dark-halo" href={"#"+key+"-shape"} fill="#ffd69a" filter={`url(#${key}-glow)`}/>}
        <use opacity="1" className="mark-body" href={"#"+key+"-shape"} fill={`url(#${key}-metal)`}/>
        {dark?<StarField/>:
          <path className="mark-rest" fill="#202e2b" d="M9 34.5 16 22l-5 11.4 17 .95-12 .48Zm28-2-6.1-11.6 7.5 12.4-2.6-.3ZM21 14l3-5-1 3Z"/>}
        <g className="mark-disc">
          <g>
            <g ref={orbit} fill="none" strokeLinecap="round">
              {dark?<g>
                <path fill={`url(#${key}-disc)`} d="M5 27C3 8 29 0 38 16C27 5 9 12 5 27ZM44 20C47 40 19 46 11 31C24 43 41 33 44 20Z"/>
                <circle cx="24" cy="24" r="10" stroke="#fff1be" strokeWidth="1.35" strokeDasharray="21 5 6 11 14 6"/>
                <circle cx="24" cy="24" r="13" stroke="#ffc480" strokeWidth=".8" strokeDasharray="7 14 33 28"/>
                <circle cx="24" cy="24" r="17" stroke="#ee8b51" strokeWidth=".65" strokeDasharray="25 18 4 29 12 19"/>
                <circle cx="11" cy="24" r="1" fill="#fff6cf"/>
              </g>:<g fill="#334941">
                <path d="M6 24C6 13 15 6 25 7Q10 9 8 24C7 28 6 27 6 24ZM42 22C43 34 32 42 21 40Q36 40 40 23C40 20 42 20 42 22Z"/>
                <path opacity=".6" d="M9 19Q13 8 23 9Q14 10 9 19M38 33Q34 41 23 42Q33 40 38 33"/>
                <path fill="#b63e29" d="M28 7q5 .4 10 7Q32 9 28 7M9 31q4 6 9 8Q10 37 9 31"/>
                <circle cx="5" cy="29" r=".85"/><circle cx="43" cy="17" r="1.1"/>
              </g>}
            </g>
          </g>
        </g>
        {dark?<g className="nova">
          <circle className="nova-flash" cx="24" cy="24" r="14" fill="#fff3cf" filter={`url(#${key}-glow)`}/>
          <g className="nova-sparks" ref={nova} strokeLinecap="round" fill="none">
            <path stroke="#ffae69" strokeWidth=".95"/>
            <path stroke="#ffdc96" strokeWidth="1.35"/>
            <path stroke="#fff8e3" strokeWidth="1.7"/>
          </g>
        </g>:<g className="finish-ink-dot" fill="#9d3622">
          {samples.filter((_,i)=>i%6===0).map(({x,y},i)=><circle key={i} cx={x*(.65+i%4*.1)} cy={y*(.65+i%4*.1)} r=".033"/>)}
        </g>}
      </svg>
    </button>
  </div>;
}
