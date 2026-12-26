import {DreamLayer} from "./DreamFrame";
import { sceneFrames } from "../lib/sceneFrames";
import {TeamScene} from "./TeamScene";
import {useMemo,useId,useLayoutEffect,useRef,useState} from "react";
import type {GoalInfo} from "../types/ipc";

import {marks,buildPath,FuturePath} from "./RoutePaths";
import type {Forecast} from "./RoutePlanner";

export function checks(g:GoalInfo){
  return (g.steps??[]).map((_,i)=>g.status==="done"||!!g.checked?.[i]);
}
export function progress(g:GoalInfo){
  return g.status==="done"?1:marks(g)[checks(g).filter(Boolean).length]!;
}
const trail="M63 277 C164 268 150 226 263 231 S373 170 491 181 S580 110 694 128 S828 55 904 72";
const orbit=27;
function rand(i:number){const a=Math.sin(i*91.51)*42618;return a-Math.floor(a)}
function range(layer:number,seed:number){
  return Array.from({length:301},(_,i)=>{
    const x=i*3.34,h=148+layer*54+34*Math.sin(x/73+layer+seed)+14*Math.sin(x/22)+6*Math.sin(x/9)+rand(i+layer+seed)*7;
    return (i?"L":"M")+x+" "+h;
  }).join("")+"V340H0Z";
}

