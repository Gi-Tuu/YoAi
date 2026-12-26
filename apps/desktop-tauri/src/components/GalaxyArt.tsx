import {DreamFrame} from "./DreamFrame";
import {memo} from "react";
import type { Point } from "../lib/lineage";

function hash(key:string){
  let h=37;
  for(const char of key)h=(Math.imul(h,31)+char.charCodeAt(0))>>>0;
  return h;
}
function noise(i:number){const v=Math.sin(i*138.23+15)*4321;return v-Math.floor(v)}

const ridges=[0,1,2].map(k=>Array.from({length:241},(_,i)=>{
  const height=45+Math.sin(i*.082+k*3)*22+Math.sin(i*.24+k)*9+noise(i)*8;
  return (i*5)+","+(205+k*25-height*(.22+Math.abs(i-120)/90));
}).join(" "));

export const Sky=memo(function Sky({dark}:{dark:boolean}){
  return <DreamFrame className="atlas-air">{dark?<svg aria-hidden="true" viewBox="0 0 1100 660" preserveAspectRatio="xMidYMid slice">
    {Array.from({length:265},(_,i)=><circle key={i} cx={noise(i)*1100} cy={noise(i+779)*660}
      r={i%31?.4+noise(i+46)*.64:1.6} fill={i%4?"#ffebc8":"#cee6e8"} opacity={.18+noise(i+74)*.62}
      className={i%9?"":"atlas-twinkle"} style={{animationDelay:-i*.14+"s"}}/>)}
  </svg>:<>
    <i className="atlas-sun"/>
    <svg className="atlas-ridges" viewBox="0 0 1200 270" preserveAspectRatio="none">
      {ridges.map((ridge,i)=><polygon key={i} points={"0,270 "+ridge+" 1200,270"} opacity={.065+i*.025} fill="#38554e"/>)}
    </svg>
  </>}</DreamFrame>;
});

function Twig({seed}:{seed:number}){
  return <g fill="#304438">
    <path d="M0 0Q17 -10 31 -8Q19 -10 10 -6L14 -20L8 -5Z"/>
    {Array.from({length:8},(_,i)=><path key={i} opacity={.28+noise(i+seed)*.6}
      transform={`translate(${i*4} ${-Math.min(i*1.65,8)}) rotate(${(i%2?-45:39)+noise(i+seed)*34-14}) scale(${.62+noise(seed-i)*.62})`}
      d="M0 0Q5 -5 17 -1Q7 3 0 0"/>)}
  </g>;
}
const boughs=[
  "M-6 22Q-30 -11 -17 -44Q-3 -72 -40 -91L-76 -108L-128 -112L-170 -134L-217 -130L-168 -138L-124 -118L-85 -117L-115 -148L-143 -157L-114 -152L-74 -116L-25 -99Q8 -91 2 -46Z",
  "M-22 -61Q-6 -107 36 -115L91 -121L139 -158L182 -161L217 -186L184 -157L140 -152L111 -126L170 -123L199 -134L170 -119L100 -119L69 -107Q11 -102 -8 -45Z",
  "M-5 -81L-28 -137L-17 -174L-50 -205L-74 -210L-50 -209L-22 -189L-19 -216L10 -244L-15 -214L-13 -184L-2 -172L47 -201L85 -200L48 -197L-9 -158L-13 -134L15 -96Z"
];
export const OldTree=memo(function OldTree(){
  return <g className="atlas-tree" fill="#24362f" aria-hidden="true">
    <ellipse cx="0" cy="76" rx="127" ry="6" opacity=".09"/>
    <path d="M-145 78Q-91 73 -63 63L-95 64Q-28 57 -22 18C-20 -14 -54 -18 -24 -62L-4 -89L8 -61C-20 -19 43 -11 11 39Q17 60 84 62L60 66L121 79Q58 74 23 65L40 78L-9 68L-78 80L-41 67Z"/>
    {boughs.map(d=><path key={d} d={d}/>)}
    <path fill="#f4f2de" opacity=".58" d="M-45 66Q-5 44 -16 9Q-4 47 -45 66M-7 61Q23 14 -7 -22Q18 6 9 34ZM-27 -20Q-37 -43 -11 -67Q-31 -43 -27 -20M-84 -113L-31 -99L-43 -100Z"/>
    {Array.from({length:65},(_,i)=><ellipse key={i} cx={noise(i)*218-110} cy={72+noise(i+8)*9} rx={noise(i+412)*7} ry=".7" opacity={noise(i+123)*.42}/>)}
    {[[-201,-133],[-165,-136],[-115,-151],[-84,-117],[-45,-205],[-16,-215],[4,-239],[48,-199],[90,-120],[136,-156],[171,-121],[184,-161],[207,-180],[-31,-89]].map(([x=0,y=0],i)=>
      <g key={i} transform={`translate(${x} ${y}) scale(${x<0?-1:1} 1)`}>
        <Twig seed={i*78}/><g transform="rotate(-54) scale(.83)"><Twig seed={i*51}/></g>
      </g>)}
    <path className="atlas-fall" d="M0 0Q4 -6 13 -5Q10 1 0 0" fill="#926c32"/>
  </g>;
});

