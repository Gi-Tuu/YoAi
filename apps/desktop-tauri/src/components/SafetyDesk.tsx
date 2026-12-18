import { useState, type ReactNode } from "react";
import type { PermissionLevel } from "../types/ipc";
import "./safetyDesk.css";

const modes = {
  readonly: {name:"只读访问",mark:"只读",actions:["自动","拒绝","拒绝"],layers:4},
  manual: {name:"手动确认",mark:"手批",actions:["确认","确认","确认"],layers:3},
  smart: {name:"智能确认",mark:"智审",actions:["自动","自动","确认"],layers:2},
  full: {name:"完全访问",mark:"全权",actions:["自动","自动","自动"],layers:1},
};
const outline="M80 18 Q105 34 130 37 V72 Q130 119 80 144 Q30 119 30 72 V37 Q55 34 80 18Z";

function Authority({level,dark}:{level:PermissionLevel;dark:boolean}){
  const mode=modes[level];
  return <svg className="authority" viewBox="0 0 160 160" aria-hidden="true">
    {dark?<g className="guard">
      {Array.from({length:mode.layers},(_,i)=><g key={i} transform={"translate(80 80) scale("+(1-i*.119)+") translate(-80 -80)"}>
        <path className="guard-line" pathLength="1" d={outline} style={{animationDelay:i*95+"ms"}}/>
      </g>)}
      <path className="guard-face" d="M80 20V141Q32 117 32 72V39Q54 36 80 20Z"/>
      <g className="guard-lock">
        <rect x="67" y="74" width="26" height="21" rx="5"/>
        <path d={level==="full"?"M73 74V66a8 8 0 0 1 16 0":"M72 74V67a8 8 0 0 1 16 0V74"}/>
        <path d="M80 82v5"/>
      </g>
      <circle className="guard-echo" cx="80" cy="80" r="57"/>
    </g>:<>
      <g className="chop-spray">
        {Array.from({length:29},(_,i)=><ellipse key={i} cx={80+Math.cos(i*2.4)*(59+i%5*4)} cy={80+Math.sin(i*2.4)*(60+i%4*4)} rx={i%4*.54+.5} ry={i%3*.45+.5}/>)}
      </g>
      <g transform="rotate(-8 80 80)">
        <g className="chop-body">
          <g fill="none" stroke="currentColor" filter="url(#ink-edge)">
            <path d="M32 32Q79 29 127 32L129 126Q81 131 32 128Z" strokeWidth="6"/>
            <path d="M39 38L121 39 122 121 39 122Z" strokeWidth="1.6"/>
          </g>
          <path d="M80 39V121M39 80H121" stroke="currentColor" strokeWidth="2"/>
          {[...mode.mark,"权","限"].map((v,i)=><text key={i} x={i<2?101:59} y={i%2?113:72} textAnchor="middle">{v}</text>)}
        </g>
      </g>
    </>}
  </svg>;
}

type Row={title:string;desc:string;control:ReactNode};
export function PermissionDesk({level,initial,description,rows,dark,motion,fixed}:{
  level:PermissionLevel;initial:PermissionLevel;description:string;rows:Row[];dark:boolean;motion:boolean;fixed:boolean;
}){
  const [preview,setPreview]=useState<PermissionLevel|null>(null);
  const shown=preview??level;
  return <div className="safe-desk" data-motion={motion}>
    <section className="authority-hero">
      <Authority key={level} level={level} dark={dark}/>
      <div className="authority-copy">
        <small>当前会话{fixed?" · 特殊规则":""}</small>
        <div><h2>{fixed?"会话专用权限":modes[level].name}</h2>{rows[0]?.control}</div>
        <p>{description||"此处的调整只影响当前会话。"}</p>
      </div>
    </section>
    <div className="safe-heading"><h3>工具审批</h3><small>点选预览，不会修改档位</small></div>
    <div className="rule-preview">
      <div className="rule-tabs">{(Object.keys(modes) as PermissionLevel[]).map(id=>
        <button key={id} aria-pressed={shown===id} onClick={()=>setPreview(id)}>
          {modes[id].name}{id===level&&!fixed&&<i/>}
        </button>)}</div>
      <div className="rule-cells" key={shown}>
        {["只读工具","记忆写入","其他写操作"].map((label,i)=><div key={label}>
          <span>{label}</span><b>{modes[shown].actions[i]}</b>
        </div>)}
      </div>
      <p>{fixed?"通用档位示例，当前会话以顶部专用规则为准。":shown!==level?"预览中 · 当前仍为"+modes[level].name+"。":"当前档位 · "+modes[level].name+"。"}
        {shown==="full"?" 工具调用无需逐次确认。":" 文件、终端和联网工具按实际工具分类审批。"}</p>
    </div>
    <section className="safe-default"><div><h3>新会话默认档位</h3><p>{rows[1]?.desc}</p></div>
      <div className="default-control"><span key={initial} className="default-emblem" aria-hidden="true">{modes[initial].mark}</span>{rows[1]?.control}</div>
    </section>
  </div>;
}

export function ArchiveDesk({rows,count,size,latest,busy,motion}:{
  rows:Row[];count:number|null;size:string;latest:string;busy:string;motion:boolean;
}){
  return <div className="safe-desk archive-desk" data-motion={motion}>
    <section className="archive-hero" aria-busy={!!busy}>
      <svg viewBox="0 0 160 146" aria-hidden="true">
        {[2,1,0].map(i=><g key={i} transform={"translate(0 "+(i*19)+")"}>
          <g className="archive-tier" style={{animationDelay:i*110+"ms"}}>
            <path d="M17 59L80 30 143 59V69L80 99 17 69Z"/>
            <path d="M17 59L80 88 143 59M80 88V99" fill="none"/>
            {i===0&&<path className="archive-leaf" d="M48 59L80 44 112 59 80 74Z"/>}
          </g>
        </g>)}
      </svg>
      <div><small>本机备份 · {size}</small><h2>{count??"—"} 份快照</h2><p>{latest?"最近一次 · "+latest:"尚无可显示的备份时间"}</p></div>
      {rows.find(r=>r.title==="备份与恢复")?.control}
    </section>
    <p className="archive-note">备份保存在数据目录旁的 backups 文件夹，包含会话、记忆、配置及任务记录。</p>
    {rows.filter(r=>r.title!=="备份与恢复").map(row=>
      <section className="archive-row" key={row.title} role={row.title==="最近操作"?"status":undefined}>
        <div><h3>{row.title}</h3><p>{row.desc}</p></div>{row.control}
      </section>)}
  </div>;
}
