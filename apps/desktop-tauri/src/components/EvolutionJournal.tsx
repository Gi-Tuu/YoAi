import { EmptyState } from "./EmptyState";
import {useCallback,useEffect,useMemo,useRef,useState} from "react";
import {ipc} from "../lib/ipc";
import {states} from "../lib/lineage";
import type {ArchiveNode as Node, EvolutionReportSummary as Report} from "../types/ipc";
import {DeskAction,useDeskAction} from "./DeskAction";
import "./EvolutionJournal.css";

const verdicts:Record<string,string>={improved:"有提升",no_regression:"未见退化",regression:"出现退化",insufficient:"样本不足"};
const causes:Record<string,string>={rsi_shadow_trigger:"薄弱项触发",rsi_isolation_validation:"隔离验证",r3_promotion:"状态评定",capability:"能力调整",routing:"路由调整"};
const labels:Record<string,string>={direct:"直接回答",react:"推理与行动",plan:"规划",clarify:"先澄清",standard:"标准",strong:"增强",off:"关闭",self_check:"自检",state_assert:"状态检查"};
const stamp=(value:string)=>Date.parse(value)||0;
const date=(value:string)=>stamp(value)?new Date(value).toLocaleDateString("zh-CN",{year:"numeric",month:"2-digit",day:"2-digit"}):"日期未知";
const time=(value:string)=>stamp(value)?new Date(value).toLocaleTimeString("zh-CN",{hour:"2-digit",minute:"2-digit",hour12:false}):"—";
const pct=(n:number)=>Number((n*100).toFixed(1))+"%";
const scores=(r:Report)=>r.benchmark??r.promotion?.report;
export function JournalArt({dark}:{dark:boolean}){
  const tips=[[55,33,-145],[80,15,-28],[99,42,6],[131,17,-112],[161,29,-35],[187,12,-30],[208,28,12],[192,52,8],[112,60,155]] as const;
  return <g className="journal-art" stroke="currentColor" strokeLinecap="round">
    {dark?<path strokeWidth=".9" opacity=".7" d="M20 70L55 33L80 15M55 33L99 42L112 60L147 45L161 29L187 12L208 28L192 52L147 45L131 17L99 42"/>:
      <g filter="url(#ink-edge)">
        <path fill="currentColor" stroke="none" d="M0 79Q58 67 82 50L99 44L128 45Q159 34 184 12Q163 36 144 43L123 50L97 49Q54 75 20 80Z"/>
        <path strokeWidth="1.8" d="M34 73Q70 58 67 37L80 15M67 43L55 33M122 48Q116 31 131 17M133 46Q157 40 171 49L192 52M157 34L190 24L208 28"/>
        <path d="M51 66L98 57L112 60M83 50L99 42M118 36L111 25M171 49L181 38M159 32L161 29"/>
      </g>}
    {tips.map(([x,y,angle],i)=><g key={i} transform={`translate(${x} ${y}) rotate(${angle})`}>
      {dark?<circle r={i%3===0?2.5:1.6} fill="currentColor" className="journal-star" style={{animationDelay:-i*.64+"s"}}/>:
        <path stroke="none" fill={i%3===0?"var(--accent)":"currentColor"} d="M0 0Q6-7 17-3Q10 4 0 0M1 0Q7 0 10 9Q1 7 1 0"/>}
    </g>)}
  </g>;
}

function describe(node:Node){
  const reports=[...(node.reports??[])].sort((a,b)=>stamp(b.created_at)-stamp(a.created_at));
  const origin=reports.find(r=>r.kind==="rsi_trigger"||r.cause==="rsi_shadow_trigger")??
    reports.find(r=>r.promotion||r.cause==="capability"||r.cause==="routing");
  const latest=reports.find(r=>r.verdict||scores(r));
  const verdict=latest?.verdict||latest&&scores(latest)?.verdict||"";
  const reason=origin?.reason||node.evidence?.find(e=>e.kind==="rsi_trigger")?.detail||"未记录生成原因";
  const benchmark=reports.find(r=>scores(r));
  return {node,reason,reports,benchmark,verdict,created:node.created_at||origin?.created_at||""};
}