export function Link({from,to,dark}:{from:Point;to:Point;dark:boolean}){
  const x=to.x-from.x,y=to.y-from.y;
  if(dark)return <path d={`M${from.x} ${from.y}q${x*.48-y*.16} ${y*.48+x*.16} ${x} ${y}`} className="atlas-link"/>;
  const bend=x*.32+(x<0?14:-14), split=y*.55;
  return <g transform={`translate(${from.x} ${from.y})`} fill="#293933" opacity={to.items[0]!.lifecycle==="retired"?.52:.94}>
    <path d={`M-5 -6 Q${-bend*.28} ${split} ${bend} ${split} T${x} ${y} Q${x*.83} ${split+6} ${bend} ${split+6} Q${-bend*.28+10} ${split} 5 -6Z`}/>
    <path d={`M0 0 Q${-bend*.28-4} ${split-2} ${bend} ${split-2} Q${x*.85} ${split} ${x} ${y}`} stroke="#27342b" strokeWidth=".8" strokeDasharray="17 2 1 3" fill="none"/>
    <g transform={`translate(${bend} ${split}) scale(${x<0?-.65:.65} .65)`}>
      {to.items[0]!.lifecycle==="retired"?<path d="M0 0L15 -22L12 -33L17 -22L31 -26L16 -20L2 1Z"/>:<Twig seed={Math.abs(x)}/>}
    </g>
  </g>;
}

export function Bud({state,root}:{state:string;root:boolean}){
  if(root)return <g><rect x="-19" y="-19" width="38" height="38" fill="#aa3927" rx="5" transform="rotate(-6)"/>
    <rect x="-16" y="-16" width="32" height="32" rx="3" fill="none" stroke="#fff5d6" transform="rotate(-6)"/>
    <path d="M-1 11Q-6 -4 10 -11Q10 -1 1 0L-1 11M-2 1Q-11 2 -11 -7Q-5 -7 -2 1" fill="#fff5d6"/></g>;
  if(state==="retired")return <path fill="#735847" d="M-2 5L-8 -13L-20 -20L-7 -16L-9 -27L-4 -14L1 -5L11 -15L14 -26L14 -15L23 -17L12 -12L1 6Z"/>;
  return <g className="atlas-bloom">
    <path fill="#406049" d="M1 6Q9 -5 25 0Q15 10 1 6M-3 5Q-13 10 -25 -2Q-12 -5 -3 5"/>
    {state==="candidate"?<g transform="rotate(21)">
      <path fill="#8a4737" d="M0 6Q-15 -5 -3 -20Q11 -17 8 -7L0 6"/>
      <path fill="#df9071" d="M-3 -20Q-8 -10 0 2Q2 -16 6 -16Z"/>
      <path fill="#425740" d="M0 8L-11 -5L0 1L10 -6Z"/>
    </g>:<g transform="translate(0 -7)">
      {Array.from({length:5},(_,i)=><path key={i} transform={`rotate(${i*72})`} opacity=".92" fill={state==="active"?"#b73929":"#c88b38"}
        d="M0 2C-16 -3 -9 -21 -1 -16C4 -22 14 -7 0 2"/>)}
      <circle r="4" fill="#fad996"/>
    </g>}
  </g>;
}

export function Planet({point,index,prefix}:{point:Point;index:number;prefix:string}){
  const node=point.items[0]!,seed=hash(node.id),id=prefix+index;
  const sun=!node.parent_id, retired=node.lifecycle==="retired", cloud=node.lifecycle==="candidate";
  const size=sun?36:19+seed%6;
  const color=sun?"#ffab48":retired?"#877f78":cloud?"#d39b8a":["#cc8259","#739da8","#9994b3","#93ac85","#c79264"][seed%5]!;
  return <g>
    <defs>
      <radialGradient id={id+"body"} cx=".29" cy=".24" r=".8">
        <stop stopColor={sun?"#fffce4":"#fff2dc"}/><stop offset=".43" stopColor={color}/>
        <stop offset=".82" stopColor={sun?"#ff9432":"#35272b"}/><stop offset="1" stopColor={sun?"#ffdb91":"#120f14"}/>
      </radialGradient>
      <radialGradient id={id+"air"}><stop stopColor={color} stopOpacity=".74"/><stop offset="1" stopColor={color} stopOpacity="0"/></radialGradient>
      <clipPath id={id+"edge"}><circle r={size}/></clipPath>
    </defs>
    <circle fill={`url(#${id}air)`} r={size*(sun?3.1:2)} opacity={retired?.14:.73}/>
    {cloud&&<g className="atlas-drift">{Array.from({length:7},(_,i)=>
      <ellipse key={i} rx="44" ry="14" cy="8" transform={`rotate(${i*47})`} fill={`url(#${id}air)`} opacity=".52"/>)}</g>}
    <circle r={size} fill={`url(#${id}body)`} opacity={cloud?.51:1}/>
    <g clipPath={`url(#${id}edge)`} transform={`rotate(${seed%62-31})`}>
      {Array.from({length:11},(_,i)=><path key={i} fill="none" stroke={i%3?"#ffe9bd":"#521d0d"}
        d={`M-40 ${i*size/5-size}q${23+seed%18} ${noise(seed+i)*16} 80 -3`} strokeWidth={1+noise(seed-i)*3} opacity={.07+noise(seed+i)*.16}/>)}
      {retired&&<path d="M-8 -25L-2 -8L-8 0L1 5L-2 25M-8 0L-24 9M1 5L24 -11" stroke="#161316" strokeWidth="3" fill="none"/>}
    </g>
    {sun?<g className="atlas-corona">{Array.from({length:64},(_,i)=><path key={i} transform={`rotate(${i*5.625})`}
      d={`M0 -35q${noise(i)*8} ${-noise(i)*15} 4 -1`} stroke="#ffb85d" fill="none" opacity={noise(i)*.65}/>)}</g>
      :retired?<path d="M26 -8l7 5 -6 4ZM17 18l9 1 -5 7ZM-22 -16l-8 2 4 -9Z" fill="#9d8f82"/>
      :node.lifecycle==="probation"||seed%3===0?<path transform="rotate(-25)" d="M-22 -6C-63 4 -17 14 29 5Q50 -1 21 -6Q58 0 32 7C-27 20 -63 2 -22 -6" fill="#ffe2b8"/>:null}
  </g>;
}
