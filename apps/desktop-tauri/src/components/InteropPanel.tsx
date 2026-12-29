import { useEffect, useState } from "react";
import QRCode from "qrcode";
import { ipc } from "../lib/ipc";
import type { InteropStateMsg } from "../types/ipc";
import { ModalConfirm } from "./Dialog";
import "./interop.css";

function connLabel(s: string): string {
  if (s === "connected") return "已连接中继";
  if (s === "connecting") return "正在连接中继…";
  return "未连接中继";
}

export function InteropPanel() {
  const [st, setSt] = useState<InteropStateMsg | null>(null);
  const [qrSvg, setQrSvg] = useState("");
  const [qrText, setQrText] = useState("");
  const [relayUrl, setRelayUrl] = useState("");
  const [tip, setTip] = useState("");
  const [confirmUnpair, setConfirmUnpair] = useState(false);
  const [confirmRegen, setConfirmRegen] = useState(false);
  const [mode, setMode] = useState<"chat" | "task">("chat");
  const [draft, setDraft] = useState("");
  const [taskTitle, setTaskTitle] = useState("");
  const [busyId, setBusyId] = useState("");

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "interop.state") {
        setSt(m);
        setRelayUrl((prev) => prev || m.ws_url);
      } else if (m.type === "interop.ack") {
        if (m.qr_payload) setQrText(m.qr_payload);
        if (m.message) setTip(`${m.ok ? "✓" : "✗"} ${m.message}`);
        setBusyId("");
      }
    });
    void ipc.interopState();
    return () => { off(); };
  }, []);

  useEffect(() => {
    if (!qrText) { setQrSvg(""); return; }
    let cancelled = false;
    QRCode.toString(qrText, { type: "svg", margin: 1, width: 220 })
      .then((svg) => { if (!cancelled) setQrSvg(svg); })
      .catch(() => { if (!cancelled) setQrSvg(""); });
    return () => { cancelled = true; };
  }, [qrText]);

  const sendDraft = () => {
    const text = draft.trim();
    if (!text) return;
    setDraft("");
    if (mode === "chat") void ipc.interopChatSend(text);
    else void ipc.interopSendTask(taskTitle.trim() || text.slice(0, 24), text);
  };

  return (
    <div className="comms-right interop-panel">
      <div className="interop-head">
        <div>
          <h3>📱 我的手机 · 设备互联</h3>
          <p className="interop-sub">
            端到端加密直连，中继服务器看不到聊天和任务内容；手机派来的任务必须你在这里点「接受」才会执行。
          </p>
        </div>
        {st && (
          <button className="danger-text" onClick={() => setConfirmUnpair(true)}>解绑并清除配对</button>
        )}
      </div>

      {tip && <div className="interop-tip">{tip}<button onClick={() => setTip("")}>×</button></div>}

      <div className="interop-cards">
        <section className="interop-card">
          <h4>连接状态</h4>
          <div className="interop-status-row">
            <span className={`interop-dot ${st?.connection_state === "connected" ? "ok" : st?.connection_state === "connecting" ? "wait" : ""}`} />
            <strong>{connLabel(st?.connection_state || "disconnected")}</strong>
            <span className="interop-sep">·</span>
            <span className={st?.peer_online ? "interop-online" : "interop-dim"}>
              {st?.peer_online ? `手机「${st.peer_name || "手机"}」在线` : "手机当前不在线"}
            </span>
          </div>
          <p className="interop-kv">本机标识：<code>{st?.device_id || "…"}</code></p>
          {st?.peer_device_id && <p className="interop-kv">已锁定配对设备：<code>{st.peer_device_id}</code></p>}
          <div className="interop-mobile-push" style={{ marginTop: 10, padding: "10px 0", borderTop: "1px solid var(--border, rgba(128,128,128,.18))" }}>
            <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
              <input
                type="checkbox"
                aria-label="推送系统通知到手机"
                checked={st?.mobile_push ?? true}
                onChange={(e) => void ipc.interopMobilePushConfig(e.target.checked)}
              />
              <strong>推送系统通知到手机 YoAi</strong>
            </label>
            <p className="interop-dim" style={{ margin: "6px 0 8px", fontSize: 12 }}>
              电脑任务完成/失败、需要审批、线上守望告警与定时结果会作为手机原生系统通知直达（需手机端 ≥ v0.16.4 并保持互联保活）。平时低于阈值的短任务不打扰。
            </p>
            <button
              type="button"
              disabled={!st?.paired}
              onClick={() => void ipc.interopTestNotify()}
            >
              发送测试推送
            </button>
            <div style={{ marginTop: 10, paddingTop: 8, borderTop: "1px dashed var(--border, rgba(128,128,128,.18))" }}>
              <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  aria-label="自动接受手机派来的任务"
                  checked={st?.auto_accept_mobile ?? false}
                  onChange={(e) => void ipc.interopAutoAcceptConfig(e.target.checked)}
                />
                <strong>自动接受已配对手机派来的任务 / 图片</strong>
              </label>
              <p className="interop-dim" style={{ margin: "5px 0 0", fontSize: 12 }}>
                默认关闭：手机发来的任务需你在电脑前点「接受」。开启后（手机端 ≥ v0.16.5）可直接在手机给电脑发截图/照片修 bug、远程跑任务；电脑任务里的审批也可直接点手机通知横幅上的「允许 / 拒绝」按钮处理。
              </p>
            </div>
          </div>
          <label className="interop-field">
            <span>公网中继地址（已部署 Fly 香港/新加坡节点，一般无需修改）</span>
            <div className="interop-inline">
              <input className="modal-input" value={relayUrl} spellCheck={false}
                     onChange={(e) => setRelayUrl(e.target.value)} placeholder="wss://yoai-interop-relay.fly.dev/ws" />
              <button disabled={!relayUrl.trim() || relayUrl.trim() === st?.ws_url}
                      onClick={() => void ipc.interopRelayConfig(relayUrl.trim())}>保存</button>
            </div>
          </label>
        </section>

        <section className="interop-card">
          <h4>手机扫码配对</h4>
          <p className="interop-dim">
            {st?.peer_device_id
              ? "已完成配对。若手机已连上会自动同步在线状态；换手机时点击「重新生成配对码」扫码绑定新手机。"
              : "打开 YoAi 手机端 →「互联」→ 扫码，或点「复制配对串」在手机端手动粘贴。"}
          </p>
          {qrSvg ? (
            <div className="interop-qr-box">
              <div className="interop-qr" dangerouslySetInnerHTML={{ __html: qrSvg }} />
              <div className="interop-qr-actions">
                <button onClick={() => { void navigator.clipboard?.writeText(qrText); setTip("✓ 配对串已复制"); }}>复制配对串</button>
                <button onClick={() => setConfirmRegen(true)}>重新生成（换绑）</button>
              </div>
            </div>
          ) : (
            <button className="primary interop-gen-btn"
                    onClick={() => void ipc.interopQr(false, relayUrl.trim() || undefined)}>
              {st?.peer_device_id ? "显示当前配对二维码" : "生成配对二维码"}
            </button>
          )}
        </section>
      </div>

      <section className="interop-card interop-approval">
        <h4>手机发来的任务 · 待你确认（{st?.pending_offers.length ?? 0}）</h4>
        {(st?.pending_offers ?? []).length === 0 ? (
          <p className="interop-dim">暂无待确认任务。手机派来的任务会出现在这里，未经你点击接受绝不会自动执行。</p>
        ) : (
          <div className="interop-offer-list">
            {(st?.pending_offers ?? []).map((o) => (
              <div key={o.task_id} className="interop-offer">
                <div className="interop-offer-body">
                  <strong>{o.title || "未命名任务"}</strong>
                  <p>{o.goal}</p>
                  {o.context && <small>背景：{o.context}</small>}
                </div>
                <div className="interop-offer-btns">
                  <button className="primary" disabled={busyId === o.task_id}
                          onClick={() => { setBusyId(o.task_id); void ipc.interopAccept(o.task_id); }}>
                    接受并在电脑执行
                  </button>
                  <button disabled={busyId === o.task_id}
                          onClick={() => { setBusyId(o.task_id); void ipc.interopReject(o.task_id); }}>
                    拒绝
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {(st?.accepted_tasks.length ?? 0) > 0 && (
        <section className="interop-card">
          <h4>手机任务的执行情况</h4>
          <ul className="interop-task-list">
            {st!.accepted_tasks.map((t) => (
              <li key={t.task_id}>
                <span className={`interop-badge s-${t.state}`}>{t.state}</span>
                <div className="interop-task-body">
                  <strong>{t.title}</strong>
                  {t.summary && <p>{t.summary}</p>}
                </div>
                {t.state === "running" && (
                  <button onClick={() => void ipc.interopCancelTask(t.task_id)}>取消</button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="interop-card interop-chat-card">
        <div className="interop-chat-head">
          <h4>加密直连通道</h4>
          <div className="interop-seg">
            <button className={mode === "chat" ? "active" : ""} onClick={() => setMode("chat")}>发消息</button>
            <button className={mode === "task" ? "active" : ""} onClick={() => setMode("task")}>派任务给手机</button>
          </div>
        </div>
        <div className="interop-chat-log">
          {(st?.chat ?? []).length === 0 && <p className="interop-dim">还没有消息。这里可以和手机互发加密文本，或切换「派任务给手机」。</p>}
          {(st?.chat ?? []).map((c) => (
            <div key={c.id} className={`interop-bubble-row ${c.own ? "own" : ""}`}>
              <div className="interop-bubble">
                <small>{c.name}</small>
                <div>{c.text}</div>
              </div>
            </div>
          ))}
        </div>
        {mode === "task" && (
          <input className="modal-input" value={taskTitle} onChange={(e) => setTaskTitle(e.target.value)}
                 placeholder="任务标题（可选）" />
        )}
        <div className="comms-input-row interop-input-row">
          <textarea className="comms-input" rows={1} value={draft} onChange={(e) => setDraft(e.target.value)}
                    placeholder={mode === "chat" ? "发一条端到端加密消息给手机…" : "描述要手机执行的任务…"}
                    onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendDraft(); } }} />
          <button className="primary" disabled={!draft.trim() || !st?.paired} onClick={sendDraft}>发送</button>
        </div>
      </section>

      {confirmUnpair && (
        <ModalConfirm title="解除设备配对" text="确定解绑当前手机配对？"
                      detail="将清除本机保存的房间号与加密密钥，手机端将无法再连入；聊天记录保留在电脑上。"
                      okLabel="解绑" onCancel={() => setConfirmUnpair(false)}
                      onOk={() => { setConfirmUnpair(false); setQrText(""); void ipc.interopUnpair(); }} />
      )}
      {confirmRegen && (
        <ModalConfirm title="重新生成配对码" text="旧配对关系将失效"
                      detail="新配对码生成后，需要用新二维码重新扫码绑定。"
                      okLabel="重新生成" onCancel={() => setConfirmRegen(false)}
                      onOk={() => { setConfirmRegen(false); void ipc.interopQr(true, relayUrl.trim() || undefined); }} />
      )}
    </div>
  );
}
