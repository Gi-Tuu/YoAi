import {DreamLayer} from "./DreamFrame";
import { PageRefresh } from "./PageRefresh";
/** R4 元策略页：查看阈值版本、发起提案、人工批准。 */

import { useCallback, useEffect, useState } from "react";
import { Stars } from "./AbilityAtlas";
import { ipc } from "../lib/ipc";
import { Notice } from "./Notice";
import type { RsiMetaStateMsg } from "../types/ipc";

const titles:Record<string,string>={
  min_validation_samples:"隔离验证最低样本",min_trial_samples:"试用最低样本",
  weak_gap:"薄弱差距",watch_gap:"观察差距",weak_rework:"薄弱返工率",watch_rework:"观察返工率",
  cost_ratio:"成本倍率",cooldown_days:"冷却时间",capability_ratio:"能力占比",environment_ratio:"环境占比"
};
function value(key:string,v:unknown){
  if(v==null)return "—";
  if(typeof v!=="number")return String(v);
  if(key.endsWith("_gap"))return +(v*100).toFixed(3)+" 个百分点";
  if(key==="cost_ratio")return v+" ×";
  if(key.endsWith("_ratio")||key.endsWith("_rework"))return +(v*100).toFixed(3)+"%";
  return v+(key==="cooldown_days"?" 天":key.endsWith("_samples")?" 条":"");
}
function date(v:unknown){
  const d=new Date(String(v));
  return isNaN(+d)?"":d.toLocaleDateString("zh-CN");
}

export function MetaPage({pin}:{pin?:React.ReactNode}) {
  const [status, setStatus] = useState<RsiMetaStateMsg["status"] | null>(null);
  const [notice, setNotice] = useState("");

  const refresh = useCallback(() => { void ipc.getMetaPolicy(); }, []);
  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "rsi.meta.state") setStatus(m.status);
      if (m.type === "rsi.meta.ack") setNotice(m.message);
      if (m.type === "error" && m.stage === "message") setNotice(m.message);
    });
    refresh();
    return off;
  }, [refresh]);

  const active = status?.active ?? null;
  const [from,setFrom]=useState<number>();
  const [to,setTo]=useState<number>();
  const [changedOnly,setChangedOnly]=useState(false);
  const versions=[...(status?.versions??[])].sort((a,b)=>b.version-a.version);
  if(active&&!versions.some(v=>v.version===active.version))versions.unshift(active);
  const baseline=versions.find(v=>v.version===from)??active;
  const target=versions.find(v=>v.version===to)??versions.find(v=>v.version!==active?.version)??active;
  const keys=Array.from(new Set([...Object.keys(baseline??{}),...Object.keys(target??{})]))
    .filter(k=>!["version","reason","parent_id","created_at"].includes(k));
  const changed=keys.filter(k=>baseline?.[k]!==target?.[k]);
  const choice=versions.map(v=><option key={v.version} value={v.version}>v{v.version}{v.version===active?.version?" · 生效中":""}</option>);

  return (
    <div className="mcp-page evo-view">
      <header className="boundary-head">
        <div>
          <div className="settings-title">{pin}<h2>元策略</h2></div>
          <p>新规则需经你批准后才会生效</p>
        </div>
        <PageRefresh source="meta" />
      </header>
      {notice && <Notice onClose={() => setNotice("")}>{notice}</Notice>}

      <div className="policy-head">
        <h3>当前生效：v{active?.version ?? "—"}</h3>
        <button type="button" onClick={()=>void ipc.proposeMetaPolicy()}>生成候选提案</button>
      </div>
      {active&&<p className="boundary-note">{String(active.reason??"")}</p>}
      {active&&target&&baseline&&<>
        <section className="policy-river" aria-label="版本历史">
          <div className="river-pan">
            <div className="river-strip" style={{minWidth:Math.max(1,versions.length)*132}}>
              <svg viewBox="0 0 900 222" preserveAspectRatio="none" aria-hidden="true">
                <DreamLayer width={900} height={222}>
                  <rect width="900" height="222" fill="currentColor" opacity=".055"/>
                  <Stars/>
                </DreamLayer>
                {[0,1,2,3,4].map(i=><path key={i} d={"M0 "+(110+i*3)+" Q225 "+(31+i*4)+" 450 110 T900 "+(110+i*3)}
                  fill="none" stroke="currentColor" strokeWidth={i===1?5:1} opacity={i===0?.74:.23}/>)}
              </svg>
              {versions.map((v,i)=>{
                const x=(i+.5)/versions.length;
                const t=x*2%1;
                const y=110+(x<.5?-1:1)*158*t*(1-t);
                return <button key={v.version} className="river-stop" aria-pressed={target.version===v.version}
                  style={{left:x*100+"%",top:y/2.22+"%"}} onClick={()=>setTo(v.version)}>
                  <span>v{v.version}{active.version===v.version?" · 生效中":""}</span>
                  <i/><small>{date(v.created_at)}</small>
                </button>;
              })}
            </div>
          </div>
        </section>
        <div className="policy-head">
          <h3>版本对比</h3>
          <label><input type="checkbox" checked={changedOnly} onChange={e=>setChangedOnly(e.target.checked)}/> 只看变化 · {changed.length}</label>
        </div>
        <div className="policy-diff">
          <div className="diff-line">
            <b>规则</b>
            <select aria-label="对照版本" value={baseline.version} onChange={e=>setFrom(+e.target.value)}>{choice}</select>
            <select aria-label="查看版本" value={target.version} onChange={e=>setTo(+e.target.value)}>{choice}</select>
          </div>
          {(changedOnly?changed:keys).map(k=><div key={k} className={"diff-line"+(changed.includes(k)?" changed":"")}>
            <span title={k}>{titles[k]??k}</span>
            <span>{value(k,baseline[k])}</span>
            <b>{changed.includes(k)?"→ ":""}{value(k,target[k])}</b>
          </div>)}
          {changedOnly&&!changed.length&&<p>两个版本的规则相同。</p>}
        </div>
        <section className="policy-reason" key={target.version}>
          <strong>v{target.version} · {target.version===active.version?"生效中":"未生效"}</strong>
          <small>{date(target.created_at)} {target.parent_id?" · 来源 "+String(target.parent_id):""}</small>
          <p>{String(target.reason||"未记录变更原因")}</p>
          {target.version!==active.version&&<div className="policy-head">
            <span>批准后将替换当前生效的 v{active.version}</span>
            <button type="button" className="boundary-trigger" onClick={()=>void ipc.approveMetaPolicy(target.version)}>批准此版本</button>
          </div>}
        </section>
      </>}
    </div>
  );
}