function traits(n:Node){
  const t=n.traits;
  return [
    ["能力标签",n.capability_tags.join("、")],["策略",labels[n.strategy_bias]||n.strategy_bias],
    ["模型档位",labels[n.model_tier]||n.model_tier],["工具偏好",n.tools.join("、")],
    ["方法",t?.method],["工具提示",t?.tool_preference],["验证方式",labels[t?.verify??""]||t?.verify],
    ["记忆策略",t?.memory_policy],["预算",t?.budget?JSON.stringify(t.budget):""],["补充指令",n.prompt_suffix]
  ] as const;
}

function Comparison({item,parent,locate}:{item:ReturnType<typeof describe>;parent?:Node;locate?:(id:string)=>void}){
  const {node,reports,benchmark}=item;
  const before=parent?traits(parent):[];
  const changes=traits(node).flatMap(([name,value],index)=>{
    const old=before[index]?.[1];
    return (old||"")===(value||"")?[]:[{name,old,value}];
  });
  const result=benchmark&&scores(benchmark);
  return <div className="evolution-details">
    <header><strong>与父分支对比</strong>
      {locate&&<button onClick={()=>locate(node.id)}>在星球中查看 ↗</button>}
    </header>
    {!parent?<p>缺少父节点记录，无法比较。</p>:<>
      <div className="trait-grid"><small>变更项</small><b>{parent.name}</b><b>{node.name}</b></div>
      {changes.map(c=><div className="trait-grid" key={c.name}>
        <small>{c.name}</small><span>{c.old||"未设置"}</span><span>{c.value||"未设置"}</span>
      </div>)}
      {!changes.length&&<p>可比较的配置没有变化。</p>}
    </>}
    <h4>能力验证</h4>
    {result&&result.boundaries?.length?<>
      <small>最近有分项记录的评测 · {date(benchmark!.created_at)} · {result.total_samples} 份样本</small>
      {result.boundaries.map(b=>{
        const diff=Number(((b.node_rate-b.parent_rate)*100).toFixed(1));
        return <div className="trait-grid scores" key={b.capability_tag}>
          <small>{b.capability_tag}</small>
          <span>父分支 {pct(b.parent_rate)}<i style={{width:pct(b.parent_rate)}}/></span>
          <span>本分支 {pct(b.node_rate)}<i style={{width:pct(b.node_rate)}}/></span>
          <small>{b.sample_enough?`${diff>0?"+":""}${diff} 个百分点`:"样本不足，暂不判断提升"}</small>
        </div>;
      })}
    </>:<p>{item.verdict?"此记录没有分项成功率。":"暂无验证结果。"}</p>}
    {reports.length>0&&<details><summary>完整记录 · {reports.length}</summary>
      {reports.map((r,i)=><div className="journal-log" key={r.id+i}>
        <small>{date(r.created_at)} {time(r.created_at)} · {causes[r.cause]||r.cause||"进化报告"}</small>
        <p>{r.reason||r.promotion?.reason||"无说明"}</p>
      </div>)}
    </details>}
    <small>分支 ID · {node.id}</small>
  </div>;
}

