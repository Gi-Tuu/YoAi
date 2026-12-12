/** 技能包管理页：查看 skills.json 定义的技能与工具。
 *  2026-12-09：市场列表改表格（次要操作收进「更多」），JSON 配置收进「高级」折叠区。 */

import { useCallback, useEffect, useState } from "react";
import { open as openDir } from "@tauri-apps/plugin-dialog";
import { ipc } from "../lib/ipc";
import { Collapse } from "./Collapse";
import { EmptyState } from "./EmptyState";
import { Notice } from "./Notice";
import type { SkillCtResultMsg, SkillMarketStateMsg, SkillStateMsg } from "../types/ipc";

export function SkillPage() {
  const [status, setStatus] = useState<SkillStateMsg["status"] | null>(null);
  const [market, setMarket] = useState<SkillMarketStateMsg["status"] | null>(null);
  const [text, setText] = useState("{\n  \"skills\": []\n}");
  const [notice, setNotice] = useState("");
  const [remoteUrl, setRemoteUrl] = useState("");
  const [ctResult, setCtResult] = useState<SkillCtResultMsg["result"] | null>(null);

  const refresh = useCallback(() => {
    void ipc.getSkillStatus();
    void ipc.getSkillConfig();
    void ipc.getSkillMarket();
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "skill.state") setStatus(m.status);
      if (m.type === "skill.market.state") setMarket(m.status);
      if (m.type === "skill.config") setText(m.text);
      if (m.type === "skill.ack") setNotice(m.message);
      if (m.type === "skill.ct.result") setCtResult(m.result);
      if (m.type === "error" && m.stage === "skill") setNotice(m.message);
    });
    refresh();
    return off;
  }, [refresh]);

  const skills = status?.skills ?? [];
  const tools = status?.tools ?? [];

  return (
    <div className="mcp-page">
      <header className="boundary-head">
        <div>
          <h2>技能包</h2>
          <p>按需加载提示词与建议工具 · 配置保存在本地 · 不自动授权</p>
        </div>
        <button type="button" onClick={refresh}>↻ 刷新</button>
      </header>
      {notice && <Notice onClose={() => setNotice("")}>{notice}</Notice>}
      {ctResult && (
        <Notice kind={ctResult.ok ? "ok" : "error"} onClose={() => setCtResult(null)}>
          {ctResult.action === "anchor" ? "CT 锚定" : "CT 校验"}：
          {ctResult.ok ? "通过" : "失败"} · {ctResult.reason}
          {ctResult.sha256 ? ` · sha256=${ctResult.sha256.slice(0, 16)}` : ""}
          {ctResult.receipt_hash ? ` · 回执=${ctResult.receipt_hash.slice(0, 12)}` : ""}
        </Notice>
      )}

      <section className="mcp-card market-card">
        <div className="market-head">
          <h3>技能市场（{market?.items.length ?? 0}）</h3>
          <div className="mcp-actions">
            <input value={remoteUrl} onChange={(e) => setRemoteUrl(e.target.value)}
                   placeholder="https://…/catalog.json" aria-label="远程市场地址" />
            <button type="button" disabled={!remoteUrl.trim()}
                    onClick={() => void ipc.addRemoteSkillMarket(remoteUrl.trim())}>添加远程源</button>
            <button type="button" onClick={() => void ipc.refreshRemoteSkillMarket()}>刷新远程</button>
            <button type="button" onClick={() => void (async () => {
              const picked = await openDir({ directory: true, multiple: false, title: "选择技能包目录" });
              if (picked && typeof picked === "string") await ipc.addSkillMarket(picked);
            })()}>登记本地包</button>
          </div>
        </div>
        <div className="mcp-meta">
          本地透明日志：{market?.transparency?.entries ?? 0} 条 ·
          {market?.transparency?.valid === false ? "校验失败" : "校验通过"}
        </div>
        {(market?.items.length ?? 0) === 0 ? (
          <EmptyState text="市场为空。" hint="可发布当前技能或登记本地包。" />
        ) : (
          <table className="market-table">
            <thead>
              <tr>
                <th>名称</th><th>版本</th><th>来源</th><th>lock</th><th>远端 CT</th><th>操作</th>
              </tr>
            </thead>
            <tbody>
              {(market?.items ?? []).map((item) => (
                <tr key={item.name}>
                  <td>
                    <b>{item.name}</b>
                    <div className="mcp-meta">{item.description}</div>
                  </td>
                  <td>v{item.version}</td>
                  <td className="mcp-meta">
                    {item.source_type ?? "local"}
                    <div>{item.source}</div>
                  </td>
                  <td>{item.lock_exists ? "已生成" : "未生成"}</td>
                  <td className="mcp-meta">
                    {item.ct_url
                      ? `已登记 · sha256 ${(item.package_sha256 || "未安装").slice(0, 16)}${item.ct_receipt_hash ? ` · 回执 ${item.ct_receipt_hash.slice(0, 12)}` : ""}`
                      : "—"}
                  </td>
                  <td>
                    <div className="market-actions">
                      <button type="button" onClick={() => void ipc.installMarketSkill(item.name)}>安装</button>
                      <button type="button" onClick={() => void ipc.removeMarketSkill(item.name)}>移出市场</button>
                      {item.ct_url && item.package_sha256 && (
                        <details className="more-actions">
                          <summary>更多</summary>
                          <div>
                            <button type="button" onClick={() => void ipc.verifySkillCt(item.name)}>校验远端 CT</button>
                            <button type="button" onClick={() => void ipc.anchorSkillCt(item.name)}>锚定到远端 CT</button>
                          </div>
                        </details>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <div className="mcp-grid">
        <section className="mcp-card">
          <h3>可用技能（{skills.length}）</h3>
          {skills.length === 0 && <EmptyState text="还没有配置技能。" />}
          {skills.map((skill) => (
            <div key={skill.name} className="mcp-server">
              <div><b>{skill.name}</b><span>{skill.description}</span></div>
              <div className="mcp-meta">建议工具：{skill.tools.join(", ") || "无"}</div>
              <div className="mcp-meta">脚本：{status?.skills.find((s) => s.name === skill.name)?.scripts?.join(", ") || "无"}</div>
              <div className="mcp-meta">资源：{status?.skills.find((s) => s.name === skill.name)?.resources?.join(", ") || "无"}</div>
              <div className="mcp-meta">
                requirements：{status?.dependencies?.[skill.name]?.requirements_exists ? "已生成" : "未生成"}
                · lock：{status?.dependencies?.[skill.name]?.lock_exists ? "已生成" : "未生成"}
              </div>
              <div className="mcp-actions">
                <button type="button" onClick={() => void ipc.generateSkillRequirements(skill.name)}>生成 requirements</button>
                <button type="button" onClick={() => void ipc.generateSkillLock(skill.name)}>生成 lockfile</button>
                <button type="button" onClick={() => void ipc.publishMarketSkill(skill.name)}>发布到市场</button>
              </div>
              <pre className="mcp-stderr">{skill.prompt}</pre>
            </div>
          ))}
        </section>
        <section className="mcp-card">
          <h3>技能工具（{tools.length}）</h3>
          {tools.length === 0 && <EmptyState text="暂无技能工具。" />}
          <div className="mcp-tools">{tools.map((t) => <code key={t}>{t}</code>)}</div>
        </section>
      </div>

      <Collapse title="高级：skills.json（保存后立即重载）">
        <section className="mcp-card mcp-config">
          <textarea value={text} onChange={(e) => setText(e.target.value)}
                    aria-label="技能配置" spellCheck={false} />
          <div className="mcp-actions">
            <button type="button" onClick={() => void ipc.setSkillConfig(text)}>保存并重载</button>
            <button type="button" onClick={() => void ipc.reloadSkills()}>仅重载</button>
          </div>
          <p className="boundary-note">
            技能第一阶段只提供提示词与建议工具；工具调用仍走当前权限档位。
          </p>
        </section>
      </Collapse>
    </div>
  );
}
