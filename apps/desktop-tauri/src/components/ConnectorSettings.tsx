import { useCallback, useEffect, useState } from "react";
import { ipc } from "../lib/ipc";
import { TelegramNotifyPanel } from "./TelegramNotifyPanel";
import "./ConnectorSettings.css";

type FieldSpec = { name: string; label: string; placeholder?: string };

type ConnectorInfo = {
  service: string;
  display_name: string;
  description: string;
  configured: boolean;
  token_masked: string;
  login?: string;
  scopes?: string[];
  enabled: boolean;
  meta?: { login?: string; scopes?: string | string[] };
  auth_hint?: string;
  token_url?: string;
  fields?: FieldSpec[];
};

type TestResult = { ok: boolean; detail: string; login?: string; scopes?: string; rate_remaining?: number | null };

function defaultFieldPlaceholder(f: FieldSpec): string {
  if (f.placeholder) return f.placeholder;
  return f.label;
}

function ConnectorCard({ item }: { item: ConnectorInfo }) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [showSecret, setShowSecret] = useState(false);
  const [busy, setBusy] = useState<string>("");
  const [notice, setNotice] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);

  const fields = item.fields && item.fields.length > 0 ? item.fields : null;
  const login = item.login || item.meta?.login || "";
  const scopes = Array.isArray(item.scopes) && item.scopes.length ? item.scopes.join(", ")
    : Array.isArray(item.meta?.scopes) ? item.meta.scopes.join(", ") : "";

  const collectArgs = (): Record<string, unknown> => {
    if (fields) {
      const out: Record<string, unknown> = { service: item.service };
      for (const f of fields) out[f.name] = (values[f.name] || "").trim();
      return out;
    }
    return { service: item.service, token: (values.token || "").trim() };
  };

  const hasDraft = fields
    ? fields.every((f) => (values[f.name] || "").trim().length > 0)
    : Boolean((values.token || "").trim());

  async function run(label: string, op: string, args: Record<string, unknown>, okText: (d: Record<string, unknown>) => string) {
    setBusy(label);
    setNotice(null);
    try {
      const res = await ipc.connectorRequest<Record<string, unknown>>(op, args);
      setNotice({ kind: "ok", text: okText(res || {}) });
      if (op === "save_token" || op === "import_from_keys" || op === "clear") {
        setValues({});
        setConfirmClear(false);
      }
      const data = (res?.connectors ? res : null) as { connectors: ConnectorInfo[] } | null;
      // 通过广播或直接派发 list 更新所有卡片：复用 IPC 快速刷新一次列表由父组件监听自定义事件完成
      window.dispatchEvent(new CustomEvent("yoai-connectors-changed"));
      void data;
    } catch (e) {
      setNotice({ kind: "err", text: e instanceof Error ? e.message : String(e) });
      setConfirmClear(false);
    } finally {
      setBusy("");
    }
  }

  const save = () => void run("save", "save_token", collectArgs(), (d) => {
    const t = d.test as TestResult | undefined;
    return t?.detail || "凭据已验证并加密保存。";
  });

  return (
    <div className="connector-card" data-service={item.service}>
      <div className="connector-card-head">
        <div>
          <strong>{item.display_name}</strong>
          <span className="connector-desc">{item.description}</span>
        </div>
        <div className="connector-head-right">
          <span className={`connector-badge ${item.configured && item.enabled ? "on" : ""}`}>
            {item.configured ? (item.enabled ? "已连接" : "已停用") : "未配置"}
          </span>
          {item.configured && (
            <span className="connector-mask">
              {login ? `${item.service === "render" ? "" : "@" + login} · ` : ""}{item.token_masked}
            </span>
          )}
        </div>
      </div>

      {scopes && item.service !== "r2" && <div className="connector-scopes">权限/范围：{scopes.slice(0, 200)}</div>}
      {item.service === "r2" && item.configured && <div className="connector-scopes">凭据已加密保存（含端点、Access Key 与 Secret）</div>}

      {fields ? (
        <div className="connector-fields">
          {fields.map((f, idx) => {
            const isSecret = idx === fields.length - 1;
            return (
              <label className="connector-field" key={f.name}>
                <span>{f.label}</span>
                <input
                  className="connector-input"
                  type={isSecret && !showSecret ? "password" : "text"}
                  autoComplete="off"
                  spellCheck={false}
                  placeholder={defaultFieldPlaceholder(f)}
                  value={values[f.name] || ""}
                  onChange={(e) => setValues((old) => ({ ...old, [f.name]: e.target.value }))}
                  disabled={!!busy}
                />
              </label>
            );
          })}
          <div className="connector-fields-toggle">
            <button type="button" className="connector-btn ghost" onClick={() => setShowSecret((v) => !v)}>
              {showSecret ? "隐藏敏感字段" : "显示敏感字段"}
            </button>
          </div>
        </div>
      ) : (
        <div className="connector-token-row">
          <input
            className="connector-input"
            type={showSecret ? "text" : "password"}
            autoComplete="off"
            spellCheck={false}
            placeholder={item.service === "github"
              ? (item.configured ? "输入新 Token 可替换已保存的 Token" : "粘贴 GitHub Personal Access Token（ghp_... 或 github_pat_...）")
              : (item.configured ? `输入新的 ${item.display_name} 凭据可替换` : `粘贴 ${item.display_name} Token / API Key`)}
            value={values.token || ""}
            onChange={(e) => setValues((old) => ({ ...old, token: e.target.value }))}
            disabled={!!busy}
          />
          <button type="button" className="connector-btn ghost" onClick={() => setShowSecret((v) => !v)}>
            {showSecret ? "隐藏" : "显示"}
          </button>
        </div>
      )}

      <div className="connector-actions">
        <button
          type="button"
          className="connector-btn primary"
          disabled={!hasDraft || !!busy}
          onClick={save}
        >
          {busy === "save" ? "正在测试连接…" : "测试并保存"}
        </button>
        {item.configured && (
          <button
            type="button"
            className="connector-btn"
            disabled={!!busy}
            onClick={() => void run("test", "test", { service: item.service }, (d) => {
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
          onClick={() => void run("import", "import_from_keys", { service: item.service }, (d) => {
            const t = d.test as TestResult | undefined;
            return `已从工作台钥匙库导入并连接成功。${t?.login && item.service !== "render" ? `账号 ${t.login}` : ""}${t?.detail && item.service === "render" ? `：${t.detail}` : ""}`;
          })}
        >
          {busy === "import" ? "查找钥匙中…" : "从钥匙库导入"}
        </button>
        {item.token_url && (
          <button
            type="button"
            className="connector-btn ghost"
            disabled={!!busy}
            onClick={() => void ipc.openExternal(item.token_url!).catch(() => {})}
          >
            {item.service === "github" ? "去 GitHub 生成 Token ↗" : `打开 ${item.display_name} 密钥页 ↗`}
          </button>
        )}
      </div>

      {item.configured && (
        <div className="connector-subrow">
          <button
            type="button"
            className="connector-btn ghost"
            disabled={!!busy}
            onClick={() => void run("toggle", item.enabled ? "disable" : "enable", { service: item.service }, () =>
              item.enabled ? `已临时停用 ${item.display_name}（凭据保留在本机）。` : `已重新启用 ${item.display_name}。`)}
          >
            {item.enabled ? "停用连接器" : "启用连接器"}
          </button>
          {confirmClear ? (
            <>
              <button
                type="button"
                className="connector-btn danger"
                disabled={!!busy}
                onClick={() => void run("clear", "clear", { service: item.service }, () => `已删除本机保存的 ${item.display_name} 凭据。`)}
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
      {notice && <div className={`connector-notice ${notice.kind}`} role="status">{notice.text}</div>}
    </div>
  );
}

export function ConnectorSettings({ tauri = true }: { tauri?: boolean }) {
  const [items, setItems] = useState<ConnectorInfo[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadErr, setLoadErr] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await ipc.connectorRequest<{ connectors: ConnectorInfo[] }>("list");
      setItems(res.connectors || []);
      setLoadErr("");
    } catch (e) {
      setLoadErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { if (tauri) void load(); }, [tauri, load]);
  useEffect(() => {
    const h = () => { void load(); };
    window.addEventListener("yoai-connectors-changed", h);
    return () => window.removeEventListener("yoai-connectors-changed", h);
  }, [load]);

  return (
    <div className="search-settings connector-settings" data-testid="connector-settings">
      <div className="search-settings-head">
        <div>
          <h2>外部服务连接器</h2>
          <p>把 GitHub、Gitee、Render 与 Cloudflare R2 接入 YoAi。凭据只在本机用系统 DPAPI 加密保存，对话和日志中永不出现明文；查信息直接放行，写操作按权限策略审批。</p>
        </div>
      </div>

      {!tauri && <p className="connector-hint">当前为预览环境，需在桌面应用中配置连接器。</p>}
      {tauri && loading && items.length === 0 && <p className="connector-hint">正在读取连接器状态…</p>}
      {loadErr && <div className="connector-notice err">{loadErr}</div>}

      <TelegramNotifyPanel />
      {tauri && items.filter((c) => c.service !== "telegram").map((c) => <ConnectorCard key={c.service} item={c} />)}

      {tauri && (
        <div className="connector-guide">
          <div className="connector-guide-title">接入后你可以直接对我说</div>
          <ul>
            <li>「帮我看看 GitHub 或 Gitee 仓库有哪些没关的 issue，整理一下优先级」</li>
            <li>「Render 上 yai-agent-core 线上日志最近有没有报错？把 ERROR 拉出来看看」</li>
            <li>「帮我看下 Cloudflare R2 某个桶里有哪些文件，给我生成一个临时下载链接」</li>
          </ul>
          <p className="connector-hint">
            提示：点击「从钥匙库导入」会自动读取工作台钥匙库中已存的对应钥匙（R2 需 R2-account id、R2-access key id、R2-secret access key 三项齐全）。
            合并 PR、暂停线上服务、删除 R2 文件、直写主分支等高危操作会强制弹窗审批。
          </p>
        </div>
      )}
    </div>
  );
}

export default ConnectorSettings;
