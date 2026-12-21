import { useEffect, useRef, useState } from "react";
import { ipc } from "../lib/ipc";

export function useConfigDraft(kind: "skill" | "mcp", initial: string) {
  const [saved, setSaved] = useState(initial);
  const [draft, setDraft] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState("");
  const pending = useRef<string>();
  const timer = useRef<number>();
  const text = draft ?? saved;

  function finish(error = "") {
    window.clearTimeout(timer.current);
    pending.current = undefined;
    setSaving(false);
    setFailure(error);
  }

  useEffect(() => {
    const off = ipc.onMessage(m => {
      if ((kind === "skill" && m.type === "skill.config") ||
          (kind === "mcp" && m.type === "mcp.config")) {
        setSaved(m.text);
        setDraft(current => current === m.text ? undefined : current);
      }
      const sent = pending.current;
      if (sent === undefined) return;
      if (m.type === "error" && m.stage === kind) finish("保存未确认");
      if ((kind === "skill" && m.type === "skill.ack" && m.message === "技能配置已保存并重载") ||
          (kind === "mcp" && m.type === "mcp.ack" && m.message === "MCP 配置已保存并重载")) {
        setSaved(sent);
        setDraft(current => current === sent ? undefined : current);
        finish();
      }
    });
    return () => { off(); window.clearTimeout(timer.current); pending.current = undefined; };
  }, [kind]);

  function save() {
    if (pending.current !== undefined) return;
    pending.current = text;
    setSaving(true);
    setFailure("");
    timer.current = window.setTimeout(() => finish("未收到回执，请刷新核对"), 10000);
    const request = kind === "skill" ? ipc.setSkillConfig(text) : ipc.setMcpConfig(text);
    void request.catch(() => { if (pending.current === text) finish("保存失败，请重试"); });
  }
  return { text, saving, save, status: failure || (text !== saved ? "未保存" : ""),
    edit(value: string) {
      setFailure("");
      setDraft(value === saved && !saving ? undefined : value);
    } };
}
