import { useCallback, useEffect, useState } from "react";
import { ipc } from "../lib/ipc";
import "./ConnectorSettings.css";

type ConnectorInfo = {
  service: string;
  display_name: string;
  description: string;
  configured: boolean;
  token_masked: string;
  enabled: boolean;
  meta?: { login?: string; scopes?: string | string[] };
  auth_hint?: string;
  token_url?: string;
};

type TestResult = { ok: boolean; detail: string; login?: string; scopes?: string; rate_remaining?: number | null };

function scopesText(meta: ConnectorInfo["meta"]): string {
  const s = meta?.scopes;
  if (Array.isArray(s)) return s.filter(Boolean).join(", ");
  return typeof s === "string" ? s.trim() : "";
}

export function ConnectorSettings({ tauri = true }: { tauri?: boolean }) {
  const [items, setItems] = useState<ConnectorInfo[]>([]);
  const [loading, setLoading] = useState(false);
  const [draftToken, setDraftToken] = useState("");
  const [showToken, setShowToken] = useState(false);
  const [busy, setBusy] = useState<string>("");
  const [notice, setNotice] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await ipc.connectorRequest<{ connectors: ConnectorInfo[] }>("list");
      setItems(res.connectors || []);
    } catch (e) {
      setNotice({ kind: "err", text: e instanceof Error ? e.message : String(e) });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { if (tauri) void load(); }, [tauri, load]);

  async function run(label: string, op: string, args: Record<string, unknown>, okText: (d: Record<string, unknown>) => string) {
    setBusy(label);
    setNotice(null);
    try {
      const res = await ipc.connectorRequest<Record<string, unknown>>(op, args);
      setNotice({ kind: "ok", text: okText(res || {}) });
      if (op === "save_token" || op === "import_from_keys" || op === "clear") {
        setDraftToken("");
        setConfirmClear(false);
      }
      const data = (res?.connectors ? res : null) as { connectors: ConnectorInfo[] } | null;
      if (data) setItems(data.connectors);
      else await load();
    } catch (e) {
      setNotice({ kind: "err", text: e instanceof Error ? e.message : String(e) });
      setConfirmClear(false);
    } finally {
      setBusy("");
    }
  }

  const gh = items.find((c) => c.service === "github") || {
    service: "github",
    display_name: "GitHub",
    description: "让 YoAi 直接查询与管理 GitHub 仓库、Issue、Pull Request、CI 检查与代码文件。",
    configured: false,
    token_masked: "",
    enabled: true,
    meta: {},
    token_url: "https://github.com/settings/tokens",
  };

  const scopes = scopesText(gh.meta);

  return (
    <div className="search-settings connector-settings" data-testid="connector-settings">
      <div className="search-settings-head">
        <div>
          <h2>外部服务连接器</h2>
          <p>把 GitHub 等外部服务接入 YoAi。Token 只在本机用系统 DPAPI 加密保存，对话和日志中永不出现明文；查信息直接放行，写操作按权限档位审批。</p>
        </div>
        <span className={`connector-badge ${gh.configured && gh.enabled ? "on" : ""}`}>
          {gh.configured ? (gh.enabled ? "已连接" : "已停用") : "未配置"}
        </span>
      </div>

      {!tauri && <p className="connector-hint">当前为预览环境，需在桌面应用中配置连接器。</p>}
      {tauri && loading && items.length === 0 && <p className="connector-hint">正在读取连接器状态…</p>}

      {tauri && (
        <>
          <div className="connector-card">
            <div className="connector-card-head">
              <div>
                <strong>{gh.display_name}</strong>
                <span className="connector-desc">{gh.description}</span>
              </div>
              {gh.configured && (
                <span className="connector-mask">
                  {gh.meta?.login ? `@${gh.meta.login} · ` : ""}{gh.token_masked}
                </span>
              )}
            </div>

            {scopes && <div className="connector-scopes">权限范围：{scopes}</div>}

            <div className="connector-token-row">
              <input
                className="connector-input"
                type={showToken ? "text" : "password"}
                autoComplete="off"
                spellCheck={false}
                placeholder={gh.configured ? "输入新 Token 可替换已保存的 Token" : "粘贴 GitHub Personal Access Token（ghp_... 或 github_pat_...）"}
                value={draftToken}
                onChange={(e) => setDraftToken(e.target.value)}
                disabled={!!busy}
              />
              <button type="button" className="connector-btn ghost" onClick={() => setShowToken((v) => !v)}>
                {showToken ? "隐藏" : "显示"}
              </button>
            </div>
            <div className="connector-actions">
              <button
                type="button"
                className="connector-btn primary"
                disabled={!draftToken.trim() || !!busy}
                onClick={() => void run("save", "save_token", { service: "github", token: draftToken.trim() }, (d) => {
                  const t = d.test as TestResult | undefined;
                  return t?.detail || "Token 已验证并加密保存。";
                })}
              >
                {busy === "save" ? "正在测试连接…" : "测试并保存"}
              </button>
              {gh.configured && (
                <button
                  type="button"
                  className="connector-btn"
                  disabled={!!busy}
                  onClick={() => void run("test", "test", { service: "github" }, (d) => {
                    const t = d.test as TestResult | undefined;
                    return `${t?.detail || "连接正常"}${typeof t?.rate_remaining === "number" ? `（剩余 API 额度 ${t.rate_remaining}）` : ""}`;
                  })}
                >
                  {busy === "test" ? "测试中…" : "测试已保存连接"}
                </button>
              )}
              <button
                type="button"
                className="connector-btn"
                disabled={!!busy}
                onClick={() => void run("import", "import_from_keys", { service: "github" }, (d) => {
                  const t = d.test as TestResult | undefined;
                  return `已从工作台钥匙库导入并连接成功。${t?.login ? `账号 @${t.login}` : ""}`;
                })}
              >
                {busy === "import" ? "查找钥匙中…" : "从钥匙库导入"}
              </button>
              <button
                type="button"
                className="connector-btn ghost"
                disabled={!!busy}
                onClick={() => void ipc.openExternal(gh.token_url || "https://github.com/settings/tokens").catch(() => {})}
              >
                去 GitHub 生成 Token ↗
              </button>
            </div>

            {gh.configured && (
              <div className="connector-subrow">
                <button
                  type="button"
                  className="connector-btn ghost"
                  disabled={!!busy}
                  onClick={() => void run("toggle", gh.enabled ? "disable" : "enable", { service: "github" }, () =>
                    gh.enabled ? "已临时停用 GitHub 连接器（Token 保留在本机）。" : "已重新启用 GitHub 连接器。")}
                >
                  {gh.enabled ? "停用连接器" : "启用连接器"}
                </button>
                {confirmClear ? (
                  <>
                    <button
                      type="button"
                      className="connector-btn danger"
                      disabled={!!busy}
                      onClick={() => void run("clear", "clear", { service: "github" }, () => "已删除本机保存的 GitHub Token。")}
                    >
                      确认清除 Token
                    </button>
                    <button type="button" className="connector-btn ghost" onClick={() => setConfirmClear(false)}>取消</button>
                  </>
                ) : (
                  <button type="button" className="connector-btn ghost danger-text" disabled={!!busy} onClick={() => setConfirmClear(true)}>
                    清除 Token
                  </button>
                )}
              </div>
            )}
          </div>

          {notice && <div className={`connector-notice ${notice.kind}`} role="status">{notice.text}</div>}

          <div className="connector-guide">
            <div className="connector-guide-title">接入后你可以直接对我说</div>
            <ul>
              <li>「帮我看看 Gi-Tuu/YoAi 有哪些没关的 issue，挑最重要的建个标签」</li>
              <li>「看下这个 PR 的 CI 检查过没过，没过的话帮我看下失败原因」</li>
              <li>「把这个 issue 整理成评论发到 #123 下面」（写操作会按权限策略弹审批）</li>
            </ul>
            <p className="connector-hint">提示：Fine-grained Token 建议勾选目标仓库的 Issues、Pull requests、Contents 读写权限与 Actions/Checks 读权限；写默认分支、合并/关闭 PR 会强制弹审批确认。</p>
          </div>
        </>
      )}
    </div>
  );
}

export default ConnectorSettings;
