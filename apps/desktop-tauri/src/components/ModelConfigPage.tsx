/** 模型网关配置页：用户自己填写 URL / API Key / 模型名并测试连接。
 *  2026-12-09：解决"别人安装后静默降级离线 Demo"的问题。
 *  key 只显示脱敏视图（后 4 位），不回传完整 key。 */

import { useCallback, useEffect, useState } from "react";
import { ipc } from "../lib/ipc";
import { Notice } from "./Notice";
import type { ModelConfigInfo, ModelConfigAckMsg, ModelConfigMsg } from "../types/ipc";

const EMPTY: ModelConfigInfo = {
  backend: "openai", base_url: "", api_key: "", model: "", context_window: "", headers: {}, configured: false,
};

export function ModelConfigPage() {
  const [cfg, setCfg] = useState<ModelConfigInfo>(EMPTY);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(() => {
    void ipc.getModelConfig();
  }, []);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "model.config") setCfg({ ...EMPTY, ...(m as ModelConfigMsg).config });
      if (m.type === "model.config_ack") {
        const ack = m as ModelConfigAckMsg;
        setNotice(ack.message);
        if (ack.config) setCfg({ ...EMPTY, ...ack.config });
        setBusy(false);
      }
      if (m.type === "error" && m.stage === "model") {
        setNotice(m.message);
        setBusy(false);
      }
    });
    refresh();
    return off;
  }, [refresh]);

  const draft = () => ({
    backend: cfg.backend,
    base_url: cfg.base_url.trim(),
    api_key: cfg.api_key.trim(),   // 未改时是脱敏串，runtime 会保留旧值
    model: cfg.model.trim(),
    context_window: String(cfg.context_window ?? "").trim(),
    headers: cfg.headers ?? {},
  });

  const test = () => {
    setNotice("正在测试连接…");
    setBusy(true);
    void ipc.testModelConfig(draft()).catch((e) => { setNotice(String(e)); setBusy(false); });
  };
  const save = () => {
    setNotice("正在保存并生效…");
    setBusy(true);
    void ipc.setModelConfig(draft()).catch((e) => { setNotice(String(e)); setBusy(false); });
  };

  return (
    <div className="model-config-page">
      <header className="boundary-head">
        <div>
          <h2>模型配置</h2>
          <p>填写你自己的网关信息 · 配置仅保存在本机 · API Key 不会回显或上传</p>
        </div>
        <button type="button" onClick={refresh}>↻ 刷新</button>
      </header>
      {notice && (
        <Notice role="status" label="配置提示" onClose={() => setNotice("")}>{notice}</Notice>
      )}

      {cfg.configured && (
        <div className="model-config-state" role="status">
          当前已配置：{cfg.backend === "responses" ? "Responses API" : "OpenAI 兼容网关"} · {cfg.model}
        </div>
      )}

      <div className="model-config-grid">
        <label className="model-config-field">
          <span>后端协议</span>
          <select value={cfg.backend}
                  onChange={(e) => setCfg({ ...cfg, backend: e.target.value })}>
            <option value="openai">OpenAI 兼容（chat/completions）</option>
            <option value="responses">OpenAI Responses API</option>
          </select>
        </label>
        <label className="model-config-field">
          <span>Base URL</span>
          <input value={cfg.base_url} placeholder="https://your-provider.example.com/v1"
                 onChange={(e) => setCfg({ ...cfg, base_url: e.target.value })} />
        </label>
        <label className="model-config-field">
          <span>API Key {cfg.configured && "（已配置，留空则保持不变）"}</span>
          <input type="password" value={cfg.api_key} placeholder="sk-..."
                 autoComplete="off"
                 onChange={(e) => setCfg({ ...cfg, api_key: e.target.value })} />
        </label>
        <label className="model-config-field">
          <span>模型名</span>
          <input value={cfg.model} placeholder="your-model-name"
                 onChange={(e) => setCfg({ ...cfg, model: e.target.value })} />
        </label>
        <label className="model-config-field">
          <span>上下文窗口 tokens（可选，留空自动识别）</span>
          <input type="number" min={4000} step={1000}
                 value={cfg.context_window ?? ""}
                 placeholder="如 200000；留空按模型名推断（默认 128000）"
                 onChange={(e) => setCfg({ ...cfg, context_window: e.target.value })} />
        </label>
        {cfg.backend === "responses" && (
          <label className="model-config-field">
            <span>额外请求头（逗号分隔 k=v，可选）</span>
            <input value={Object.entries(cfg.headers ?? {}).map(([k, v]) => `${k}=${v}`).join(",")}
                   placeholder="x-actor=local-image-extension"
                   onChange={(e) => {
                     const headers: Record<string, string> = {};
                     e.target.value.split(",").forEach((pair) => {
                       const i = pair.indexOf("=");
                       if (i > 0) headers[pair.slice(0, i).trim()] = pair.slice(i + 1).trim();
                     });
                     setCfg({ ...cfg, headers });
                   }} />
          </label>
        )}
      </div>

      <div className="model-config-actions">
        <button type="button" onClick={test} disabled={busy || !cfg.base_url.trim() || !cfg.model.trim()}>
          测试连接
        </button>
        <button type="button" className="primary" onClick={save}
                disabled={busy || !cfg.base_url.trim() || !cfg.model.trim()}>
          保存并生效
        </button>
      </div>
      <p className="model-config-hint">
        留空 API Key 表示保持已保存的 key 不变。测试连接不会修改当前生效配置；保存后立即生效，无需重启。
        上下文窗口用于按模型对齐自动压缩预算（预算≈窗口的 80%，达到 85% 触发压缩）；留空时按模型名自动推断。
      </p>
    </div>
  );
}
