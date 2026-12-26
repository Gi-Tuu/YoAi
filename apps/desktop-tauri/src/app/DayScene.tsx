import {DreamFrame} from "../components/DreamFrame";
import {memo, useId} from "react";

export function period(hour:number) {
  return hour<5 || hour>=20 ? "night" : hour<8 ? "dawn" : hour<17 ? "day" : "dusk";
}
const colors = {
  dawn:["#efbf92","#e97946","#494055"],
  day:["#a4c6bd","#b83e27","#222638"],
  dusk:["#efa66d","#bd432a","#49283a"],
  night:["#8a9eaf","#f9f1d9","#161d33"]
};
function rand(i:number) {
  const v=Math.sin(i*78.197+13)*43758.54;
  return v-Math.floor(v);
}
// Sample each ridge once. The gaps between peaks form a misty valley over the water.
function ridge(base:number, heights:number[], seed:number) {
  let d="M0 260";
  for(let x=0;x<=900;x+=2) {
    const f=x*(heights.length-1)/900, i=Math.floor(f), u=f-i;
    const y=base-heights[i]!*(1-u)-(heights[i+1]??0)*u
      +Math.sin(x*.13+seed)*3+Math.sin(x*.37)*1.6+rand(x+seed)*4;
    d+="L"+x+" "+y.toFixed(1);
  }
  return d+"V260Z";
}
const hills=[
  ridge(170,[5,18,34,26,60,43,67,100,58,42,60,35,58,92,60,72],1),
  ridge(192,[36,19,12,30,45,24,33,74,52,95,82,50,31,20,48,80,65,95,108],2),
  ridge(198,[3,17,37,21,8,23,40,68,55,36,18,9,24,62,79,104],3)
];
const sky=Array.from({length:142},(_,i)=>
  <circle key={i} cx={rand(i)*900} cy={rand(i+201)*182} r={.35+rand(i+409)**4*1.3}
    opacity={.32+rand(i+75)*.64} className={i%6===0?"today-spark":""} style={{animationDelay:-i*.31+"s"}}/>);

const stars=[[514,90],[539,62],[565,72],[589,36],[614,53],[598,88],[558,115],[528,124],[508,147],[473,121],[455,70],[496,44]] as const;

function Keepsakes({dark,growth,pine,seed}:{seed:number;dark:boolean;growth:number;pine:string}){
  return <g className="today-keepsakes" data-count={growth}>
    <g transform={dark?`rotate(${(rand(seed)-.5)*32} 535 85)`:undefined}>
    {stars.slice(0,growth).map(([x,y],i)=>{
      const prev=stars[i-1];
      if(dark)return <g key={i} className="today-grown" fill="#ffe3a4">
        {prev&&<line x1={prev[0]} y1={prev[1]} x2={x} y2={y} stroke="#ffd08a" strokeWidth=".85" opacity=".52"/>}
        <circle cx={x} cy={y} r="6" opacity=".13"/>
        <path transform={`translate(${x} ${y})`} d="M0 -5L1 -1L4 0L1 1L0 5L-1 1L-4 0L-1 -1Z"/>
      </g>;
      const shift=Math.floor(i/3);
      return <g key={i} className="today-grown" fill="#29433a">
        {i%3===0?<use href={"#"+pine} transform={`translate(${478-shift*28+rand(seed+i)*11} ${216-shift*2}) scale(${.46+rand(seed+i+10)*.57})`}/>:
          i%3===1?<g transform={`translate(${711-shift*47} ${197+shift%2*12}) scale(${.43+rand(seed+i)*.26})`}>
            <path d="M-20 0Q0 4 20 -1L14 5H-14ZM-1 -3V-27Q10 -17 12 -4Z"/>
            <path opacity=".26" d="M-27 8H24L-12 9Z"/>
          </g>:<g transform={`translate(${738+shift*18} ${210-shift*6})`}>
            <path d="M-8 0L0 -6L9 0H5V5H-5V0Z"/>
            <path className="today-smoke" d="M2 -5Q-4 -14 3 -24T1 -43Q10 -34 5 -24T2 -5" opacity=".45"/>
          </g>}
      </g>;
    })}
    {Array.from({length:Math.max(0,Math.min(growth-12,64))},(_,i)=>
      dark?<circle key={i} className="today-grown" fill="#ffe3a4" cx={419+rand(i+seed)*210} cy={38+rand(i+seed+81)*96} r="1.2"/>:
        <use key={i} href={"#"+pine} fill="#29433a" opacity=".6" transform={`translate(${330+rand(seed+i)*138} ${200+rand(seed+i)*15}) scale(${.14+rand(i)*.29})`}/>)}
    </g>
  </g>;
}

function Flight({dark,finale}:{dark:boolean;finale:boolean}) {
  return <g className="today-flight" data-finale={finale} data-kind={dark?"meteor":"birds"}>
    {dark?Array.from({length:finale?15:3},(_,i)=><g key={i} transform={`translate(${finale?491+rand(i)*426:612+i*96} ${finale?rand(i+51)*75:16+i*30}) rotate(${finale?-22-rand(i)*13:-26}) scale(${finale?.55+rand(i):1})`}>
      <g className="today-comet" style={{animationDelay:i*(finale?.22:.39)+"s"}}>
        <path d="M0 0L134 -1L0 1.6Z" fill="#ffda99" opacity=".72"/>
        <circle r="6" fill="#ffbe71" opacity=".2"/><circle r="2" fill="#fffbed"/>
      </g>
    </g>):Array.from({length:finale?13:7},(_,i)=>
      <g key={i} transform={`translate(${finale?412-Math.ceil(i/2)*21:385-i*21} ${finale?158+(i%2?1:-1)*Math.ceil(i/2)*8:182+Math.sin(i*3.7)*19})`}>
        <g className="today-bird" style={{animationDelay:i*(finale?.026:.09)+"s"}} fill="#213934">
          <g transform={`scale(${i===0?1:.48+rand(i)*.44})`}><path d="M-5 0Q0 -3 6 -1L0 1Z"/>
          <path className="today-wings" style={{animationDelay:-i*.17+"s"}} d="M0 1Q-6 -7 -16 -8Q-7 -9 -1 -3Q5 -12 13 -10Q6 -9 0 1"/></g>
        </g>
      </g>)}
  </g>
}

