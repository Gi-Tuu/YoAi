import { useCallback, useEffect, useMemo, useState } from "react";
import "./workbench.css";
import { fmtIso, fmtNum, useNotice, useWorkbenchSync, wbRequest } from "./client";
import { ipc } from "../../lib/ipc";

interface Daily { date: string; count: number; uniques: number }
interface RepoStat {
  name: string; url: string; description?: string; error?: string; status?: string;
  stars: number; forks: number;
  views: { total: number; uniques: number; daily: Daily[] } | null;
  clones: { total: number; uniques: number; daily: Daily[] } | null;
  downloads: number; release_count: number;
  referrers: { name: string; count: number; uniques: number }[];
  paths: { path: string; title: string; count: number; uniques: number }[];
  releases: { tag: string; name: string; downloads: number; published: string }[];
  longterm: Record<string, number | string>;
  snapshots: { count: number; last: string | null; list: { date: string; views: number; uniques: number; stars: number; clones: number }[] };
}
interface TrafficOverview {
  at?: string; repos?: RepoStat[]; refresh?: number; cached?: boolean; refreshing?: boolean;
  has_token?: boolean; config_repos?: string[];
  config?: { repos: string[]; refresh: number; token_masked: string; has_token: boolean };
}

export function TrafficPanel() {
  const [data, setData] = useState<TrafficOverview | null>(null);
  const [repoName, setRepoName] = useState("");
  const [tab, setTab] = useState<"overview" | "sources" | "releases" | "snapshots" | "settings">("overview");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [notice, showNotice] = useNotice();
  const [cfgRepos, setCfgRepos] = useState("");
  const [cfgToken, setCfgToken] = useState("");
  const [cfgRefresh, setCfgRefresh] = useState("600");
  const [starsRepo, setStarsRepo] = useState("");
  const [stars, setStars] = useState<{ login: string; avatar_url: string }[] | null>(null);
  const [starsLoading, setStarsLoading] = useState(false);

  const load = useCallback(async (force = false) => {
    if (force) setBusy(true);
    try {
      const r = await wbRequest<TrafficOverview>("traffic.overview", { force });
      setData(r);
      setErr("");
      if (r) {
        setRepoName((prev) => (prev && (r.repos || []).some((x) => x.name === prev) ? prev : (r.repos?.[0]?.name || "")));
        if (r.config) {
          setCfgRepos((r.config.repos || []).join("\n"));
          setCfgRefresh(String(r.config.refresh || 600));
        }
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
      setBusy(false);
    }
  }, []);

  useEffect(() => { void load(false); }, [load]);
  useWorkbenchSync("traffic", () => { void load(false); });

  const repos = data?.repos || [];
  const current = useMemo(
    () => repos.find((r) => r.name === repoName) || repos[0] || null,
    [repos, repoName],
  );

  async function takeSnapshot() {
    setBusy(true);
    try {
      const r = await wbRequest<{ results?: { repo: string; ok?: boolean; error?: string }[] }>("traffic.snapshot", { repo: current?.name || "" });
      const failed = (r?.results || []).filter((x) => x && x.ok === false);
      if (failed.length && failed[0]?.error) showNotice(failed[0]?.error || "");
      else showNotice(`已保存 ${current?.name || ""} 的数据快照`);
      await load(true);
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveConfig() {
    setBusy(true);
    try {
      const r = await wbRequest<TrafficOverview>("traffic.save_config", {
        repos: cfgRepos, token: cfgToken.trim() ? cfgToken.trim() : null, refresh: cfgRefresh,
      });
      setData(r);
      setCfgToken("");
      if (r) {
        setRepoName((prev) => (prev && (r.repos || []).some((x) => x.name === prev) ? prev : (r.repos?.[0]?.name || "")));
      }
      showNotice("监控配置已保存，正在后台拉取最新数据…");
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function openStars(name: string) {
    setStarsRepo(name); setStars(null); setStarsLoading(true);
    try {
      const r = await wbRequest<{ stars?: { login: string; avatar: string }[] }>("traffic.stars", { repo: name });
      setStars((r?.stars || []).map((u) => ({ login: u.login, avatar_url: u.avatar })));
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
      setStars([]);
    } finally {
      setStarsLoading(false);
    }
  }

  const dailyRows = current?.views?.daily || [];
  const maxDaily = useMemo(() => {
    let m = 1;
    for (const d of dailyRows) m = Math.max(m, d.count || 0);
    return m;
  }, [dailyRows]);

  return (
    <div className="wb-panel wb-traffic-panel" aria-label="私人工作台 · 流量" style={{ position: "relative" }}>
      <div className="wb-bar wb-bar-tight">
        <span className="wb-muted wb-grow" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {data?.at ? `更新 ${data.at}${data.cached ? " · 本地缓存" : ""}${data.refreshing || busy ? " · 刷新中" : ""}` : "仓库流量监控"}
          {data?.has_token ? "" : " · 未配 Token"}
        </span>
        <button type="button" className="ghost" onClick={() => void takeSnapshot()} disabled={busy || !repos.length}>存快照</button>
        <button type="button" disabled={busy || loading} onClick={() => void load(true)}>{busy ? "拉取中…" : "刷新"}</button>
      </div>

      {repos.length > 0 && (
        <div className="wb-chips">
          {repos.map((r) => (
            <button key={r.name} type="button" className={current?.name === r.name ? "on" : ""}
                    aria-pressed={current?.name === r.name} onClick={() => setRepoName(r.name)}>
              {r.name.split("/").pop()}
            </button>
          ))}
        </div>
      )}
      <div className="wb-chips" style={{ borderTop: "none", paddingTop: 4, paddingBottom: 5 }}>
        {([
          ["overview", "概览"], ["sources", "来源与页面"], ["releases", "Release 下载"],
          ["snapshots", "历史快照"], ["settings", "设置"],
        ] as const).map(([k, label]) => (
          <button key={k} type="button" className={tab === k ? "on" : ""} aria-pressed={tab === k} onClick={() => setTab(k)}>{label}</button>
        ))}
      </div>

      {notice && <div className="wb-notice" role="status">{notice}</div>}
      {err && <div className="wb-err" role="alert">{err}</div>}

      <div className="wb-scroll">
        {loading && <div className="wb-empty">正在读取流量数据…</div>}
        {!loading && tab === "settings" && (
          <div className="wb-card">
            <div className="wb-card-top"><strong>监控设置</strong></div>
            <label className="wb-muted" style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              监控仓库（每行一个 owner/repo）
              <textarea rows={5} aria-label="监控仓库列表" className="wb-mono" value={cfgRepos}
                        onChange={(e) => setCfgRepos(e.target.value)} placeholder={"Gi-Tuu/AMBRACE"} />
            </label>
            <label className="wb-muted" style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              GitHub Token（私有仓库必需，公开仓库可不填）
              <input type="password" aria-label="GitHub Token" value={cfgToken}
                     placeholder={data?.config?.has_token ? `已配置（${data.config.token_masked || "***"}），留空不改` : "ghp_…（留空不修改）"}
                     onChange={(e) => setCfgToken(e.target.value)} />
            </label>
            <label className="wb-muted" style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              自动刷新间隔（秒，最小 60）
              <input type="number" aria-label="自动刷新秒数" min={60} value={cfgRefresh} onChange={(e) => setCfgRefresh(e.target.value)} />
            </label>
            <div className="wb-actions">
              <button type="button" className="primary" disabled={busy} onClick={() => void saveConfig()}>保存配置</button>
            </div>
          </div>
        )}

        {!loading && tab !== "settings" && !repos.length && (
          <div className="wb-empty">
            <strong>还没有监控的仓库</strong>
            <span>添加 GitHub 仓库（owner/repo）后即可追踪访问量、克隆与 Star。</span>
            <button type="button" className="primary" onClick={() => setTab("settings")}>添加监控仓库</button>
          </div>
        )}

        {!loading && tab !== "settings" && current && (
          <>
            <div className="wb-card-top">
              <div style={{ minWidth: 0 }}>
                <strong style={{ fontSize: 14 }}>{current.name}</strong>
                {current.description && <div className="wb-muted" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{current.description}</div>}
              </div>
              <div className="wb-actions" style={{ flex: "none" }}>
                <button type="button" onClick={() => void openStars(current.name)}>Star 墙</button>
                <button type="button" className="ghost" onClick={() => void ipc.openExternal(current.url)}>GitHub ↗</button>
              </div>
            </div>

            {current.error && <div className="wb-err">拉取失败：{current.error}（{current.status === "restricted" ? "Token 缺少权限" : "请检查仓库名或网络"}）</div>}

            {tab === "overview" && (
              <>
                <div className="wb-kpis">
                  <div className="wb-kpi">
                    <div className="wb-kpi-label">14 天浏览</div>
                    <div className="wb-kpi-num">{fmtNum(current.views?.total)}</div>
                    <div className="wb-kpi-sub">独立访客 {fmtNum(current.views?.uniques)}</div>
                  </div>
                  <div className="wb-kpi">
                    <div className="wb-kpi-label">14 天克隆</div>
                    <div className="wb-kpi-num">{fmtNum(current.clones?.total)}</div>
                    <div className="wb-kpi-sub">独立克隆 {fmtNum(current.clones?.uniques)}</div>
                  </div>
                  <div className="wb-kpi">
                    <div className="wb-kpi-label">累计克隆下载</div>
                    <div className="wb-kpi-num">{fmtNum(current.downloads)}</div>
                    <div className="wb-kpi-sub">{current.release_count} 个 Release</div>
                  </div>
                  <div className="wb-kpi">
                    <div className="wb-kpi-label">Star / Fork</div>
                    <div className="wb-kpi-num">{fmtNum(current.stars)}</div>
                    <div className="wb-kpi-sub">{fmtNum(current.forks)} Forks</div>
                  </div>
                </div>
                <div className="wb-card">
                  <div className="wb-card-top">
                    <span className="wb-muted">14 天访问趋势</span>
                    <span className="wb-weak">长期累计浏览 {fmtNum(current.longterm?.views)}（本地快照 {current.snapshots?.count ?? 0} 份）</span>
                  </div>
                  {dailyRows.length ? (
                    <div className="wb-bars" role="img" aria-label="14天访问趋势柱状图">
                      {dailyRows.map((d) => (
                        <div className="wb-bar-col" key={d.date} title={`${d.date}：${d.count} 次浏览，${d.uniques} 位访客`}>
                          <div className="wb-bar-rect" style={{ height: `${Math.max(3, Math.round((d.count / maxDaily) * 62))}px` }} />
                        </div>
                      ))}
                    </div>
                  ) : <div className="wb-muted">暂无浏览趋势数据（需 Token 拥有仓库 push 权限）</div>}
                  {!!dailyRows.length && (
                    <div className="wb-bar-date" style={{ display: "flex", justifyContent: "space-between" }}>
                      <span>{dailyRows[0]?.date.slice(5)}</span>
                      <span>{dailyRows[dailyRows.length - 1]?.date.slice(5)}</span>
                    </div>
                  )}
                </div>
                <div className="wb-card">
                  <div className="wb-card-top"><span className="wb-muted">热门来源 Top 5</span></div>
                  {current.referrers.length ? (
                    <table className="wb-table"><tbody>
                      {current.referrers.map((r) => (
                        <tr key={r.name}><td>{r.name}</td><td className="num">{fmtNum(r.count)}</td><td className="num wb-muted">{fmtNum(r.uniques)} 人</td></tr>
                      ))}
                    </tbody></table>
                  ) : <div className="wb-muted">暂无来源数据</div>}
                </div>
              </>
            )}

            {tab === "sources" && (
              <>
                <div className="wb-card">
                  <strong>访问来源</strong>
                  {current.referrers.length ? (
                    <table className="wb-table">
                      <thead><tr><th>来源</th><th className="num">浏览</th><th className="num">访客</th></tr></thead>
                      <tbody>{current.referrers.map((r) => (
                        <tr key={r.name}><td>{r.name}</td><td className="num">{fmtNum(r.count)}</td><td className="num">{fmtNum(r.uniques)}</td></tr>
                      ))}</tbody>
                    </table>
                  ) : <div className="wb-muted">暂无来源统计</div>}
                </div>
                <div className="wb-card">
                  <strong>热门页面与路径</strong>
                  {current.paths.length ? (
                    <table className="wb-table">
                      <thead><tr><th>路径</th><th className="num">浏览</th><th className="num">访客</th></tr></thead>
                      <tbody>{current.paths.map((p) => (
                        <tr key={p.path}><td className="wb-mono" style={{ wordBreak: "break-all" }}>{p.path}</td>
                          <td className="num">{fmtNum(p.count)}</td><td className="num">{fmtNum(p.uniques)}</td></tr>
                      ))}</tbody>
                    </table>
                  ) : <div className="wb-muted">暂无热门路径</div>}
                </div>
              </>
            )}

            {tab === "releases" && (
              <div className="wb-card">
                <div className="wb-card-top"><strong>Release 与资产下载</strong><span className="wb-muted">累计 {fmtNum(current.downloads)} 次下载</span></div>
                {current.releases.length ? (
                  <table className="wb-table">
                    <thead><tr><th>版本</th><th>发布日期</th><th className="num">下载量</th></tr></thead>
                    <tbody>{current.releases.map((r) => (
                      <tr key={r.tag}>
                        <td><button type="button" className="wb-link" onClick={() => void ipc.openExternal(`${current.url}/releases/tag/${encodeURIComponent(r.tag)}`)}>{r.tag}</button></td>
                        <td className="wb-muted">{fmtIso(r.published) || "—"}</td>
                        <td className="num">{fmtNum(r.downloads)}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                ) : <div className="wb-muted">该仓库还没有发布 Release</div>}
              </div>
            )}

            {tab === "snapshots" && (
              <div className="wb-card">
                <div className="wb-card-top">
                  <strong>本地历史快照</strong>
                  <button type="button" className="primary" disabled={busy} onClick={() => void takeSnapshot()}>立即存一次</button>
                </div>
                <div className="wb-muted">GitHub 官方只保留 14 天明细，定期存快照可以累积长期趋势（当前 {current.snapshots?.count ?? 0} 份，最近 {current.snapshots?.last || "—"}）。</div>
                {!!current.snapshots?.list?.length && (
                  <table className="wb-table">
                    <thead><tr><th>日期</th><th className="num">浏览</th><th className="num">克隆</th><th className="num">Star</th></tr></thead>
                    <tbody>{current.snapshots.list.slice().reverse().slice(0, 40).map((s, i) => (
                      <tr key={`${s.date}-${i}`}><td>{s.date}</td><td className="num">{fmtNum(s.views)}</td><td className="num">{fmtNum(s.clones)}</td><td className="num">{fmtNum(s.stars)}</td></tr>
                    ))}</tbody>
                  </table>
                )}
              </div>
            )}
          </>
        )}
      </div>

      {starsRepo && (
        <div className="wb-overlay" aria-label="Star 墙">
          <div className="wb-bar">
            <strong className="wb-grow">Star 墙 · {starsRepo}</strong>
            <button type="button" onClick={() => setStarsRepo("")}>关闭</button>
          </div>
          <div className="wb-scroll">
            {starsLoading && <div className="wb-empty">正在拉取 Star 用户列表…</div>}
            {stars && !stars.length && <div className="wb-empty">还没有人点亮 Star，去分享给你的朋友们吧</div>}
            {stars && !!stars.length && (
              <div className="wb-stars-grid">
                {stars.map((u) => <StarAvatar key={u.login} login={u.login} url={u.avatar_url} />)}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function StarAvatar({ login, url }: { login: string; url: string }) {
  const [broken, setBroken] = useState(false);
  return (
    <button type="button" className="wb-star" title={login} style={{ border: "none", background: "none", padding: 0 }}
            onClick={() => void ipc.openExternal(`https://github.com/${login}`)}>
      {!broken && url ? (
        <img src={url} alt={login} loading="lazy" onError={() => setBroken(true)} />
      ) : (
        <div className="wb-star-fallback">{(login || "?").slice(0, 1).toUpperCase()}</div>
      )}
      <span>{login}</span>
    </button>
  );
}
