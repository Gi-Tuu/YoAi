import {memo,useEffect,useId,useRef,useState,type CSSProperties} from "react";
import {invoke} from "@tauri-apps/api/core";
import type {UpdateState} from "../lib/updater";
import "./updateScene.css";

export function useArrival(ready:boolean){
  const [version,set]=useState("");
  useEffect(()=>{
    if(!ready)return;
    let timer=0,alive=true;
    const check=()=>{
      if(document.hidden||document.body.classList.contains("window-motion")){
        timer=window.setTimeout(check,160);return;
      }
      void invoke<string|null>("take_update_arrival").then(v=>{
        if(alive&&typeof v==="string"&&v){
          set(v);timer=window.setTimeout(()=>set(""),5600);
        }
      }).catch(()=>{});
    };
    timer=window.setTimeout(check,400);
    return ()=>{alive=false;clearTimeout(timer)};
  },[ready]);
  return version;
}
function particles(x:number,y:number,space:boolean){
  return <g transform={"translate("+x+" "+y+")"}>{Array.from({length:32},(_,i)=>{
    const angle=(i*2.4),reach=26+(i*67)%130;
    const dx=Math.cos(angle)*reach*(space?2:1),dy=space?Math.sin(angle)*reach*.6:-Math.abs(Math.sin(angle))*(18+i%7*11);
    return <g key={i}>
      <circle className="us-grain" style={{"--dx":dx+"px","--dy":dy+"px",animationDelay:(space?.86:.56)+i%5*.012+"s"} as CSSProperties}
        r={.8+i%4*.58} fill={space?(i%3?"#ffc178":"#fff7dd"):(i%3?"#285e58":"#fffdf1")}/>
    </g>
  })}</g>;
}
const Landscape=memo(function Landscape(){
  return <>
    <rect width="780" height="130" fill="#f3f1e6"/>
    <circle cx="548" cy="39" r="22" fill="#bd432d"/>
    {[0,1,2].map(k=><path key={k} fill="#41675b" opacity={.085+k*.052}
      d={Array.from({length:261},(_,i)=>(i?"L":"M")+i*3+" "+(49+16*k+16*Math.sin(i*.052+k*3)+7*Math.sin(i*.15)+3*Math.sin(i*9.31))).join("")+"V130H0Z"}/>)}
    <path d="M0 92Q320 83 780 93V130H0Z" fill="#cedcd3"/>
    {Array.from({length:27},(_,i)=><path className="us-river" key={i} style={{animationDelay:-i*.47+"s"}} d={"M"+(i*127%734)+" "+(96+i*7%33)+"q25 -2 51 0"} fill="none" stroke={i%3?"#fffefa":"#517369"} opacity=".55"/>)}
    <path d="M0 67L49 66L70 73L114 76L112 89L95 94L88 114L58 119L42 130H0ZM780 62L719 71L664 76L669 87L681 93L690 120L740 130H780Z" fill="#3a5147"/>
    <path d="M0 83L85 88L55 99L38 122L0 130M780 81L695 87L729 111L780 126" fill="#263d39"/>
    {[28,63,738,762].map((x,i)=><g key={x} transform={"translate("+x+" 74) scale("+(i%2?.72:1)+")"} fill="#273e38">
      <path d="M-2 0L1-55L3 0M0-54l-17 12 15-2-22 15 21-2-22 16 26-6 21 4-18-14 15 3-17-16 13 3Z"/></g>)}
    {[0,1,2,3,4].map(i=><g key={i} transform={"translate("+(572+i*27)+" "+(53-i%3*9)+")"}>
      <path className="us-goose" style={{animationDelay:.57+i*.045+"s"}} d="M-10-3Q-4-5 0 1Q4-6 11-5" stroke="#263d37" strokeWidth="1.8" fill="none"/></g>)}
  </>;
});