export function EvolutionJournal({open,onLocate}:{open:(target:"meta"|"boundary")=>void;onLocate?:(id:string)=>void}){
  const [nodes,setNodes]=useState<Node[]|null>(null);
  const [error,setError]=useState("");
  const [state,setState]=useState("");
  const [text,setText]=useState("");
  const [selected,select]=useState("");
  const [limit,setLimit]=useState(24);
  const {begin,finish,phase}=useDeskAction();
  const pending=useRef<number>();
  const refresh=useCallback(()=>{
    setError("");begin("refresh");
    window.clearTimeout(pending.current);
    pending.current=window.setTimeout(()=>{finish("refresh",false);setError("读取超时，请重试。")},12000);
    void ipc.getArchive().catch(e=>{
      window.clearTimeout(pending.current);finish("refresh",false);setError(String(e));
    });
  },[begin,finish]);
  useEffect(()=>{
    const off=ipc.onMessage(m=>{
      if(m.type!=="archive.state")return;
      window.clearTimeout(pending.current);finish("refresh");setError("");setNodes(m.nodes);
    });
    refresh();
    return ()=>{off();window.clearTimeout(pending.current)};
  },[refresh,finish]);
  const {all,index,duplicates}=useMemo(()=>{
    const index=new Map((nodes??[]).map(n=>[n.id,n]));
    const all=(nodes??[]).filter(n=>n.parent_id).map(describe).sort((a,b)=>stamp(b.created)-stamp(a.created));
    const seen=new Set<string>(),duplicates=new Set<string>();
    for(const {node} of all){
      if(seen.has(node.name))duplicates.add(node.name);
      seen.add(node.name);
    }
    return {all,index,duplicates};
  },[nodes]);
  const query=text.trim().toLowerCase();
  const filtered=all.filter(({node,reason})=>(!state||node.lifecycle===state)&&(!query||
    [node.name,node.id,node.parent_id,index.get(node.parent_id)?.name,reason,...node.capability_tags].join(" ").toLowerCase().includes(query)));
  function reset(){select("");setLimit(24)}
  return <div className="evolution-journal">
    <div className="journal-links">
      <button onClick={()=>open("meta")}>元策略 ↗</button>
      <button onClick={()=>open("boundary")}>能力边界 ↗</button>
      <button disabled={phase==="refresh:wait"} onClick={refresh}><DeskAction phase={phase} name="refresh"/>刷新</button>
    </div>
    {error&&<p role="alert">{error}</p>}
    {!nodes?!error&&<EmptyState kind="seed" loading text="正在读取进化档案…"/>:!all.length?<EmptyState kind="seed" text="还没有产生分支。" hint="出现首个候选后，这里会记录它的来源和验证结果。"/>:<>
      <div className="journal-states" role="group" aria-label="按当前状态筛选">
        {["","candidate","probation","active","retired"].map(key=>
          <button key={key} aria-pressed={key===state} onClick={()=>{reset();setState(key)}}>
            {states[key]||"全部分支"}<b>{key?all.filter(v=>v.node.lifecycle===key).length:all.length}</b>
          </button>)}
      </div>
      <header className="journal-heading"><h3>分支时间线</h3>
        <input type="search" value={text} placeholder="搜索名称、能力或原因" aria-label="搜索进化分支"
          onChange={e=>{setText(e.target.value);reset()}}/>
      </header>
      <small>按生成时间倒序 · 不含根节点 · 显示当前状态</small>
      {!filtered.length&&<p>没有符合条件的分支。<button onClick={()=>{setState("");setText("");reset()}}>清空筛选</button></p>}
      {filtered.slice(0,limit).map((item,i)=>{
        const {node,created,verdict,reason}=item;
        const expanded=selected===node.id;
        const age=Date.now()-stamp(created);
        const fresh=node.lifecycle==="candidate"&&age>=0&&age<86400000;
        return <div key={node.id}>
          {(!i||date(filtered[i-1]!.created)!==date(created))&&<h4 className="journal-date">{date(created)}</h4>}
          <article data-state={node.lifecycle} data-fresh={fresh}>
            <button className="journal-entry" aria-expanded={expanded} onClick={()=>select(expanded?"":node.id)}>
              <span className="journal-mark" aria-hidden="true"/>
              <time>{time(created)}</time><strong>{node.name}{duplicates.has(node.name)&&<small> · {node.id.slice(-6)}</small>}</strong>
              <span className="journal-state">{states[node.lifecycle]||node.lifecycle}</span>
              <span className="journal-reason">{reason}</span>
              <small>v{node.version} · {node.evidence_count} 条证据 · {verdicts[verdict]||verdict||"暂无验证记录"}</small>
              <span className="journal-caret" aria-hidden="true">⌄</span>
            </button>
            {expanded&&<Comparison item={item} parent={index.get(node.parent_id)} locate={onLocate}/>}
          </article>
        </div>;
      })}
      {limit<filtered.length&&<button className="journal-more" onClick={()=>setLimit(n=>n+24)}>再看 {Math.min(24,filtered.length-limit)} 条 · 剩余 {filtered.length-limit}</button>}
    </>}
  </div>;
}
