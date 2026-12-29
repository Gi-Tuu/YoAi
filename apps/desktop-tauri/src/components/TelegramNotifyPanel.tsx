import { useCallback, useEffect, useState } from "react";
import { ipc } from "../lib/ipc";

interface NotifySettings {
  enabled: boolean;
  notify_task_done: boolean;
  task_min_duration_s: number;
  notify_task_error: boolean;
  notify_approval: boolean;
  quiet_enabled: boolean;
  quiet_start: string;
  quiet_end: string;
}

interface NotifyState {
  bot_configured: boolean;
  token_masked: string;
  bot_username: string;
  chat_bound: boolean;
  chat_label: string;
  settings: NotifySettings;
}

export function TelegramNotifyPanel() {
  const [state, setState] = useState<NotifyState | null>(null);
  const [token, setToken] = useState("");
  const [showTokenInput, setShowTokenInput] = useState(false);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const refresh = useCallback(async () => {
    try {
      const s = await ipc.connectorRequest<NotifyState>("notify.get", {}, 60000);
      setState(s);
      if (!s.bot_configured) setShowTokenInput(true);
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) });
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const runAction = async (key: string, op: string, args: Record<string, unknown> = {}) => {
    setBusy(key);
    setMsg(null);
    try {
      const res = await ipc.connectorRequest<NotifyState & { state?: NotifyState; detail?: string }>(op, args, 90000);
      setState(res.state ?? res);
      setMsg({ ok: true, text: res.detail || "已保存并生效。" });
      if (op === "notify.save_token") {
        setToken("");
        setShowTokenInput(false);
      }
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) });
      await refresh();
    } finally {
      setBusy("");
    }
  };

  const updatePatch = async (patch: Partial<NotifySettings>) => {
    if (!state) return;
    setState({ ...state, settings: { ...state.settings, ...patch } });
    try {
      const s = await ipc.connectorRequest<NotifyState>("notify.set", { patch }, 60000);
      setState(s);
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) });
      await refresh();
    }
  };

  const s = state?.settings;
  return (
    <div className="connector-card" style={{ borderColor: "color-mix(in srgb, #2f80ed 40%, var(--rule))" }}>
      <div className="connector-card-head">
        <div>
          <strong>📱 手机消息主动触达（Telegram）</strong>
          <span className="connector-desc">
            长任务跑完或异常时推送到手机；审批请求附「批准 / 拒绝」按钮，在手机上点一下电脑就继续执行。
          </span>
        </div>
        <span className={`connector-badge ${state?.bot_configured && state?.chat_bound && s?.enabled ? "on" : ""}`}>
          {state?.bot_configured && state?.chat_bound
            ? (s?.enabled ? "已启用" : "已暂停推送")
            : "待配置"}
        </span>
      </div>

      {/* Bot Token */}
      <div className="connector-fields">
        {state?.bot_configured && !showTokenInput ? (
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, fontSize: 13 }}>
            <span>
              机器人：{state.bot_username ? <code>@{state.bot_username}</code> : "已配置"}
              <span className="connector-mask" style={{ marginLeft: 8 }}>{state.token_masked}</span>
            </span>
            <button className="btn small" onClick={() => setShowTokenInput(true)}>更换 Token</button>
          </div>
        ) : (
          <label className="connector-field">
            <span>Bot Token（{state?.bot_configured ? "粘贴新 Token 替换" : "BotFather 给你的那串令牌"}）</span>
            <div className="connector-token-row">
              <input
                type="password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="123456789:AAH..."
                autoComplete="off"
              />
              <button
                className="btn primary"
                disabled={!token.trim() || !!busy}
                onClick={() => void runAction("save", "notify.save_token", { token: token.trim() })}
              >
                {busy === "save" ? "验证中…" : "保存并验证"}
              </button>
            </div>
          </label>
        )}
      </div>

      {state?.bot_configured && (
        <>
          {/* Chat ID 绑定 */}
          <div style={{ marginTop: 12, padding: "10px 12px", borderRadius: 8, background: "color-mix(in srgb, var(--dim) 8%, transparent)", fontSize: 12 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
              <span>
                {state.chat_bound
                  ? <>✅ 已绑定接收会话：{state.chat_label}</>
                  : <>⚠ 尚未绑定接收会话 —— 请先在 Telegram 打开 <code>@{state.bot_username || "你的Bot"}</code> 点「Start」或发一句话</>}
              </span>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <button
                  className="btn small"
                  disabled={!!busy}
                  onClick={() => void runAction("bind", "notify.bind_chat")}
                >
                  {busy === "bind" ? "读取中…" : state.chat_bound ? "重新绑定会话" : "自动获取并绑定 Chat ID"}
                </button>
                <button
                  className="btn primary small"
                  disabled={!!busy || !state.chat_bound}
                  onClick={() => void runAction("test", "notify.test")}
                >
                  {busy === "test" ? "发送中…" : "发送测试消息到手机"}
                </button>
              </div>
            </div>
          </div>

          {/* 开关组 */}
          {s && (
            <div className="connector-fields" style={{ gap: 10 }}>
              <label className="connector-check">
                <input type="checkbox" checked={s.enabled} onChange={(e) => void updatePatch({ enabled: e.target.checked })} />
                <span>启用主动消息推送（总开关）</span>
              </label>
              <label className="connector-check">
                <input
                  type="checkbox"
                  checked={s.notify_approval}
                  onChange={(e) => void updatePatch({ notify_approval: e.target.checked })}
                />
                <span>审批请求推送到手机（可直接点「批准 / 拒绝」远程放行，不受下方时长阈值限制）</span>
              </label>
              <div style={{ display: "flex", gap: 16, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
                <label className="connector-check" style={{ margin: 0 }}>
                  <input
                    type="checkbox"
                    checked={s.notify_task_done}
                    onChange={(e) => void updatePatch({ notify_task_done: e.target.checked })}
                  />
                  <span>长任务完成时推送，仅当运行超过</span>
                </label>
                <select
                  value={s.task_min_duration_s}
                  onChange={(e) => void updatePatch({ task_min_duration_s: Number(e.target.value) })}
                >
                  <option value={10}>10 秒</option>
                  <option value={30}>30 秒</option>
                  <option value={60}>1 分钟</option>
                  <option value={180}>3 分钟</option>
                  <option value={600}>10 分钟</option>
                </select>
              </div>
              <label className="connector-check">
                <input
                  type="checkbox"
                  checked={s.notify_task_error}
                  onChange={(e) => void updatePatch({ notify_task_error: e.target.checked })}
                />
                <span>任务失败 / 超时时立即推送（不受时长阈值限制）</span>
              </label>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", fontSize: 13 }}>
                <label className="connector-check" style={{ margin: 0 }}>
                  <input
                    type="checkbox"
                    checked={s.quiet_enabled}
                    onChange={(e) => void updatePatch({ quiet_enabled: e.target.checked })}
                  />
                  <span>夜间免打扰（期间不推结果，仅保留按钮回调能力）</span>
                </label>
                {s.quiet_enabled && (
                  <>
                    <input type="time" value={s.quiet_start} onChange={(e) => void updatePatch({ quiet_start: e.target.value })} />
                    <span>至</span>
                    <input type="time" value={s.quiet_end} onChange={(e) => void updatePatch({ quiet_end: e.target.value })} />
                  </>
                )}
              </div>
            </div>
          )}
        </>
      )}

      {msg && (
        <div className="connector-notice" style={{ marginTop: 10, color: msg.ok ? "#2f9e62" : "var(--danger, #d64545)", fontSize: 12 }}>
          {msg.text}
        </div>
      )}
      <span className="connector-desc" style={{ marginTop: 8 }}>
        隐私与安全：Token 经 Windows DPAPI 加密存本机；只响应绑定私聊账号的按钮点击，他人拉机器人进群无法批准操作。推送前自动脱敏密钥类字符串，且不开启远程指令执行（手机只能批已有审批，不能发新命令操控电脑）。
      </span>
    </div>
  );
}