function Bridge({p,arrived,finish}:{p:number;arrived:boolean;finish:boolean}){
  const boards=arrived?32:Math.min(31,Math.floor(p*32));
  const x=arrived?77:finish?615:Math.min(615,77+p*545);
  return <>
    <Landscape/>
    <g className="us-bridge">
      {Array.from({length:32},(_,i)=><g key={i} transform={"translate("+(102+i*17.6)+" 79)"}>
        {i<boards||finish?<g className={finish&&i===31?"us-cap":"us-board"}>
          {i%4===0&&<path d="M3 2L1 39H6L8 2M5 21L25 3" stroke="#48382c" fill="#604d39" strokeWidth="2"/>}
          <path d="M-1 1L2-4H19L17 2V7H-1Z" fill={i%2?"#9e6d42":"#ae8057"} stroke="#513b29"/>
          <path d="M0 1H17V6H0" fill="#533d2e"/>
          {i%3===0&&<path d="M3-3v-13h3v13M4-13h-53" fill="#4a3a2c" stroke="#594532" strokeWidth="2"/>}
        </g>:null}
      </g>)}
    </g>
    <g transform={"translate("+x+" 75)"}><g className="us-artisan" fill="#213c37" stroke="#213c37" strokeLinecap="round">
      <g className="us-stride"><path d="M-2-14L-8 0M2-14L8 0" strokeWidth="5" fill="none"/></g>
      <g className="us-body">
        <path d="M-7-14L-6-33Q1-38 7-30L9-13Z"/><path d="M-7-18L8-20" stroke="#c09259" strokeWidth="3"/>
        <path d="M-6-30Q-14-35-18-28L-10-28L-18-24L-5-26" fill="#ad3525" stroke="none"/>
        <circle cx="1" cy="-39" r="6.4" fill="#d7ae76"/>
        <path d="M-15-40L0-51L17-43Q6-40-15-40" fill="#b99051" strokeWidth="1.8"/>
        <path d="M-3-46L4-43M-8-43L-5-43" stroke="#e5c086"/>
        <g className="us-arm">
          <path d="M5-28L13-20L21-21" strokeWidth="6" fill="none"/>
          <g className="us-hammer"><path d="M16-23L39-8" stroke="#634327" strokeWidth="4"/>
            <path d="M38-16L47-10L39 2L30-4Z" fill="#27312f"/><path d="M38-15L46-10" stroke="#cfb58b" strokeWidth="2"/></g>
        </g>
      </g>
    </g></g>
    {finish&&<>{particles(654,79,false)}<g transform="translate(652 81)"><ellipse className="us-shock" rx="9" ry="3" fill="none" stroke="#285c52"/></g>
      <g transform="translate(542 40)"><g className="us-seal"><rect x="-19" y="-19" width="38" height="38" rx="3" fill="#ac3320"/><rect x="-16" y="-16" width="32" height="32" stroke="#fff4d7" fill="none"/><text y="8" fontSize="24" textAnchor="middle" fill="#fff4d7" fontFamily="STSong,serif">成</text></g></g></>}
  </>;
}

const Space=memo(function Space({arrived}:{arrived:boolean}){
  return <>
    <rect width="780" height="130" fill="#16151b"/>
    {Array.from({length:109},(_,i)=><circle key={i} cx={i*143.73%780} cy={i*i*37.3%130} r={i%6===0?1.25:.65} opacity={.23+i%7*.1} fill="#ffe0ae"/>)}
    {arrived?<g transform="translate(620 77) rotate(-18)">
      <ellipse rx="119" ry="23" fill="none" stroke="#eda976" opacity=".6"/>
      <circle r="50" fill="#d99167"/><circle cx="8" cy="5" r="48" fill="#432c31"/>
      <path d="M-119 0A119 23 0 0 0 119 0" fill="none" strokeWidth="2" stroke="#ffc68c"/>
    </g>:<g className="us-dock" stroke="#65534a" fill="none">
      {[0,1].map(i=><g transform={i?"translate(0 130) scale(1 -1)":""} key={i}>
        <path d="M70 3L127 19H653L710 3M116 16H666M174 19L197 31H251L267 19M513 19L529 31H583L605 19"/>
        {Array.from({length:24},(_,k)=><path key={k} d={"M"+(134+22*k)+" 15l6-7h9l5 7"} strokeWidth="2"/>)}
      </g>)}
    </g>}
  </>;
});
function Starship({p,arrived,finish}:{p:number;arrived:boolean;finish:boolean}){
  const clip="ship"+useId().replace(/:/g,"");
  return <>
    <Space arrived={arrived}/>
    <defs><clipPath id={clip}><rect x="114" y="0" width={560*p} height="130"/></clipPath></defs>
    <g className="us-ship"><g className="us-engine">
      <path d="M153 51H-500V79H153Z" fill="#e47b3c" opacity=".5"/>
      <path d="M150 56L-420 65L150 74Z" fill="#fff3c4"/></g>
      <path d="M137 61L178 47H382L506 54L602 57L667 65L602 73L506 76L382 83H178L137 69Z" fill="#231f26" stroke="#805f46" strokeDasharray="5 4"/>
      <g clipPath={"url(#"+clip+")"}>
        <path d="M136 45L263 32L336 49L476 47L602 57L667 65L602 73L476 83L336 81L263 98L136 85L170 65Z" fill="#b89474" stroke="#e4c6a0"/>
        <path d="M145 81L323 72L476 78L303 89L264 98Z" fill="#493c40"/>
        <path d="M147 49L251 36L289 44L174 55Z" fill="#f1ddbb"/>
        <path d="M145 59L410 49L582 57L635 65L582 73L410 81L145 71Z" fill="#645054" stroke="#efc39c"/>
        {Array.from({length:17},(_,i)=><g key={i} transform={"translate("+(162+i*22)+" 65)"}>
          <path d="M0-8L7-11H18L14 10H0Z" fill={i%3?"#967e73":"#c5ad91"} stroke="#362d35"/>
          <rect className="us-port" style={{animationDelay:(.18+i*.023)+"s"}} width="9" height="3" x="4" y="-2" fill="#ffbd78"/></g>)}
        <path d="M526 56L585 59L616 65H535Z" fill="#bdd9d9"/>
        {[48,66,84].map(y=><g key={y} transform={"translate(142 "+y+")"}><path d="M-9-7L48-5L72 0L48 6L-9 7Z" fill="#372d34" stroke="#b49476"/><rect x="-10" y="-6" width="6" height="12" rx="2" fill="#ffc27c"/></g>)}
      </g>
    </g>
    {!arrived&&[0,1,2].map(i=><g key={i} transform={"translate("+Math.min(666,129+p*520-i*48)+" "+(i===1?101:33)+")"}>
      <g className={"us-drone d"+i}><path d="M-15-5H-6L0 0L6-5H15V5H6L0 0L-6 5H-15Z" fill="#a3bec6"/>
        <circle r="7" fill="#40333a" stroke="#ffe5b7"/><circle r="3" fill="#ffae5b"/>
        <g className="us-weld" transform={i===1?"scale(1 -1)":""}><path d="M0 6L7 23" stroke="#9bddee"/><path d="M3 19l9 8m-2-10L0 27m4-4h9" stroke="#ffcb75" strokeWidth="2"/></g>
      </g>
    </g>)}
    {finish&&<><g transform="translate(132 65)"><circle className="us-core" r="14" fill="#fff1c5"/><circle className="us-shock" r="10" fill="none" stroke="#ffdfae"/></g>{particles(130,65,true)}</>}
  </>;
}

