import {DreamFrame} from "./DreamFrame";
import {memo,useId,type CSSProperties} from "react";

function randomFor(key:string){
  let state=2166136261;
  for(const c of key)state=Math.imul(state^c.charCodeAt(0),16777619);
  return ()=>((state=(Math.imul(1664525,state)+1013904223)>>>0)/4294967296);
}
export function growth(sessions:number,knowledge:number){
  return Math.min(12,Math.floor(Math.log2(1+Math.max(0,sessions-1)+knowledge)*1.85));
}

function Pine({seed}:{seed:string}){
  const r=randomFor(seed);
  const lean=8+r()*20;
  return <g fill="currentColor" stroke="currentColor" strokeLinecap="round">
    <path d={"M-3 0 Q4 -20 -2 -37 Q-8 -57 "+lean+" -88 Q-5 -55 2 -36 Q8 -18 2 0Z"}/>
    {Array.from({length:8},(_,i)=>{
      const side=i%2?-1:1,y=-27-i*8,x=lean*Math.pow(i/8,2);
      const reach=side*(.68+r()*.4)*(43-i*3);
      return <g key={i} transform={"translate("+x+" "+y+")"}>
        <path d={"M0 0 Q"+reach*.48+" -1 "+reach+" -13"} fill="none" strokeWidth={2.6-i*.21}/>
        {Array.from({length:5},(_,k)=>{
          const cx=reach*(.52+k*.14),cy=-6-k*2-r()*4;
          return <g key={k} transform={"translate("+cx+" "+cy+")"}>
            <ellipse rx={7+r()*4} ry={2+r()*3} opacity=".82"/>
            <path d={Array.from({length:9},()=>"M0 1l"+(r()-.5)*21+" "+(-r()*8)).join("")} strokeWidth=".85"/>
          </g>;
        })}
      </g>;
    })}
  </g>;
}

