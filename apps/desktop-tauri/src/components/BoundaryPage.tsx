import { PageRefresh } from "./PageRefresh";
import { AbilityAtlas, verdicts } from "./AbilityAtlas";
/** RSI R1 看板 + R2.1 shadow 触发：候选不进路由、不自动生效。
 *  2026-12-09 拆解：主表收敛为 5 列，返工率 / token / 正向 / Wilson 区间 / 生成候选收进点击展开的详情行。 */

import { Fragment, useCallback, useEffect, useState } from "react";
import { ipc } from "../lib/ipc";
import { Collapse } from "./Collapse";
import { EmptyState } from "./EmptyState";
import { Notice } from "./Notice";
import type { BoundaryRow, BoundaryStateMsg, NodeProfile } from "../types/ipc";

const STATUS_LABEL: Record<BoundaryRow["status"], string> = {
  healthy: "健康", watch: "观察", weak: "薄弱", insufficient: "样本不足",
};

const LIFECYCLE_LABEL: Record<string, string> = {
  active: "生效", candidate: "候选", probation: "试用", retired: "退役",
};

/** R6.1 节点能力画像：每个节点在每个标签上学到的胜率（只读，不影响路由）。 */
function ProfileSection({ profiles, pct }: { profiles: NodeProfile[]; pct: (v: number) => string }) {
  if (profiles.length === 0) return null;
  return (
    <section className="profile-section">
      <h3>节点能力画像</h3>
      <p className="boundary-note">
        按真实执行节点统计；后验 Beta(1+成功, 1+失败)。无法判定、修复前的样本不计入。
        R6.1 只做展示，路由仍按原规则选节点。
      </p>
      {profiles.map((node, index) => (
        <Collapse key={node.node_id} className="profile-node"
                  defaultOpen={profiles.length === 1 || index === 0}
                  title={
                    <span className="profile-node-head">
                      <b>{node.name || node.node_id}</b>
                      <code>{node.node_id}</code>
                      {node.lifecycle && (
                        <span className="profile-life">{LIFECYCLE_LABEL[node.lifecycle] ?? node.lifecycle}</span>
                      )}
                      <small>
                        {node.samples} 条证据
                        {node.declared_tags.length ? ` · 声明标签：${node.declared_tags.join("、")}` : ""}
                      </small>
                    </span>
                  }>
          {node.tags.length === 0 ? (
            <EmptyState text="这个节点还没有执行过任务。" />
          ) : (
            <table className="boundary-table">
              <thead>
                <tr><th>能力标签</th><th>成功 / 失败</th><th>后验均值 / Wilson 区间</th>
                  <th>未计入</th><th>token 中位数</th><th>反馈 +/−</th></tr>
              </thead>
              <tbody>
                {node.tags.map((t) => (
                  <tr key={t.tag}>
                    <td className="boundary-tag">{t.tag}</td>
                    <td>{t.wins} / {t.losses}</td>
                    <td>{t.decided ? <>{pct(t.posterior_mean)} <small>· [{pct(t.interval[0] ?? 0)}, {pct(t.interval[1] ?? 0)}]</small></> : <small>无可判定样本</small>}</td>
                    <td title="无法判定 / 早于修复基线">
                      {t.undecided + t.excluded ? <small>{t.undecided ? `无法判定 ${t.undecided}` : ""}{t.undecided && t.excluded ? " · " : ""}{t.excluded ? `修复前 ${t.excluded}` : ""}</small> : "—"}
                    </td>
                    <td>{t.median_tokens ? t.median_tokens.toLocaleString("zh-CN") : "—"}</td>
                    <td>{t.positive} / {t.negative}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Collapse>
      ))}
    </section>
  );
}

export function BoundaryPage({pin}:{pin?:React.ReactNode}) {
  const [report, setReport] = useState<BoundaryStateMsg["report"] | null>(null);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState("");
  const [openTags, setOpenTags] = useState<string[]>([]);

  const refresh = useCallback(() => {
    setLoading(true);
    void ipc.getBoundary().catch(() => setLoading(false));
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "boundary.state") {
        setReport(m.report);
        setLoading(false);
      }
      if (m.type === "rsi.triggered") {
        const made = m.decisions.filter((d) => d.created).length;
        const reason = m.decisions.find((d) => !d.created)?.reason ?? "";
        setNotice(made
          ? `已生成 ${made} 个 shadow 候选（未进路由，待隔离验证）`
          : `未生成候选：${reason || "当前边界不满足触发条件"}`);
      }
    });
    refresh();
    return off;
  }, [refresh]);

  const rows = report?.rows ?? [];
  const [filter,setFilter]=useState("全部");
  const [search,setSearch]=useState("");
  const visible=rows.filter(r=>(filter==="全部"||STATUS_LABEL[r.status]===filter)&&r.tag.toLowerCase().includes(search.trim().toLowerCase()));
  const weak = rows.filter((r) => r.status === "weak").length;
  const pct = (v: number) => `${(v * 100).toFixed(1)}%`;
  const toggle = (tag: string) =>
    setOpenTags((prev) => (prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag]));

  return (
    <div className="boundary-page evo-view">
      <header className="boundary-head">
        <div>
          <div className="settings-title">{pin}<h2>能力边界看板</h2></div>
          <p>近 {report?.window_days ?? 30} 天的执行记录与反馈 · 候选不会自动生效</p>
        </div>
        <PageRefresh source="boundary" />
      </header>

      {notice && <Notice onClose={() => setNotice("")}>{notice}</Notice>}
      <div className="boundary-summary">
        <div className="boundary-stat"><span>样本数</span><b>{report?.total ?? 0}</b></div>
        <div className="boundary-stat" title="纯聊天等没有可核对结果的任务，不算成功也不算失败，不进成功率分母"><span>无法判定</span><b>{report?.undecided ?? 0}</b></div>
        <div className="boundary-stat"><span>成功率</span><b>{report&&report.total>(report.undecided??0)?pct(report.success_rate):"—"}</b></div>
        <div className="boundary-stat"><span>返工率</span><b>{report?.total?pct(report.rework_rate):"—"}</b></div>
        <div className="boundary-stat"><span>薄弱边界</span><b>{weak}</b></div>
      </div>

      {rows.length>0&&<div className="evo-controls">
        {["全部",...Object.values(STATUS_LABEL)].map(label=><button key={label} aria-pressed={filter===label} onClick={()=>setFilter(label)}>{label}</button>)}
        <input type="search" aria-label="搜索能力标签" placeholder="搜索标签" value={search} onChange={e=>setSearch(e.target.value)}/>
      </div>}
      {visible.length>0&&<AbilityAtlas key={filter+search} rows={visible}/>}
      {!report ? <EmptyState loading={loading} kind={loading?"data":"error"} text={loading?"正在读取能力边界…":"读取能力边界失败"} retry={loading?undefined:refresh}/> : rows.length>0&&!visible.length?<EmptyState text="没有匹配的能力标签。"/>:rows.length === 0 ? (
        <EmptyState text="还没有能力边界数据。"
                    hint="完成任务并产生用户反馈后，这里会按能力标签点亮。" />
      ) : (
        <div className="boundary-table-wrap">
          <table className="boundary-table">
            <thead>
              <tr>
                <th>能力标签</th><th>样本</th><th>成功率</th><th>相对基线</th><th>状态</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((row) => {
                const ciLow = row.success_ci[0] ?? 0;
                const ciHigh = row.success_ci[1] ?? 0;
                const decided = verdicts(row);
                const open = openTags.includes(row.tag);
                return (
                  <Fragment key={row.tag}>
                    <tr className={open ? "boundary-row-open" : undefined}>
                      <td>
                        <button type="button" className="boundary-row-toggle" aria-expanded={open}
                                onClick={() => toggle(row.tag)}>
                          {open ? "▾" : "▸"}<span>{row.tag}</span>
                        </button>
                      </td>
                      <td title={[
                        row.undecided ? `其中 ${row.undecided} 条无法判定，不进成功率分母` : "",
                        row.excluded ? `另有 ${row.excluded} 条早于修复基线，不计入` : "",
                      ].filter(Boolean).join("；") || undefined}>
                        {row.total}
                        {row.undecided ? <small> · 可判定 {decided}</small> : null}
                        {row.excluded ? <small> · 修复前排除 {row.excluded}</small> : null}
                      </td>
                      <td>
                        {decided>0?<><div className="boundary-bar" title={`${pct(ciLow)}–${pct(ciHigh)}`}>
                          <span style={{ width: `${row.success_rate * 100}%` }} />
                          <i style={{ left: `${ciLow * 100}%` }} />
                          <i style={{ left: `${ciHigh * 100}%` }} />
                        </div>
                        <small>{pct(row.success_rate)}</small></>:"—"}
                      </td>
                      <td className={row.baseline_gap < 0 ? "boundary-neg" : "boundary-pos"}>
                        {decided>0?(row.baseline_gap >= 0 ? "+" : "")+(row.baseline_gap * 100).toFixed(1)+"pp":"—"}
                      </td>
                      <td>
                        <span className={`boundary-status st-${row.status}`}>
                          {STATUS_LABEL[row.status]}
                        </span>
                      </td>
                    </tr>
                    {open && (
                      <tr className="boundary-detail-row">
                        <td colSpan={5}>
                          <div className="boundary-detail-grid">
                            <div className="boundary-detail-item">
                              <span>Wilson 区间</span><b>{decided>0?"["+pct(ciLow)+", "+pct(ciHigh)+"]":"—"}</b>
                            </div>
                            <div className="boundary-detail-item">
                              <span>返工率</span><b>{pct(row.rework_rate)}</b>
                            </div>
                            <div className="boundary-detail-item">
                              <span>平均 token</span><b>{row.avg_tokens.toLocaleString("zh-CN")}</b>
                            </div>
                            <div className="boundary-detail-item">
                              <span>正向反馈</span><b>{row.positive}</b>
                            </div>
                            <div className="boundary-detail-item">
                              <span>可判定 / 无法判定 / 修复前</span>
                              <b>{decided} / {row.undecided ?? 0} / {row.excluded ?? 0}</b>
                            </div>
                          </div>
                          {row.status === "weak" && (
                            <div className="boundary-detail-actions">
                              <button type="button" className="boundary-trigger"
                                      title="生成 shadow 候选；不进路由、不自动生效"
                                      onClick={() => void ipc.triggerRsi([row.tag])}>
                                生成候选
                              </button>
                            </div>
                          )}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <ProfileSection profiles={report?.profiles ?? []} pct={pct} />
      <p className="boundary-note">
        状态规则：样本 &lt; 20 不下结论；返工率 ≥15% 进观察、≥25% 进薄弱；
        成功率 Wilson 上界低于基线 10pp 以上也进薄弱。看板不触发任何进化行为。
      </p>
    </div>
  );
}