export function UpdateScene({state,dark,motion}:{state:UpdateState;dark:boolean;motion:boolean}){
  const arrived=!!state.arrival,finish=state.phase==="installing"&&!arrived,failed=state.phase==="error";
  const reduced=!motion||!!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  const target=finish||arrived?1:Math.min(.99,Math.max(0,(state.percent??0)/100));
  const [p,set]=useState(target);
  const pos=useRef(target);
  const [still,rest]=useState(false);
  useEffect(()=>{
    if(reduced||finish||arrived||failed||target<pos.current){pos.current=target;set(target);return}
    let frame=0;
    const tick=()=>{const gap=target-pos.current;pos.current=Math.abs(gap)<.001?target:pos.current+gap*.19;set(pos.current);if(pos.current!==target)frame=requestAnimationFrame(tick)};
    tick();return ()=>cancelAnimationFrame(frame);
  },[target,reduced,finish,arrived,failed]);
  useEffect(()=>{
    rest(false);const timer=setTimeout(()=>rest(true),1500);return ()=>clearTimeout(timer);
  },[state.percent,state.received]);
  useEffect(()=>{
    if(!finish||!state.ticket)return;
    const ack=()=>{void invoke("updater_scene_done",{ticket:state.ticket}).catch(()=>{})};
    if(reduced||document.hidden){ack();return}
    const timer=setTimeout(ack,1900);return ()=>clearTimeout(timer);
  },[finish,state.ticket,reduced]);
  const stage=arrived?"arrival":finish?"finish":failed||still||state.percent==null?"rest":"build";
  return <div className="update-scene" data-world={dark?"space":"ink"} data-stage={stage} data-animate={!reduced}
    role="status" aria-label="自动更新">
    <div className="us-frame" role="progressbar" aria-label="更新下载进度" aria-valuenow={finish||arrived?100:state.percent}>
      <svg viewBox="0 0 780 130" aria-hidden="true">
        {dark?<Starship p={finish||arrived?1:p} arrived={arrived} finish={finish}/>:<Bridge p={p} arrived={arrived} finish={finish}/>}
      </svg>
    </div>
    <div className="us-info"><strong>{arrived?"更新成功 v"+state.arrival:finish?"验签通过 · 100%":failed?"更新未完成":"正在下载 v"+(state.info?.version??"")+(typeof state.percent==="number"?" · "+state.percent+"%":"…")}</strong>
      <span>{arrived?(dark?"已抵达新星域":"新桥已通行"):finish?"正在安装，随后自动重启":failed?"工程暂停":state.percent===99?"等待校验 · 请勿关闭":state.percent==null?"接收中 · 请勿关闭":"请勿关闭应用"}</span>
    </div>
  </div>;
}