export const ProjectVista=memo(function ProjectVista({seed,dark,level,motion,previous={},decisions=0,links=0,rings=Math.min(3,Math.floor(level/2))}:{
  previous?:{level?:number;rings?:number;decisions?:number;links?:number};decisions?:number;links?:number;rings?:number;
  seed:string;dark:boolean;level:number;motion:boolean
}){
  const id="vista"+useId().replace(/:/g,"");
  const r=randomFor(seed);
  const hue=Math.floor(r()*360),cx=388+Math.floor(r()*44),cy=104+r()*24;
  const tilt=-27+r()*49;
  const paint=(name:string)=>"url(#"+id+name+")";
  const mountain=(layer:number)=>{
    const points=Array.from({length:151},(_,i)=>{
      const x=i*4,base=115+layer*29;
      return [x,base+28*Math.cos(x/47+layer)+11*Math.sin(x/19)+7*Math.sin(x/7)
        -Math.max(0,1-Math.abs(x-385+layer*32)/142)*(58-layer*11)+r()*9];
    });
    const d="M"+points.map(p=>p.join(" ")).join("L")+"V265H0Z";
    return <g key={layer}>
      <path d={d} fill={paint("wash")} opacity={.29+layer*.15}/>
      {points.map(([x,y],i)=>i%2===0&&<path key={i} d={"M"+x+" "+y+"l-"+(r()*23)+" "+(12+r()*42)}
        stroke="currentColor" opacity={.06+r()*.12} strokeWidth={.8+r()*2}/>)}
    </g>;
  };
  return <DreamFrame className="project-vista" motion={motion}><svg viewBox="0 0 600 240" preserveAspectRatio="xMaxYMid slice" aria-hidden="true" data-motion={motion}>
    <defs>
      <linearGradient id={id+"wash"} x2="0" y2="1"><stop stopColor="currentColor"/><stop offset=".85" stopColor="currentColor" stopOpacity="0"/></linearGradient>
      <radialGradient id={id+"planet"} cx=".25" cy=".18" r=".87">
        <stop stopColor={"hsl("+hue+" 68% 86%)"}/><stop offset=".4" stopColor={"hsl("+hue+" 38% 53%)"}/>
        <stop offset=".79" stopColor={"hsl("+hue+" 28% 20%)"}/><stop offset="1" stopColor="#151319"/>
      </radialGradient>
      <clipPath id={id+"clip"}><circle r="66"/></clipPath>
    </defs>
    {dark?<g>
      {Array.from({length:106},(_,i)=><circle key={i} cx={r()*600} cy={r()*240} r={.35+r()*1.15}
        fill={i%4?"#fff0d5":"#e0c3a5"} opacity={.22+r()*.72} className={i%5===0?"vista-star":""} style={{animationDelay:-r()*6+"s"}}/>)}
      <g transform={"translate("+cx+" "+cy+") rotate("+tilt+")"}>
        <g className="vista-near">
          <circle r="66" fill={paint("planet")} stroke="#ffdbb1" strokeOpacity=".38" strokeWidth=".8"/>
          <g clipPath={paint("clip")}>
            {Array.from({length:40},(_,i)=><path key={i} d={"M-78 "+(i*3.5-68)+"q77 18 156 -6"}
              fill="none" stroke={i%3?"#fff5de":"#150e1a"} strokeWidth={.55+r()*5} opacity={.025+r()*.07}/>)}
          </g>
          {Array.from({length:rings},(_,i)=>{
            const a=109+i*19,b=20+i*4;
            const start=a*Math.sqrt((66*66-b*b)/(a*a-b*b));
            const edge=b*Math.sqrt(1-start*start/(a*a));
            return <path className="vista-ring" data-new={i>=(previous.rings??0)} key={i} pathLength={1} fill="none" stroke="#f5c998" opacity={.84-i*.2}
              strokeWidth={i===0?3:1.2} d={"M-"+start+" -"+edge+" A"+a+" "+b+" 0 0 0 -"+a+" 0 A"+a+" "+b+" 0 0 0 "+a+" 0 A"+a+" "+b+" 0 0 0 "+start+" -"+edge}/>;
          })}
        </g>
        {links>0&&<ellipse rx="126" ry="94" stroke="#fddcbb" strokeDasharray="2 6" fill="none" opacity=".47"/>}
        {Array.from({length:Math.min(6,Math.ceil(level/2))},(_,i)=><g key={i} className="vista-orbit" style={{animationDuration:42+i*13+"s"}}>
          <g transform={"rotate("+(i*137+18)+")"}>
            {motion&&i>=Math.ceil((previous.level??0)/2)&&<g transform={"translate("+(90+i*9)+" 0)"}>
              {Array.from({length:24},(_,j)=><circle key={j} className="moon-dust" fill={j%3?"#ffddba":"#fff"}
                r={.45+(j%5)*.23} style={{"--bearing":(j*137)+"deg","--radius":(15+(j*17)%35)+"px",
                  animationDelay:(j%7)*39+"ms"} as CSSProperties}/>)}
            </g>}
            <circle className="vista-moon" data-new={i>=Math.ceil((previous.level??0)/2)} cx={90+i*9} r={4+i%3*2} fill={paint("planet")} stroke="#fedbb2" strokeWidth=".65"/></g>
        </g>)}
      </g>
    </g>:<g>
      <circle cx={cx-62} cy={cy-49} r={21+r()*10} fill="#b94129" opacity=".88"/>
      {[0,1,2].map(mountain)}
      <g className="vista-birds" stroke="currentColor" strokeWidth="1.5" fill="none">
        <path d="M195 60q8-2 13 4 4-8 12-8m8-11q6 0 9 4 2-5 8-6m-30 31 7 2 5-4"/>
      </g>
      <g className="vista-near">
        <path fill="currentColor" opacity=".86" d="M177 240L241 221 303 214 327 203 382 204 411 183 448 181 487 168 531 174 560 159 600 153V252Z"/>
        {links>0&&<path d="M492 240 Q406 218 501 199 T524 167" fill="none" stroke="#eee6d4" strokeWidth="3" opacity=".68"/>}
        {decisions>0&&<g fill="currentColor" transform="translate(522 166)">
          <path d="M-13 0v-17h2V0H8v-17h2V0h6v3h-33V0ZM-22-20Q-10-18 0-30Q8-19 22-20L15-16H-16Z"/>
          <circle cy="-31" r="1.8" fill="#ab432f"/>
        </g>}
        {Array.from({length:level},(_,i)=>{
          const x=268+((i*151+Math.floor(r()*22)+138)%307);
          const y=217-(x-268)*.18+9;
          return <g key={i} transform={"translate("+x+" "+y+") scale("+(i===0?1.12:.34+r()*.55)+")"}>
            <g className="vista-pine" data-new={i>=(previous.level??0)} style={{animationDelay:Math.min(i*90,600)+"ms"}}><Pine seed={seed+i}/></g>
          </g>;
        })}
      </g>
    </g>}
  </svg></DreamFrame>;
});
