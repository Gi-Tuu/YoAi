import { EmptyState } from "./EmptyState";
import { Notice } from "./Notice";
/** 消息通道设置：Telegram 双向对话（含内联按钮审批）+ 群机器人出站推送
 *  （飞书 / 钉钉 / 企业微信 / Discord）。密钥只写不读回：留空表示保持原值。 */

import { useCallback, useEffect, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import type { ChannelConfigView, ChannelPlatformStatus, ChannelStateMsg } from "../types/ipc";
import "./ChannelSettings.css";

const ORDER = ["telegram", "feishu", "dingtalk", "wecom", "discord"] as const;
type PlatformId = (typeof ORDER)[number];

type Draft = {
  enabled: boolean;
  bot_token: string;
  allowed_users: string;
  notify_chat_id: string;
  webhook_url: string;
  secret: string;
  min_done_seconds: string;
};

const NOTIFY_LABELS: Record<"done" | "failed" | "approval", string> = {
  done: "任务完成",
  failed: "任务失败",
  approval: "需要审批",
};

const HINTS: Record<PlatformId, string> = {
  telegram: "在 Telegram 里找 @BotFather 创建机器人拿 token；私聊直接发文字就是派任务。群聊需要 @机器人 或发 / 指令。",
  feishu: "飞书群 → 设置 → 群机器人 → 添加「自定义机器人」，复制 webhook 地址；开了签名校验就填密钥。",
  dingtalk: "钉钉群 → 机器人 → 添加「自定义机器人」，复制 webhook 地址；安全设置选加签时填密钥。",
  wecom: "企业微信群 → 添加群机器人 → 复制 webhook 地址。",
  discord: "Discord 频道 → 编辑频道 → 整合 → Webhook → 新建，复制 webhook URL。",
};

function emptyDraft(): Draft {
  return { enabled: false, bot_token: "", allowed_users: "", notify_chat_id: "", webhook_url: "", secret: "", min_done_seconds: "0" };
}

function draftFromConfig(cfg: ChannelConfigView | null): Record<string, Draft> {
  const out: Record<string, Draft> = {};
  if (!cfg) return out;
  for (const name of ORDER) {
    const p = cfg.platforms[name];
    out[name] = {
      enabled: !!p?.enabled,
      bot_token: "",
      allowed_users: (p?.allowed_users ?? []).join(", "),
      notify_chat_id: p?.notify_chat_id ?? "",
      webhook_url: "",
      secret: "",
      min_done_seconds: String(p?.min_done_seconds ?? 0),
    };
  }
  return out;
}

function Switch({ checked, disabled, label, onChange }: {
  checked: boolean; disabled?: boolean; label: string; onChange: (next: boolean) => void;
}) {
  return (
    <button type="button" role="switch" aria-label={label} aria-checked={checked}
            disabled={disabled} className={`settings-switch${checked ? " is-on" : ""}`}
            onClick={() => onChange(!checked)}>
      <span aria-hidden="true" />
    </button>
  );
}

const marks:Record<PlatformId,string>={
  telegram:"M3 11L21 4L17 20L10 15L16 9L7 13Z",
  feishu:"M3 7L10 11L19 3L14 13L4 16L3 7ZM7 18L16 15L21 8L19 18L12 21Z",
  dingtalk:"M4 4L20 9L15 16L17 16L10 22L11 17L6 15L13 14L5 11L14 11Z",
  wecom:"M12 16H8L4 19L5 14Q1 10 5 6Q10 2 16 6L17 8M11 14Q11 9 17 9Q23 10 21 16L21 20L18 18Q12 19 11 14ZM15 13h.4M18 13h.4",
  discord:"M3 17Q3 10 6 6L10 5L11 7H14L15 5L19 6Q22 11 21 17L17 19L15 17H9L7 19ZM9 12v2M15 12v2"
};

export function ChannelSettings({motion=true}:{motion?:boolean}) {
  const [selected,select]=useState<PlatformId>("telegram");
  const [dirty,setDirty]=useState<string[]>([]);
  const unsaved=useRef(new Set<string>());
  const saving=useRef<PlatformId|null>(null);
  const latest=useRef<ChannelConfigView|null>(null);
  const [failed,setFailed]=useState(false);
  const reject=(error:unknown)=>{
    saving.current=null;setBusy("");setFailed(true);setNotice(String(error));
  };
  const [cfg, setCfg] = useState<ChannelConfigView | null>(null);
  const [st, setSt] = useState<ChannelStateMsg | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = useCallback(() => {
    setNotice("");
    void ipc.getChannelState().catch(reject);
    void ipc.getChannelConfig().catch(reject);
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "channel.state") {
        setSt(m);
      } else if (m.type === "channel.config") {
        setCfg(m.config);
        latest.current=m.config;
        const keep=Array.from(unsaved.current);
        setDrafts(prev=>{
          const next=draftFromConfig(m.config);
          for(const id of keep)if(prev[id])next[id]=prev[id];
          return next;
        });
      } else if (m.type === "channel.ack") {
        const id=saving.current;
        if(id&&m.command==="channel.config_set"){
          if(m.ok){
            unsaved.current.delete(id);
            setDirty(Array.from(unsaved.current));
            const saved=draftFromConfig(latest.current)[id]??emptyDraft();
            setDrafts(prev=>({...prev,[id]:saved}));
          }
          saving.current=null;
        }
        setFailed(!m.ok);
        setBusy("");
        setNotice(m.message || (m.ok ? "完成" : "失败"));
      }
    });
    refresh();
    return off;
  }, [refresh]);

  const patchDraft = (name: PlatformId, key: keyof Draft, value: string | boolean) => {
    unsaved.current.add(name);
    setDirty(Array.from(unsaved.current));
    setDrafts(prev => {
      const cur = prev[name] ?? emptyDraft();
      return { ...prev, [name]: { ...cur, [key]: value } };
    });
  };

  const savePlatform = (name: PlatformId) => {
    const d = drafts[name] ?? emptyDraft();
    const fields: Record<string, unknown> = { enabled: d.enabled };
    if (name === "telegram") {
      fields.bot_token = d.bot_token;
      fields.allowed_users = d.allowed_users.split(/[,，\s]+/).map(s => s.trim()).filter(Boolean);
      fields.notify_chat_id = d.notify_chat_id.trim();
      fields.min_done_seconds = Math.max(0, Math.min(3600, parseInt(d.min_done_seconds, 10) || 0));
    } else {
      fields.webhook_url = d.webhook_url;
      if (name === "feishu" || name === "dingtalk") fields.secret = d.secret;
    }
    saving.current=name;
    setBusy(`${name}:save`);
    setNotice("");
    void ipc.setChannelConfig({ platforms: { [name]: fields } }).catch(reject);
  };

  const testPlatform = (name: PlatformId) => {
    setBusy(`${name}:test`);
    setNotice("");
    void ipc.testChannel(name).catch(reject);
  };

  const toggleGlobal = () => {
    if (!cfg) return;
    setBusy("global");
    void ipc.setChannelConfig({ enabled: !cfg.enabled }).catch(reject);
  };

  const toggleNotify = (kind: "done" | "failed" | "approval") => {
    if (!cfg) return;
    setBusy("notify");
    void ipc.setChannelConfig({ notify: { [kind]: !cfg.notify[kind] } }).catch(reject);
  };

  if (!cfg) {
    return (
      <div className="channel-settings">
        <EmptyState kind={notice?"error":"letter"} loading={!notice} text={notice||"正在读取消息通道配置…"} retry={notice?refresh:undefined}/>
      </div>
    );
  }

  return (
    <div className="channel-settings" data-settings-dirty={dirty.length>0} data-motion={motion}>
      <header className="channel-head">
        <div className="channel-summary">
          <strong>{st?ORDER.filter(n=>cfg.enabled&&cfg.platforms[n]?.enabled&&cfg.platforms[n]?.configured&&st.platforms[n]?.ok).length:"—"} / {ORDER.length} 可用</strong>
          <span>{st?.running_chats??"—"} 个进行中的会话</span><span>{st?.pending_approvals??"—"} 项待审批</span>
        </div>
        <button type="button" className="channel-ghost" disabled={!!busy} onClick={refresh}>↻ 刷新</button>
      </header>

      {notice && <Notice kind={failed?"error":"ok"} onClose={()=>setNotice("")}>{notice}</Notice>}

      <div className="channel-global">
        <div className="channel-global-copy">
          <b>启用消息通道</b>
          <small>{cfg.enabled
            ? (ORDER.some(name => cfg.platforms[name]?.enabled)
              ? "已启用：已启用的通道会随 YoAi 启动自动连接。"
              : "已开启：在下面启用并配置任一平台后才会开始连接。")
            : "已关闭：所有通道停止收发与推送，配置保留。"}</small>
        </div>
        <Switch checked={cfg.enabled} disabled={!!busy} label="启用消息通道" onChange={toggleGlobal} />
      </div>

      <div className="channel-notify">
        <span>桌面任务推送</span>
        {(["done", "failed", "approval"] as const).map(kind => (
          <label key={kind}>
            <input type="checkbox" checked={!!cfg.notify[kind]} disabled={!!busy}
                   onChange={() => toggleNotify(kind)} />
            {NOTIFY_LABELS[kind]}
          </label>
        ))}
        <small>桌面会话里的任务完成 / 失败 / 需要审批时，推送到下面已启用的群机器人和 Telegram 通知聊天。</small>
      </div>

      <div className="route-picker" role="group" aria-label="选择消息平台">
        {ORDER.map(name=>{
          const platform=cfg.platforms[name];
          const status=st?.platforms[name];
          const state=!cfg.enabled?"总开关关闭":!platform?.enabled?"未启用":!platform.configured?"待配置":!status?"读取中":status.ok?"可用":"未连接";
          return <button type="button" key={name} aria-pressed={selected===name} data-online={state==="可用"}
            onClick={()=>{select(name);setNotice("")}} disabled={!!busy}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d={marks[name]}/></svg>
            <b>{platform?.label??name}</b><small>{dirty.includes(name)?"未保存":state}</small>
          </button>;
        })}
      </div>
      {dirty.length>0&&<small className="channel-tip">有 {dirty.length} 个平台尚未保存，离开消息通道页会丢弃草稿。</small>}
      <div className="channel-list">
        {[selected].map(name => {
          const p = cfg.platforms[name];
          const s: ChannelPlatformStatus | undefined = st?.platforms[name];
          const d = drafts[name] ?? emptyDraft();
          const label = p?.label ?? name;
          const badge = !cfg.enabled
            ? { cls: "off", text: "已停用" }
            : !p?.enabled
              ? { cls: "off", text: "未启用" }
              : !p.configured ? { cls:"warn", text:"待配置" }
              : !s ? { cls:"off", text:"读取中" }
              : s.ok
                ? { cls: "ok", text: `${s.running?"运行中":"可用"}${s.username ? ` · @${s.username}` : s.detail ? ` · ${s.detail}` : ""}` }
                : { cls: "warn", text: s?.error ? `未连接：${s.error}` : "未连接" };
          const working = !!busy;
          return (
            <section key={name} className="channel-card" data-platform={name}>
              <div className="channel-card-head">
                <div className="channel-card-title">
                  <b>{label}</b>
                  <span className={`channel-badge ${badge.cls}`}>{badge.text}</span>
                  {p?.interactive && <span className="channel-tag">双向对话</span>}
                  {!p?.interactive && <span className="channel-tag">仅推送</span>}
                </div>
                <Switch checked={d.enabled} disabled={working} label={`启用 ${label}`}
                        onChange={next => patchDraft(name, "enabled", next)} />
              </div>
              <p className="channel-hint">{HINTS[name]}</p>

              <fieldset disabled={working} className="route-fields">
              {name === "telegram" ? (
                <div className="channel-fields">
                  <label>
                    <span>Bot Token</span>
                    <input className="channel-input" type="password" autoComplete="off" spellCheck={false}
                           value={d.bot_token} placeholder={p?.bot_token_set ? "已保存（留空保持不变）" : "123456:ABC...（@BotFather）"}
                           onChange={e => patchDraft(name, "bot_token", e.target.value)} />
                  </label>
                  <label>
                    <span>白名单用户 ID</span>
                    <input className="channel-input" value={d.allowed_users} spellCheck={false}
                           placeholder="例如 123456789, 987654321（逗号分隔）"
                           onChange={e => patchDraft(name, "allowed_users", e.target.value)} />
                  </label>
                  <label>
                    <span>通知聊天 ID（可选）</span>
                    <input className="channel-input" value={d.notify_chat_id} spellCheck={false}
                           placeholder="桌面任务推送发到这个聊天；留空不推 Telegram"
                           onChange={e => patchDraft(name, "notify_chat_id", e.target.value)} />
                  </label>
                  <label>
                    <span>长任务完成推送阈值（秒，0 表示全部推送）</span>
                    <input className="channel-input" type="number" min={0} max={3600}
                           value={d.min_done_seconds}
                           onChange={e => patchDraft(name, "min_done_seconds", e.target.value)} />
                  </label>
                  <p className="channel-tip">先给机器人发一句话，未授权时它会回复你的用户 ID，把它填进白名单；保存后即可对话。桌面任务只有运行超过上述秒数才推送「完成」，失败和审批不受限制。</p>
                </div>
              ) : (
                <div className="channel-fields">
                  <label>
                    <span>Webhook 地址</span>
                    <input className="channel-input" type="password" autoComplete="off" spellCheck={false}
                           value={d.webhook_url}
                           placeholder={p?.webhook_url_set ? "已保存（留空保持不变）" : "https://..."}
                           onChange={e => patchDraft(name, "webhook_url", e.target.value)} />
                  </label>
                  {(name === "feishu" || name === "dingtalk") && (
                    <label>
                      <span>加签密钥（可选）</span>
                      <input className="channel-input" type="password" autoComplete="off" spellCheck={false}
                             value={d.secret} placeholder={p?.secret_set ? "已保存（留空保持不变）" : "未开启加签可留空"}
                             onChange={e => patchDraft(name, "secret", e.target.value)} />
                    </label>
                  )}
                </div>
              )}

              </fieldset>
              <div className="channel-actions">
                <button type="button" className="channel-primary" disabled={working}
                        onClick={() => savePlatform(name)}>
                  {busy === `${name}:save` ? "保存中…" : "保存"}
                </button>
                <button type="button" className="channel-ghost" disabled={working||dirty.includes(name)||!p?.configured}
                        onClick={() => testPlatform(name)}>
                  {busy === `${name}:test` ? "测试中…" : "测试已保存配置"}
                </button>
                {dirty.includes(name)&&<button className="channel-ghost" disabled={working} onClick={()=>{
                  unsaved.current.delete(name);setDirty(Array.from(unsaved.current));
                  setDrafts(prev=>({...prev,[name]:draftFromConfig(cfg)[name]??emptyDraft()}));
                }}>放弃修改</button>}
                {(s?.bound_chats ?? 0) > 0 && (
                  <span className="channel-meta">已绑定 {s?.bound_chats} 个聊天</span>
                )}
                {!p?.configured && p?.enabled && (
                  <span className="channel-meta warn">已启用但还没填凭证</span>
                )}
              </div>
              <p className="channel-tip">{dirty.includes(name)?"修改尚未保存。":""}{name==="telegram"&&!p?.notify_chat_id?"测试将连接 Telegram 校验机器人凭证。":"测试会向已配置的聊天发送一条真实消息。"}</p>
            </section>
          );
        })}
      </div>
    </div>
  );
}