function Pine({x,y,s}:{x:number;y:number;s:number}){
  return <g transform={"translate("+x+" "+y+") scale("+s+")"} fill="#29453d">
    <path d="M-4 0Q4-22 0-50L4-20L2 0M0-18L-15-26L0-21L14-30Z"/>
    {[0,1,2,3].map(i=><path key={i} transform={"translate("+(i%2?4:-4)+" "+(-24-i*8)+") scale("+(1-i*.15)+")"} d="M-22 2Q-15-4-10-3Q-4-8 2-4Q8-6 13-2L22 3L7 1L0 4L-11 2Z"/>)}
  </g>
}
export function GoalJourney({goal,dark,motion,preview,rest,inspect,forecast,panorama=false}:{panorama?:boolean;forecast?:Forecast|null;rest:boolean;inspect:(id:string)=>void;goal:GoalInfo;dark:boolean;motion:boolean;preview:number}){
  const seed=Array.from(goal.id).reduce((n,c)=>(n*31+c.charCodeAt(0))%997,0);
  const ranges=[0,1,2].map(layer=>range(layer,seed));
  const base=trail.replace("491 181","491 "+(165+seed%33)).replace("694 128","694 "+(113+seed%30));
  const key=JSON.stringify((goal.routes??[]).slice(1).map(({fork,lane})=>({fork,lane})));
  const paths=useMemo(()=>buildPath(base,key),[base,key]);
  const track=paths.main;
  const oldPaths=useMemo(()=>panorama?paths.history():[],[panorama,paths]);
  const rank=goal.status==="done"?(goal.steps?.length??0)+1:checks(goal).filter(Boolean).length;
  const positions=marks(goal);
  const version=goal.routes?.at(-1)?.at;
  const opened=useRef(version);
  const [adopted,adopt]=useState("");
  const turnAt=useRef(-Infinity);
  useLayoutEffect(()=>{
    if(version&&version!==opened.current&&motion){turnAt.current=performance.now();adopt(version)}
    opened.current=version;
  },[version,motion]);
  const [demoEnd,setDemoEnd]=useState(0);
  const id="peak"+useId().replace(/:/g,"");
  const paint=(n:string)=>"url(#"+id+n+")";
  const line=useRef<SVGPathElement>(null),actor=useRef<SVGGElement>(null),route=useRef<SVGPathElement>(null);
  const actual=progress(goal),count=(goal.steps?.length??0)+1;
  const [stops,setStops]=useState<{x:number;y:number;i:number}[]>([]);
  const last=goal.journey?.filter(e=>e.kind==="arrive"||e.kind==="finish"||e.kind==="undo").at(-1);
  const marker="yoai-arrival-"+goal.id;
  const [initial]=useState(()=>{
    if(panorama||!last||last.kind==="undo"||localStorage.getItem(marker)===last.at)return actual;
    return positions[Math.max(0,rank-1)]!;
  });
  const previous=useRef({p:actual,preview}),position=useRef(initial);
  const release=useRef(0);
  const [demoStop,setDemoStop]=useState(0);
  const [moving,movingTo]=useState(-1);
  const [arrival,arrive]=useState(-1);
  const [celebrate,celebration]=useState(false);
  const [landed,land]=useState(actual===1);
  useLayoutEffect(()=>{
    const path=line.current!,shape=actor.current!,ink=route.current!;
    const length=path.getTotalLength();
    const point=paths.point;
    const prefix=paths.adopted?Array.from({length:240},(_,i)=>{
      const v=point(i/240);
      return (i?"L":"M")+v.x.toFixed(2)+" "+v.y.toFixed(2);
    }):[];
    const shown=count;
    setStops(Array.from({length:shown+1},(_,k)=>{
      const i=Math.round(k*count/shown),p=point(positions[i]!);
      return {x:p.x,y:p.y,i};
    }));
    const animate=motion&&!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const demo=animate&&preview!==previous.current.preview;
    const from=demo?0:position.current,to=demo?1:actual;
    previous.current={p:actual,preview};
    const travel=animate&&from!==to?Math.min(panorama?1150:dark?2900:6100,(dark?920:580)+Math.abs(to-from)*(dark?2200:5900)):0;
    const mid=Math.max(1,Math.round(count/2)),halt=demo&&count>1?2300:0;
    const start=performance.now(),direction=to>=from?1:-1;
    let segment=0;
    setDemoStop(0);
    const frames=sceneFrames(path.ownerSVGElement??path);
    let arrived=false;
    land(!travel&&to===1);
    movingTo(travel?(demo?count:rank):-1);arrive(-1);celebration(false);
    const set=(name:string,attr:string,value:string)=>shape.querySelector("."+name)?.setAttribute(attr,value);
    function tick(now:number){
      const elapsed=Math.max(0,now-start);
      const second=!!halt&&elapsed>=travel/2+halt;
      const t=travel?Math.min(1,halt?(second?elapsed-travel/2-halt:elapsed)/(travel/2):elapsed/travel):1;
      const origin=second?positions[mid]!:from,dest=halt&&!second?positions[mid]!:to;
      if(second&&segment!==2){segment=2;arrive(-1)}
      const ease=dark?t*t*t*(10+t*(6*t-15)):t*t*(3-2*t);
      const p=origin+(dest-origin)*ease;
      position.current=p;
      const a=point(p),before=point(p-.003),after=point(p+.003);
      const slope=Math.atan2(after.y-before.y,after.x-before.x)*180/Math.PI;
      const speed=Math.sin(Math.PI*t);
      if(t<1||!arrived){
        if(paths.adopted){
          ink.setAttribute("d",p?prefix.slice(0,Math.ceil(p*240)).join("")+"L"+a.x+" "+a.y:"");
          ink.style.strokeDasharray="none";
        }else ink.style.strokeDasharray=p+" 1";
      }
      if(dark){
        // Blend between orbital tangents and the route, avoiding a jump on arrival.
        const bend=1-Math.min(1,Math.abs(p-origin)*length/90,Math.abs(p-dest)*length/90);
        const phase=(animate?now/(rest&&!travel?12500:4300):0)-Math.PI/2;
        const x=a.x+Math.cos(phase)*orbit*bend,y=a.y+Math.sin(phase)*orbit*bend;
        const tangent=phase*180/Math.PI+90;
        const heading=slope+(direction<0?180:0);
        const turn=tangent-heading-360*Math.round((tangent-heading)/360);
        const elapsedTurn=animate?Math.max(0,Math.min(1,(now-turnAt.current)/1450)):1;
        const rot=heading+turn*bend+Math.sin(Math.PI*elapsedTurn)*33;
        shape.setAttribute("transform","translate("+x+" "+y+") rotate("+rot+")");
        set("jet","transform","scale("+((rest?.04:.22)+1.7*speed)+" 1)");
      }else{
        const stride=p*length*Math.PI/13;
        const sway=Math.sin(stride)*speed;
        shape.setAttribute("transform","translate("+a.x+" "+a.y+") scale("+direction+" 1)");
        set("torso","transform","translate(0 "+(-2*Math.abs(sway))+") rotate("+(3+5*speed)+" 0 -14)");
        for(const side of [-1,1]){
          const lift=Math.max(0,Math.cos(stride)*side)*speed;
          const step=side*(3+sway*7);
          const rise=step*Math.tan(slope*Math.PI/180)*direction-5*lift;
          set(side===1?"legA":"legB","d","M0 -14L"+(step*.48+lift*4)+" "+(-7-lift*3)+"L"+step+" "+rise+"l2 0");
        }
        set("staff","transform","rotate("+(-9*sway)+" 8 -20)");
      }
      if(halt&&t===1&&!second&&segment===0){
        segment=1;release.current=(now/4300-Math.PI/2)*180/Math.PI;setDemoStop(mid);arrive(mid);
      }
      if(t===1&&!arrived&&(!halt||second)){
        arrived=true;land(to===1);
        if(!panorama&&!demo&&last)localStorage.setItem(marker,last.at);
        if(travel&&to>from){
          release.current=(now/4300-Math.PI/2)*180/Math.PI;
          arrive(demo?count:rank);celebration(to===1);
        }
      }
      if(demo&&elapsed>travel+halt+4200){
        position.current=actual;land(actual===1);setDemoEnd(x=>x+1);return;
      }
      if(t<1||demo||(dark&&animate))frames.request(tick);
    }
    tick(start);
    return frames.stop;
  },[actual,count,dark,motion,preview,demoEnd,rest,paths,adopted]);
  return <svg className="goal-journey" viewBox="0 0 1000 340" role="group" data-rest={rest} data-celebrate={celebrate} data-arrived={arrival>0} aria-label={dark?"星际远征航线":"行山路线"} data-landed={landed} data-motion={motion}>
    <defs>
      <linearGradient id={id+"sky"} x2="0" y2="1"><stop stopColor={dark?"#100f1b":"#f9f6ea"}/><stop offset="1" stopColor={dark?"#28202b":"#d9e3db"}/></linearGradient>
      <radialGradient id={id+"glow"}><stop stopColor={dark?"#da8758":"#fffefa"} stopOpacity=".52"/><stop offset="1" stopColor={dark?"#794043":"#fffefa"} stopOpacity="0"/></radialGradient>
      <radialGradient id={id+"planet"} cx=".28" cy=".22" r=".83"><stop stopColor="#ffebc8"/><stop offset=".38" stopColor="#df956e"/><stop offset=".77" stopColor="#7f545a"/><stop offset="1" stopColor="#271d2b"/></radialGradient>
    </defs>
    <g className="journey-land">
    <DreamLayer width={1000} height={340}>
      <rect width="1000" height="340" fill={paint("sky")}/>
      {dark?<g>
        <ellipse cx="550" cy="183" rx="575" ry="137" transform="rotate(-14 550 183)" opacity=".42" fill={paint("glow")}/>
        {Array.from({length:260},(_,i)=><circle key={i} cx={rand(i+seed+4)*1000} cy={rand(i+seed+332)*340} r={.3+rand(i+58)*1.25} fill="#fff0df" opacity={.25+.65*rand(i+73)}/>)}
        <circle cx="920" cy="540" r="259" fill="#181521" stroke="#ad765c" strokeWidth="2"/>
        <path d="M691 340Q840 209 1050 270" stroke="#e9b08c" opacity=".5" fill="none"/>
      </g>:<g>
        {ranges.map((d,i)=><path d={d} key={i} fill="#48685e" opacity={.115+i*.068}/>)}
        <ellipse className="journey-fog" cx="466" cy="180" rx="508" ry="82" fill={paint("glow")}/>
        <path d={track+" L1000 117V340H0L0 308Z"} fill="#749087" opacity=".39"/>
        {Array.from({length:115},(_,i)=><path key={i} d={"M"+i*9+" "+(313-i*1.74+rand(i)*48)+"l-34 77"} stroke="#1c413b" opacity={.014+rand(i+6)*.085} strokeWidth={1+rand(i)*9}/>)}
        <Pine x={21} y={302} s={1.6}/><Pine x={135} y={268} s={.75}/><Pine x={407} y={212} s={.55}/><Pine x={742} y={157} s={.8}/>
        <path d="M603 145v-25h25v21m-34-25q15 0 21-13 9 12 23 13l-10 5h-25Z" fill="none" stroke="#345148" strokeWidth="3"/>
      </g>}
    </DreamLayer>
    {!dark&&<g>
      <circle className="journey-sun" cx="771" cy="58" r="35" fill="#bf412b"/>
      <g className="journey-birds" stroke="#263f36" fill="none" strokeWidth="2">{[0,1,2,3,4].map(i=><path key={i} d={"M"+(674+i*28)+" "+(80-Math.sin(i)*12)+"q8-3 12 5 4-9 12-9"}/>)}</g>
    </g>}
    <g visibility={goal.team?"hidden":"visible"}>
    {panorama&&oldPaths.map((d,i)=><path className="old-path" key={i} d={d} stroke={dark?"#e5bd98":"#4d7054"} strokeWidth="1.8" opacity=".48" fill="none"/>)}
    {goal.expeditions?.map((team,k)=>{
      const a=paths.point(team.start),b=paths.point(team.end);
      return <g key={team.id} fill="none" stroke={dark?"#e8b77e":"#3c5f4a"} opacity={team.outcome==="retire"?.28:.72}>
        {team.branches.map((lane,j)=>{
          const dy=(j-(team.branches.length-1)/2)*Math.min(44,(b.x-a.x)*.4);
          return <path className="past-lane" key={j} d={"M"+a.x+" "+a.y+"C"+(a.x+(b.x-a.x)*.33)+" "+(a.y+dy)+" "+(b.x-(b.x-a.x)*.33)+" "+(b.y+dy)+" "+b.x+" "+b.y}
            strokeWidth="1.7" strokeDasharray={lane.done.every(Boolean)?"none":"4 5"} style={{animationDelay:k*.13+j*.09+"s"}}><title>{lane.name}</title></path>;
        })}
      </g>
    })}
    {!panorama&&paths.archived&&<path d={paths.archived} fill="none" stroke={dark?"#e5bd98":"#4d7054"} strokeDasharray="2 6" strokeWidth="2" opacity=".36"/>}
    <path ref={line} d={track} fill="none" stroke={dark?"#ecb996":"#35544b"} strokeDasharray="4 6" opacity=".65" strokeWidth="2"/>
    {adopted&&<path key={adopted} d={paths.adopted} className="route-commit" pathLength="1" fill="none" stroke={dark?"#ffc78b":"#204632"} strokeLinecap="round"/>}
    <path ref={route} d={track} fill="none" stroke={dark?"#ffd59b":"#203e37"} pathLength="1" strokeWidth="3" strokeLinecap="round"/>
    {stops.map(({x,y,i})=>{
      const sid=goal.station_ids?.[i-1]??"old-"+(i-1);
      const grown=i>0&&i<count&&(demoStop===i||goal.status==="done"||goal.checked?.[i-1]);
      const fresh=arrival===i||demoStop===i;
      const waiting=arrival<0&&i===moving;
      const artifact=goal.journey?.some(e=>e.station===sid&&e.file);
      return <g key={i} transform={"translate("+x+" "+y+")"}>
        {dark?<><circle r={orbit} stroke="#ceac95" opacity=".36" fill="none"/><circle r={i===count?17:10} fill={paint("planet")} opacity={grown||!i||landed?1:.52}/></>:
          i===count?<path d="M0 0v-42l24 7-24 8" fill="#b43926" stroke="#943722" strokeWidth="2"/>:<circle r="5" stroke="#374f48" strokeWidth="2" fill={grown?"#b4422c":"#f5f1e4"}/>}
        {grown&&!waiting&&<g key={fresh?"new":"old"} className={fresh?"fresh-site":""}>
          {dark?<g transform={"rotate("+(fresh?release.current:seed+i*41)+")"}><g className="satellite"><g className="probe"><circle cx="18" r="3.7" fill="#ffce8e" stroke="#ffecc7"/>
            <path d="M10 -2h4v4h-4zm12 0h4v4h-4z" fill="#91adc3"/></g></g></g>:
            <g transform="translate(-23 7)"><g className="sprout"><Pine x={0} y={0} s={.67+rand(seed+i)*.42}/></g></g>}
          {artifact&&(dark?<path d="M-6-36h12v9H-6zM-18-34h10v5h-10zm26 0h10v5H8z" fill="#cfb699"/>:
            <path d="M15 3v-17h21V3m-26-18 15-9 16 9Z" stroke="#4a4334" fill="#efe5c7" strokeWidth="2"/>)}
        </g>}
        {i===count&&landed&&dark&&<path className="journey-ring" d="M-15 -7.18 A34 8 0 0 0 -34 0 A34 8 0 0 0 34 0 A34 8 0 0 0 15 -7.18" transform="rotate(-21)" stroke="#ffd08e" fill="none"/>}
      </g>
    })}
    {forecast&&<FuturePath key={forecast.lane} paths={paths} fork={actual} view={forecast} dark={dark} motion={motion}/>}
    {rest&&!dark&&<g className="rest-leaves" fill="#ab6733">{Array.from({length:8},(_,i)=><path key={i} d={"M"+(105+i*110)+" "+(120+rand(i)*110)+"q2-9 13-7-5 9-13 7"}/>)}</g>}
    <g ref={actor} className="voyager" pointerEvents="none">
      {adopted&&<g key={adopted} className="branch-turn">
        {dark?<path d="M-8-5L-16-23L-4-7ZM-7 6L-16 23L-4 7Z" fill="#ffbe76"/>:
          <path d="M6-28L13-26L20-30L26-27V-16L20-19L13-15L6-17Z" stroke="#69583d" fill="#f5e5c5"/>}
      </g>}
      {dark?<><path className="jet" d="M-8-3Q-27-2-34 0Q-27 2-8 3" fill="#ffad54"/>
        <path d="M16 0L-10-10L-6 0L-10 10Z" stroke="#fff5d4" fill="#e6d8b9"/><path d="M15 0H-6L-10 10Z" fill="#936153"/><path d="M7 0L-3-3V3Z" fill="#4c687a"/></>:
        <g stroke="#20342f" strokeWidth="3.3" strokeLinecap="round" fill="none">
          <path className="legB"/><path className="legA"/>
          <g className="torso"><path d="M-3-28L-7-12H6L3-28Z" fill="#283c34"/><path d="M-8-25L-10-20" stroke="#785237" strokeWidth="6"/>
          <circle cy="-33" r="4" fill="#d4a47b"/><path d="M-10-35L0-41L11-35Z" fill="#b78046" strokeWidth="1.6"/>
          <path d="M-4-28L-14-25" stroke="#b03521"/><path className="wipe" d="M0-24L5-19L10-22"/>
          <path className="staff" d="M10-29L13 0" strokeWidth="1.7"/></g>
        </g>}
    </g>
    {celebrate&&<g className="journey-finale" pointerEvents="none">
      {dark?<><path d={track} pathLength="1" stroke="#ffe7ae" strokeWidth="3" fill="none" className="constellation"/>
        {stops.map(({x,y,i})=><circle key={i} cx={x} cy={y} r="6" fill="#fff5dc" className="ignite" style={{animationDelay:(.25+1.45*i/count)+"s"}}/>)}</>:
        <g className="cloud-break" fill={paint("glow")}>
          <ellipse cx="560" cy="215" rx="640" ry="134"/><ellipse cx="440" cy="161" rx="575" ry="111"/>
        </g>}
    </g>}
    </g>
    {goal.team&&<TeamScene team={goal.team} dark={dark} motion={motion&&!goal.paused}/>}
    </g>
    {!panorama&&!goal.team&&stops.map(({x,y,i})=>{
      const label=i===0?"起点":i===count?"完成目标":goal.steps?.[i-1];
      const event=goal.journey?.filter(e=>i===count?e.kind==="finish":e.station===(goal.station_ids?.[i-1]??"old-"+(i-1))&&e.kind==="arrive").at(-1);
      const show=()=>inspect(i===0||i===count?"all":goal.station_ids?.[i-1]??"old-"+(i-1));
      return <g key={i} transform={"translate("+x+" "+y+")"} className="stop-hit" tabIndex={0} role="button" aria-label={"查看"+label}
        onClick={show} onKeyDown={e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();show()}}}>
        <title>{label}{event?" · "+new Date(event.at).toLocaleDateString("zh-CN"):""}</title><circle r={Math.min(22,400/count)} fill="transparent"/>
      </g>
    })}
    {landed&&<g transform="translate(58 53)" pointerEvents="none"><g className="final-sign">
      {!dark&&<rect width="53" height="53" rx="4" fill="#a82b1c"/>}
      <text x={dark?0:6} y="22" fontFamily="STSong,serif" fontSize={dark?24:20} fill={dark?"#ffddab":"#fff3da"}>{dark?"星 海 留 名":"山河"}</text>
      {!dark&&<text x="6" y="44" fontFamily="STSong,serif" fontSize="20" fill="#fff3da">留名</text>}
    </g></g>}
  </svg>
}
