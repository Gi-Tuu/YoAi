import {DreamLayer} from "./DreamFrame";
import { useState } from "react";
import type { BoundaryRow } from "../types/ipc";
import "./evolutionViews.css";

export const verdicts=(r:BoundaryRow)=>r.decided??(r.total-(r.undecided??0));
const uncertain=(r:BoundaryRow)=>r.status==="insufficient"||!verdicts(r);
const labels={healthy:"健康",weak:"薄弱",watch:"观察",insufficient:"样本不足"};
const pct=(x:number)=>(x*100).toFixed(1)+"%";

export function Stars(){
  return <g className="atlas-stars">{Array.from({length:130},(_,i)=>
    <circle key={i} cx={(i*311)%900} cy={(i*i*17+i*43)%222} r={.4+i%5*.24} style={{animationDelay:-i*.39+"s"}}/>)}</g>;
}

// A deterministic, broken brush edge keeps the landscape still when selection changes.
function ridge(x:number,y:number,width:number,seed:number){
  return Array.from({length:81},(_,i)=>{
    const slope=Math.abs(i-40)/40;
    const edge=Math.sin(i*.63+seed)*8+Math.sin(i*2.15+seed)*4+Math.cos(i*.21)*11;
    return [x+(i-40)*width/40,y+(222-y)*slope+edge*Math.min(slope*5,1)].join(",");
  }).join(" ");
}

export function AbilityAtlas({rows}:{rows:BoundaryRow[]}){
  const [chosen,choose]=useState("");
  const [page,setPage]=useState(0);
  const last=Math.max(0,Math.ceil(rows.length/6)-1);
  const index=Math.min(last,page);
  const group=rows.slice(index*6,index*6+6);
  const current=group.find(r=>r.tag===chosen)??group[0];
  const marks=group.map((r,i)=>({
    r,x:450+(i-(group.length-1)/2)*Math.min(215,900/group.length),
    y:uncertain(r)?122:157-110*r.success_rate
  }));
  return <section className="atlas" aria-label="能力地图">
    <div className="atlas-pan">
      <div className="atlas-scene" style={{minWidth:group.length*105}}>
        <svg viewBox="0 0 900 222" preserveAspectRatio="none" aria-hidden="true">
          <DreamLayer width={900} height={222}>
            <rect width="900" height="222" fill="currentColor" opacity=".055"/>
            <Stars/>
            <g className="atlas-ink">
              <path d="M644 42q9 -1 15 6 4-8 14-9m-57 22q8 0 13 5 5-7 12-8" fill="none" stroke="currentColor" strokeWidth="1.6"/>
              {[0,1,2,3,4].map(i=><polygon key={i} points={ridge(i*237,75+i*31%68,239,i)} fill="currentColor" opacity=".1"/>)}
            </g>
          </DreamLayer>
          <g className="atlas-ink">
            <circle cx="780" cy="47" r="23" fill="#bc4833" opacity=".78"/>
            {marks.map(({r,x,y},i)=><g className="atlas-peak" key={r.tag} style={{animationDelay:i*55+"ms"}} opacity={uncertain(r)?.25:1}>
              {[0,1,2].map(layer=><polygon key={layer} points={ridge(x+layer*6,y+layer*13,190-layer*29,i+layer)} fill="currentColor" opacity={.32-layer*.055}/>)}
              {Array.from({length:22},(_,n)=><path key={n} d={"M"+(x+n*1.7)+" "+(y+9+n*2.1)+"q8 20 25 26t31 40"} fill="none" stroke="#f6f3df" opacity=".14" strokeWidth={n%3+.45}/>)}
            </g>)}
          </g>
          <polyline className="atlas-link" fill="none" points={marks.map(p=>[p.x,p.y]).join(" ")}/>
        </svg>
        {marks.map(({r,x,y},i)=><button key={r.tag} type="button" className={"summit "+(uncertain(r)?"veiled":r.status)}
          style={{left:x/9+"%",top:y/2.22+"%",animationDelay:i*55+"ms"}} aria-pressed={current===r} onClick={()=>choose(r.tag)}
          title={r.tag+" · "+(uncertain(r)?"样本不足":pct(r.success_rate))}>
          <i style={{opacity:uncertain(r)?.45:.35+.65*r.success_rate}}/>
          <span>{r.tag}</span>
        </button>)}
      </div>
    </div>
    <div className="atlas-key">
      <span className="ink-only">峰高对应成功率</span><span className="night-only">星体亮度对应成功率</span>
      <span>雾区样本不足，不参与比较</span>
      {last>0&&<><button disabled={!index} onClick={()=>setPage(index-1)}>上一组</button>{index+1} / {last+1}<button disabled={index===last} onClick={()=>setPage(index+1)}>下一组</button></>}
    </div>
    {current&&<div className="atlas-readout" key={current.tag} aria-live="polite">
      <strong>{current.tag} · {labels[current.status]}</strong>
      <span>成功 {current.success} / 可判定 {verdicts(current)}</span>
      <span>返工 {current.rework} 次</span>
      <span>{!verdicts(current)?"暂无可判定结果":uncertain(current)?"继续积累样本":"成功率 "+pct(current.success_rate)}</span>
    </div>}
  </section>;
}
