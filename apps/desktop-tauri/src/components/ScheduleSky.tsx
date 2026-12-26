import {DreamLayer} from "./DreamFrame";
import { useEffect, useMemo, useRef, useState } from "react";
import type { ScheduleJob } from "../types/ipc";
import "./scheduleSky.css";

const pad = (v:number) => String(v).padStart(2,"0");
export const stamp = (d:Date) => [d.getFullYear(),pad(d.getMonth()+1),pad(d.getDate())].join("-");
export const offset = (d:Date,n:number) => new Date(d.getFullYear(),d.getMonth(),d.getDate()+n,12);
export const minutes = (d:Date) => d.getHours()*60+d.getMinutes();
export const clock = (v:number) => pad(Math.floor(v/60))+":"+pad(Math.floor(v%60));
const weekday = (d:Date) => (d.getDay()+6)%7;

// Project regular wall times in the trigger's zone. Complex schedules use only confirmed times.
export function slots(j:ScheduleJob, day:Date):number[] {
  const base=regularSlots(j,day);
  const moves=j.state?.moves;
  if(!moves||!j.enabled)return base;
  const original=base.filter(m=>!Object.keys(moves).some(iso=>+new Date(iso)===+new Date(stamp(day)+"T"+clock(m))));
  const added=Object.values(moves).map(iso=>new Date(iso)).filter(d=>stamp(d)===stamp(day)).map(minutes);
  return [...original,...added].sort((a,b)=>a-b);
}
function regularSlots(j:ScheduleJob, day:Date):number[] {
  const t=j.trigger;
  if (!j.enabled || t.kind==="event") return [];
  const next=new Date(j.next_fire_at || t.at || "");
  const known=stamp(next)===stamp(day)?[minutes(next)]:[];
  if (t.kind==="interval" && t.every_s && t.every_s>=300 && isFinite(+next)) {
    const start=+new Date(stamp(day)+"T00:00"), end=+new Date(stamp(offset(day,1))+"T00:00");
    const step=t.every_s*1000, result:number[]=[];
    for(let ms=+next+Math.max(0,Math.ceil((start-+next)/step))*step;ms<end;ms+=step) result.push(minutes(new Date(ms)));
    return result;
  }
  if (!t.time || !["daily","weekly"].includes(t.kind)) return known;
  try {
    const zone=t.tz && new Intl.DateTimeFormat("sv-SE",{timeZone:t.tz,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
    for(const n of zone?[-1,0,1]:[0]){
      const date=offset(day,n);
      if(t.kind==="weekly"&&!t.weekdays?.includes(weekday(date))) continue;
      const target=stamp(date)+"T"+t.time;
      let d=new Date(target);
      if(zone){
        const wall=(v:Date)=>Date.parse(zone.format(v).replace(" ","T")+"Z");
        const utc=Date.parse(target+"Z");
        d=new Date(utc);
        for(let i=0;i<2;i++) d=new Date(+d+utc-wall(d));
        if(wall(d)!==utc) continue;
      }
      if(stamp(d)===stamp(day) && !(+d<Date.parse(j.created_at)-60000)) return [minutes(d)];
    }
  } catch { return known; }
  return known;
}

export function Calendar({day,today,jobs,pick}:{day:Date;today:Date;jobs:ScheduleJob[];pick:(d:Date)=>void}){
  const [month,setMonth]=useState(false);
  const touch=useRef(0);
  const first=month?new Date(day.getFullYear(),day.getMonth(),1):day;
  const start=offset(first,-weekday(first));
  const move=(n:number)=>pick(month?new Date(day.getFullYear(),day.getMonth()+n,1,12):offset(day,n*7));
  return <div className="dial-calendar">
    <div className="dial-nav">
      <button aria-expanded={month} onClick={()=>setMonth(!month)}>{day.getFullYear()} 年 {day.getMonth()+1} 月 {month?"⌃":"⌄"}</button>
      <button aria-label="上一页" onClick={()=>move(-1)}>‹</button>
      <button onClick={()=>pick(today)}>今天</button>
      <button aria-label="下一页" onClick={()=>move(1)}>›</button>
    </div>
    <div className="dial-days" onTouchStart={e=>touch.current=e.touches[0]!.clientX} onTouchEnd={e=>{
      const dx=e.changedTouches[0]!.clientX-touch.current;
      if(Math.abs(dx)>55) move(dx<0?1:-1);
    }}>
      {Array.from({length:month?42:7},(_,i)=>{
        const date=offset(start,i),key=stamp(date);
        const count=jobs.reduce((n,j)=>n+slots(j,date).length,0);
        return <button key={key} data-day={key} aria-pressed={key===stamp(day)} aria-current={key===stamp(today)?"date":undefined}
          title={key+" · "+count+" 次计划"} onClick={()=>{pick(date);setMonth(false)}}>
          {i<7&&<small>周{"一二三四五六日"[i]}</small>} <b style={{opacity:date.getMonth()===day.getMonth()?1:.55}}>{date.getDate()}</b>
          <i>{"•".repeat(Math.min(count,3))}</i>
        </button>;
      })}
    </div>
  </div>;
}

export type Point={job:ScheduleJob;m:number};
const pos=(m:number)=>({left:4+92*m/1440+"%",top:69-48*Math.sin(Math.PI*m/1440)+"%"});
const arc=Array.from({length:121},(_,i)=>[40+920*i/120,138-96*Math.sin(Math.PI*i/120)].join(",")).join(" ");
export function Sky({points,live,hot,hover,open}:{points:Point[];live:number;hot:string;hover:(s:string)=>void;open:(s:string)=>void}){
  const [preview,setPreview]=useState<number|null>(null);
  const frame=useRef(0), drag=useRef<number|null>(null), track=useRef<HTMLDivElement>(null);
  useEffect(()=>()=>cancelAnimationFrame(frame.current),[]);
  const m=preview??live, night=m<360||m>=1080;
  const nearest=points.find(p=>p.m>=Math.floor(m));
  const focus=points.find(p=>p.job.id===hot)??nearest;
  function seek(x:number){
    const box=track.current!.getBoundingClientRect();
    setPreview(Math.min(1439,Math.max(0,Math.round((x-box.left-box.width*.04)/(.92*box.width)*1440))));
  }
  function release(){
    if(drag.current===null)return;
    drag.current=null;
    const start=performance.now(),duration=380+Math.abs(m-live)*.25;
    if(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches){setPreview(null);return;}
    function tick(t:number){
      const k=Math.min(1,Math.max(0,(t-start)/duration));
      setPreview(k===1?null:m+(minutes(new Date())-m)*k*k*(3-2*k));
      if(k<1) frame.current=requestAnimationFrame(tick);
    }
    frame.current=requestAnimationFrame(tick);
  }
  const groups=useMemo(()=>{
    const bins=new Map<number,Point[]>();
    for(const p of points){
      const bin=Math.round(p.m/36);
      if(!bins.has(bin)) bins.set(bin,[]);
      bins.get(bin)!.push(p);
    }
    return Array.from(bins);
  },[points]);
  const previewTasks=preview===null?[]:points.filter(p=>Math.abs(p.m-m)<=15);
  return <div className="dial-scene" ref={track}>
    <svg viewBox="0 0 1000 200" preserveAspectRatio="none" aria-hidden="true">
      <DreamLayer width={1000} height={200}>
        <rect width="1000" height="200" fill="currentColor" opacity=".07"/>
        <g className="dial-land" fill="currentColor">
          <path opacity=".08" d="M0 122L70 107 87 113 135 87 168 101 180 99 224 118 306 129 356 118 475 147 620 129 730 145 825 96 853 104 900 74 918 80 937 75 1000 106V200H0Z"/>
          <path opacity=".12" d="M0 108L40 120 61 118 124 142 168 130 212 135 278 158 400 178 610 180 719 151 755 157 863 128 886 135 959 100 1000 94V200H0Z"/>
          <ellipse cx="500" cy="159" rx="148" ry="19" opacity=".09"/>
          <path d="M500 158L490 126 513 159Z" opacity=".5"/>
          <path d={'M500 158L'+(500+130*Math.cos(Math.PI*m/1440))+' 165L513 159Z'} opacity=".42"/>
        </g>
        <g className="dial-space">
          <ellipse cx="500" cy="180" rx="340" ry="41" transform="rotate(-9 500 180)" stroke="currentColor" opacity=".2" fill="none"/>
          {Array.from({length:87},(_,i)=><circle key={i} cx={i*347%999} cy={i*i*67%197} r={i%4*.32+.35} fill="currentColor" style={{animationDelay:-i*.37+"s"}}/>)}
        </g>
      </DreamLayer>
      <polyline points={arc} stroke="currentColor" opacity=".4" fill="none" strokeDasharray="2 4"/>
    </svg>
    {[0,6,12,18,24].map(h=><small key={h} style={{left:pos(h*60).left}}>{pad(h)}</small>)}
    {groups.map(([bin,group])=>{
      const p=group.find(p=>p.job.id===hot)??group.find(p=>p===nearest)??group[0]!;
      return <button key={bin} style={pos(p.m)} className={"dial-point "+(p===focus?"lit ":"")+(p.job.running?"running":p.job.last_state)}
        title={group.map(q=>clock(q.m)+" "+q.job.name).join("\n")} onMouseEnter={()=>hover(p.job.id)} onMouseLeave={()=>hover("")}
        onClick={()=>open(p.job.id)}>{group.length>1?group.length:""}</button>;
    })}
    <button role="slider" aria-label="拖动预览时间" aria-valuemin={0} aria-valuemax={1439} aria-valuenow={Math.floor(m)} aria-valuetext={clock(m)}
      className={"dial-orb"+(night?" moon":"")} style={pos(m)}
      onPointerDown={e=>{if(e.button!==0)return;cancelAnimationFrame(frame.current);drag.current=e.pointerId;e.currentTarget.setPointerCapture(e.pointerId);setPreview(m)}}
      onPointerMove={e=>{if(drag.current===e.pointerId) seek(e.clientX)}} onLostPointerCapture={release} onPointerUp={release} onPointerCancel={release}
      onKeyDown={e=>{if(["ArrowRight","ArrowLeft"].includes(e.key)){e.preventDefault();cancelAnimationFrame(frame.current);drag.current=-1;setPreview(Math.max(0,Math.min(1439,m+(e.key==="ArrowLeft"?-5:5))))}}}
      onKeyUp={release} onBlur={release}/>
    <div className="dial-caption"><strong>{clock(m)}</strong> {preview===null?"本地时间":"预览"}<div>{previewTasks.length?previewTasks.slice(0,2).map(p=>clock(p.m)+" "+p.job.name).join(" · ")+(previewTasks.length>2?" 等 "+previewTasks.length+" 项":""):focus?clock(focus.m)+" · "+focus.job.name:"当日此后暂无计划"}</div></div>
  </div>;
}