export const DayScene=memo(function DayScene({hour,dark,flight,growth,finale,seed}:{seed:number;growth:number;finale:boolean;hour:number;dark:boolean;flight:number}){
  const id=useId(), phase=period(hour), moon=phase==="night";
  const [tint,sun,skyColor]=colors[phase];
  const ink=dark?"#100f15":"#294d46";
  const x=660+Math.sin((hour-12)*Math.PI/12)*50;
  const y=moon?76:110-Math.cos((hour-12)*.2)*44;
  return <DreamFrame className="today-art" phase={phase}><svg width="100%" height="100%" viewBox="0 0 900 260" preserveAspectRatio="xMaxYMid slice" aria-hidden="true">
    <defs>
      <linearGradient id={id+"sky"} x2="0" y2="1">
        <stop stopColor={dark?skyColor:tint}/><stop offset=".71" stopColor={dark?"#a16a52":"#f7e7ce"} stopOpacity={dark?.44:.46}/>
        <stop offset="1" stopColor={tint} stopOpacity="0"/>
      </linearGradient>
      <radialGradient id={id+"halo"}>
        <stop stopColor={dark?"#ffbd7e":sun} stopOpacity=".6"/><stop offset="1" stopColor={tint} stopOpacity="0"/>
      </radialGradient>
      <linearGradient id={id+"mist"} x2="0" y2="1">
        <stop stopColor={ink}/><stop offset=".69" stopColor={ink} stopOpacity=".08"/>
      </linearGradient>
      <radialGradient id={id+"sunset"}>
        <stop stopColor="#ffda85"/><stop offset=".49" stopColor="#f08051" stopOpacity=".62"/>
        <stop offset="1" stopColor="#db5530" stopOpacity="0"/>
      </radialGradient>
      <path id={id+"pine"} d="M-1 0L0 -44L1 0M0 -47L-5 -38L0 -39L6 -37ZM0 -41L-9 -30L-1 -33L10 -30ZM0 -34L-13 -21L-3 -24L12 -22ZM0 -28L-16 -13L-3 -17L14 -14Z"/>
    </defs>
    <rect width="900" height="260" fill={`url(#${id}sky)`} opacity={dark?1:.64}/>
    {(dark||moon)&&<g fill={dark?"#ffe1bc":"#fff"}>{sky}</g>}
    <g transform={`translate(${x} ${y})`}>
      <circle r="122" fill={`url(#${id}halo)`}/>
      <circle r="35" fill={dark?"#ffca8f":sun}/>
      {dark?<g>
        <circle r="34.6" cx="-2" cy="2" fill={skyColor}/>
        <path d="M-34 7A35 35 0 0 0 31 14Q9 42 -34 7" fill="#161317" opacity=".48"/>
        <g transform="rotate(-19)" fill="none" stroke="#f5c895">
          <path opacity=".65" d="M-34 -10C-91 -9 -94 11 0 11S91 -9 34 -10"/>
          <circle cx="-47" cy="9" r="2.6" fill="#ffe3ae"/>
        </g>
      </g>:<circle r="36" fill="none" stroke={sun} strokeDasharray="22 4 8 1 29 2 2 4" opacity=".58"/>}
    </g>
    {flight>0&&finale&&!dark&&<g key={"glow"+flight} className="today-sunset">
      <ellipse cx="645" cy="118" rx="390" ry="151" fill={`url(#${id}sunset)`}/>
      {[0,1,2,3].map(i=><ellipse key={i} cx={550+i*65} cy={86+i*14} rx={190-i*15} ry={8+i*2} fill={`url(#${id}sunset)`} opacity=".63"/>)}
    </g>}
    {hills.map((d,i)=><path key={i} d={d} opacity={.33+i*.23} fill={`url(#${id}mist)`}/>)}
    <g className="today-haze" fill={dark?"#f8b98f":"#fff"} opacity={dark?.11:.53}>
      <path d="M331 144Q455 132 633 151Q496 145 331 144M606 128Q727 118 862 120Q730 120 606 128M471 172Q678 159 782 177Z"/>
    </g>
    {Array.from({length:27},(_,i)=><ellipse key={i} cx={x+rand(i)*74-37} cy={187+i*2.3} rx={rand(i+20)*44} ry=".8" fill={dark?"#eab580":sun} opacity={.5-i*.017}/>)}
    <g fill={ink}>
      <path d="M0 260V180Q173 163 324 192T554 215L283 221V260ZM680 228Q757 215 801 190T900 139V260H620Z"/>
      {Array.from({length:32},(_,i)=><use key={i} href={"#"+id+"pine"} transform={`translate(${759+4.7*i} ${216-i*2.1}) scale(${.18+rand(i)*i*.052})`}/>)}
      <path d="M532 198Q556 202 579 196L573 202H539ZM549 198L551 188L554 198ZM546 189L552 185L557 189ZM552 191L570 206L551 193"/>
    </g>
    <Keepsakes seed={seed} growth={growth} dark={dark} pine={id+"pine"}/>
    {flight>0&&<Flight key={flight} dark={dark} finale={finale}/>}
  </svg></DreamFrame>
});
