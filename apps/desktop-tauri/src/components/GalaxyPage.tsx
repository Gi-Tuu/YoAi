import { BoundaryPage } from "./BoundaryPage";
import { useCallback, useEffect, useMemo, useState } from "react";
import { GalaxyMap } from "./GalaxyMap";
import { primaryTag, lineage, states } from "../lib/lineage";
import "./Galaxy.css";
import { ipc } from "../lib/ipc";
import { Collapse } from "./Collapse";
import { Notice } from "./Notice";
import type { ArchiveNode, TrialRecordMsgData, TrialReportMsgData } from "../types/ipc";

export function GalaxyPage({dark=false,weak=0,target,onLocated}:{dark?:boolean;weak?:number;target?:string;onLocated?:()=>void}={}) {
  const [nodes, setNodes] = useState<ArchiveNode[]>([]);
  const [sel, setSel] = useState<ArchiveNode | null>(null);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState("");
  const [trial, setTrial] = useState<TrialRecordMsgData | null>(null);
  const [trialReport, setTrialReport] = useState<TrialReportMsgData | null>(null);

  const refresh = useCallback(() => {
    setLoading(true);
    void ipc.getArchive();
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "archive.state") {
        setNodes(m.nodes);
        setLoading(false);
        setSel((prev) => (prev ? m.nodes.find((n) => n.id === prev.id) ?? null : null));
      }
      if (m.type === "rsi.validated") {
        setNotice(`验证结论：${m.validation.verdict} · ${m.validation.note}`);
      }
      if (m.type === "trial.state") {
        setTrial(m.trial);
        setTrialReport(prev=>prev?.trial_id===m.trial.id?prev:null);
        if (m.trial.status === "running") setNotice(`试用已开始：${m.trial.scope}`);
      }
      if (m.type === "trial.report") {
        setTrialReport(m.report);
        setNotice(m.report.passed ? "试用硬门槛通过，可申请批准" : `未通过：${m.report.reason}`);
      }
      if (m.type === "rsi.rolled_back") {
        setNotice(`已回滚 ${m.decision.node_id}：${m.decision.reason}`);
      }
      if (m.type === "approval.recorded") {
        setNotice(`审批已记录：${m.decision.from_state} → ${m.decision.to_state}`);
      }
      if (m.type === "rsi.promoted") {
        const d = m.decision;
        setNotice(d.changed
          ? `晋升：${d.from_state} → ${d.to_state} · ${d.reason}`
          : `未晋升：${d.reason}`);
      }
    });
    void ipc.getArchive();
    return () => { off(); };
  }, []);

  const [view,setView]=useState<"graph"|"list"|"boundary">("graph");
  const [query,setQuery]=useState("");
  const [state,setState]=useState("");
  const [focus,setFocus]=useState("");
  const [batch,setBatch]=useState<string[]>([]);
  const {scope,matches,groups,byId}=useMemo(()=>lineage(nodes,query,state,focus),[nodes,query,state,focus]);
  const members=batch.flatMap(id=>byId.get(id)??[]);
  const open=!!sel||members.length>1;
  const select=useCallback((items:ArchiveNode[])=>{
    setSel(items.length===1?items[0]!:null);
    setBatch(items.length>1?items.map(n=>n.id):[]);
  },[]);
  useEffect(()=>{
    if(!target||loading)return;
    const node=nodes.find(item=>item.id===target);
    setQuery("");setState("");setFocus("");setView("graph");
    select(node?[node]:[]);
    if(!node)setNotice("该分支已不在当前档案中");
    onLocated?.();
  },[target,loading,nodes,onLocated,select]);
  const clear=()=>{setQuery("");setState("");setFocus("");select([])};
  function follow(node:ArchiveNode){
    setFocus(node.id);setQuery("");setState("");setView("graph");select([]);
  }
  useEffect(()=>{
    const escape=(e:KeyboardEvent)=>{if(e.key==="Escape"&&!e.defaultPrevented && !(e.target instanceof HTMLInputElement))select([])};
    window.addEventListener("keydown",escape);
    return ()=>window.removeEventListener("keydown",escape);
  },[select]);
  const focusNode=byId.get(focus);
  const counts=focusNode?nodes.filter(n=>scope.has(n.id)):nodes;
  const countsByState=Object.keys(states).map(key=>[key,counts.filter(n=>n.lifecycle===key).length] as const);
  return (
    <div className="galaxy-page" data-dark={dark}>
      <header className="atlas-header">
        <h2>进化谱系</h2>
        <div className="atlas-switch">
          <button aria-pressed={view==="graph"} onClick={()=>setView("graph")}>{dark?"星系":"古树"}</button>
          <button aria-pressed={view==="list"} onClick={()=>setView("list")}>列表</button>
          <button aria-pressed={view==="boundary"} onClick={()=>setView("boundary")}>能力边界{weak>0?" · "+weak:""}</button>
        </div>
        {view!=="boundary"&&<>
        <input type="search" aria-label="搜索进化节点" placeholder="搜索名称、能力或 ID" value={query}
          onChange={e=>{setQuery(e.target.value);select([])}}/>
        <button className="atlas-refresh" aria-label="刷新谱系" title="刷新谱系" onClick={refresh}>↻</button></>}
      </header>
      {view==="boundary"?<BoundaryPage/>:<>
      <div className="atlas-states">
        {[["",counts.length] as const,...countsByState].map(([key,count])=>
          <button key={key} aria-pressed={state===key} onClick={()=>{setState(state===key?"":key);select([])}}>
            {key&&<i className={"lc-"+key}/>}{states[key]||"全部"} <small>{count}</small>
          </button>)}
      </div>
      {focusNode&&<div className="atlas-focus">当前谱系　{focusNode.name}<button onClick={clear}>返回全图 ×</button></div>}
      {notice&&<Notice onClose={()=>setNotice("")}>{notice}</Notice>}
      <div className="atlas-content" data-open={open}>
        <section className="atlas-stage">
          {!matches.length?<div className="atlas-empty">
            <p>{loading?"载入进化档案…":nodes.length?"没有匹配的节点":"暂无进化档案"}</p>
            {!!nodes.length&&<button onClick={clear}>清除筛选</button>}
          </div>:view==="graph"?
            <GalaxyMap groups={groups} matches={matches} dark={dark} selected={sel?.id??members[0]?.id??""} select={select}/>:
            <div className="atlas-list">
              <div className="atlas-row"><span>名称 / ID</span><span>状态</span><span>能力</span><span>父节点</span><span>证据</span></div>
              {matches.map(n=><button key={n.id} className="atlas-row" aria-pressed={sel?.id===n.id} onClick={()=>select([n])}>
                <span>{n.name}<small>{n.id}</small></span>
                <span>{states[n.lifecycle]||n.lifecycle}</span>
                <span>{primaryTag(n)}</span><span>{byId.get(n.parent_id)?.name||n.parent_id||"—"}</span><span>{n.evidence_count}</span>
              </button>)}
            </div>}
          {view==="graph"&&!!matches.length&&<div className="atlas-foot">
            {loading?"刷新中…":matches.length+" 个节点"}{groups.some(g=>g.length>1)?" · 同类候选已合并":""}
            <span>　拖动平移 · 滚轮缩放</span>
          </div>}
        </section>
        {open&&<aside className="galaxy-detail" key={sel?.id||batch[0]}>
          <header>
            {sel&&members.length>1?<button onClick={()=>setSel(null)}>‹ 候选组</button>:<b>{sel?"节点详情":"同类候选 · "+members.length}</b>}
            <button aria-label="关闭节点详情" onClick={()=>select([])}>×</button>
          </header>
          {!sel&&members.map(n=><button key={n.id} className="atlas-member" onClick={()=>setSel(n)}>
            {n.name}<small>{n.id} · v{n.version} · {n.evidence_count} 条证据</small>
          </button>)}
          {sel&&<div className="atlas-tools">
            <button onClick={()=>follow(sel)}>聚焦这条谱系</button>
            {byId.has(sel.parent_id)&&<button onClick={()=>{clear();select([byId.get(sel.parent_id)!]);setView("graph")}}>查看父节点</button>}
          </div>}
        {sel && (
          <div className="node-detail">
            <Collapse title="身份" defaultOpen>
              <div className="node-line"><b>{sel.name}</b></div>
              <div className="node-line">ID：{sel.id}　版本：v{sel.version}</div>
              <div className="node-line">生命周期：<span className={`lc lc-${sel.lifecycle}`}>{states[sel.lifecycle]||sel.lifecycle}</span></div>
              {sel.lifecycle === "candidate" && (
                <><button type="button" className="boundary-trigger"
                        title="隔离验证后可能转入试用或退役，不会直接生效"
                        onClick={() => void ipc.validateCandidate(sel.id)}>
                  验证候选
                </button><small> 验证可能使候选转入试用或退役。</small></>
              )}
              {sel.lifecycle === "probation" && (
                <div className="evo-trial-actions">
                  <button type="button" className="boundary-trigger"
                          title="在当前能力标签上开启受控试用"
                          onClick={() => void ipc.startTrial(sel.id, `tag:${primaryTag(sel)}`, 20)}>
                    开始试用
                  </button>
                  {trial?.node_id === sel.id && (
                    <>
                      <button type="button" className="boundary-trigger"
                              onClick={() => void ipc.trialReport(trial.id)}>
                        查看试用报告
                      </button>
                      <button type="button" className="boundary-trigger"
                              disabled={!trialReport?.passed || trialReport.trial_id!==trial.id}
                              onClick={() => void ipc.approveActive(trial.id, "本机所有者", "人工批准")}>
                        批准晋升 active
                      </button>
                      <button type="button" className="boundary-trigger"
                              onClick={() => void ipc.rejectTrial(trial.id, "人工拒绝")}>
                        拒绝退役
                      </button>
                    </>
                  )}
                </div>
              )}
              {sel.lifecycle === "active" && (
                <button type="button" className="boundary-trigger"
                        title="检查近 30 天是否退化；命中则自动退役并回退父节点"
                        onClick={() => void ipc.checkRollback(sel.id)}>
                  检查回滚
                </button>
              )}
              {trialReport?.node_id === sel.id && (
                <div className="evo-report">
                  <div>试用样本：子 {trialReport.child_samples} / 父 {trialReport.parent_samples}</div>
                  <div>成功率：{(trialReport.child_rate * 100).toFixed(1)}% / 父 {(trialReport.parent_rate * 100).toFixed(1)}%</div>
                  <div>返工率：{(trialReport.child_rework * 100).toFixed(1)}% / 父 {(trialReport.parent_rework * 100).toFixed(1)}%</div>
                  <div>成本：{trialReport.child_tokens} / 父 {trialReport.parent_tokens} token</div>
                  <div>{trialReport.reason}</div>
                </div>
              )}
            </Collapse>

            <Collapse title="能力" defaultOpen>
              <div className="node-line">父节点：{sel.parent_id || "（根节点）"}</div>
              <div className="node-line">能力标签：{sel.capability_tags.join("、") || "（无）"}</div>
              <div className="node-line">工具白名单：{sel.tools.join("、") || "（无）"}</div>
              <div className="node-line">策略偏好：{sel.strategy_bias || "（默认）"}</div>
              <div className="node-line">模型档位：{sel.model_tier || "（默认）"}</div>
              <div className="node-line">修改差异：{sel.diff || "（无）"}</div>
              <div className="node-line">证据条数：{sel.evidence_count}</div>
              {sel.prompt_suffix && <div className="node-line">能力提示：{sel.prompt_suffix}</div>}
            </Collapse>

            {(sel.reports?.length ?? 0) > 0 && (
              <Collapse title={<>进化审计 <small>（{sel.reports!.length}）</small></>}>
                {sel.reports!.map((report) => (
                  <div key={report.id} className="evo-report">
                    <div>{report.created_at} · {report.cause} · {report.triggered ? "已尝试" : "未触发"}</div>
                    <div>{report.reason}</div>
                    {report.promotion && (
                      <div>晋升：{report.promotion.promoted ? "是" : "否"} — {report.promotion.reason}</div>
                    )}
                    {report.promotion?.report && (
                      <div className="evo-boundaries">
                        结论：{report.promotion.report.verdict} · 样本 {report.promotion.report.total_samples}
                        {report.promotion.report.boundaries.map((b) => (
                          <div key={b.capability_tag}>
                            {b.capability_tag}：子 {b.node_rate.toFixed(2)}
                            [{b.node_ci.map((v) => v.toFixed(2)).join(",")}] / 父 {b.parent_rate.toFixed(2)}
                            [{b.parent_ci.map((v) => v.toFixed(2)).join(",")}]
                            {b.sample_enough ? "" : " · 样本不足"}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </Collapse>
            )}

            <Collapse title={<>证据索引 <small>（{sel.evidence?.length ?? 0}）</small></>}>
              {(sel.evidence?.length ?? 0) === 0 ? (
                <div className="side-empty">还没有关联证据。</div>
              ) : (
                sel.evidence!.slice(-8).map((e) => (
                  <div key={e.id} className="evo-evidence-row">
                    {e.kind} · {e.outcome} · {e.task_fingerprint || "无指纹"}
                  </div>
                ))
              )}
              <div className="node-line">创建时间：{sel.created_at || "—"}</div>
            </Collapse>
          </div>
        )}
      </aside>}
      </div></>}
    </div>
  );
}
