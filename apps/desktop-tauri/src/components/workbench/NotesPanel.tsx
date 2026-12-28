import { useCallback, useEffect, useMemo, useState } from "react";
import "./workbench.css";
import { fmtStamp, useNotice, useWorkbenchSync, wbRequest } from "./client";
import { setNotesEnabled } from "../../lib/notesExtension";
import { ipc } from "../../lib/ipc";

interface NoteMsg { id: string; text: string; sender: string; time: number; status: string }
interface SubNote { id: string; post_id: string; anchor?: string; text: string; kind: string; author: string; created_at: number; resolved: boolean }
interface WnPost {
  id: string; title?: string; talker_name?: string; category?: string; label?: string; icon?: string;
  status?: string; dismissed?: boolean; expired?: boolean; needs_action?: boolean; left_hours?: number | null;
  deadline?: number | null; deadline_is_action?: boolean; action_hint?: string;
  issues?: string[]; links?: unknown[]; member_ids?: string[];
  note_count?: number; messages?: NoteMsg[]; summary?: string;
}
interface BoardData {
  enabled?: boolean; posts?: WnPost[]; notes?: SubNote[];
  stats?: { total?: number; notices?: number; todo?: number; done?: number; dismissed?: number; incomplete?: number; expired?: number; by_category?: Record<string, number> };
}

type StatusFilter = "todo" | "pending" | "done" | "dismissed" | "all";

export function NotesPanel() {
  const [board, setBoard] = useState<BoardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [confirmSync, setConfirmSync] = useState(false);
  const [err, setErr] = useState("");
  const [notice, showNotice] = useNotice();
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("todo");
  const [cat, setCat] = useState("");
  const [query, setQuery] = useState("");
  const [openId, setOpenId] = useState("");
  const [noteDrafts, setNoteDrafts] = useState<Record<string, string>>({});
  const [noteKinds, setNoteKinds] = useState<Record<string, string>>({});
  const [confirmNoteDel, setConfirmNoteDel] = useState("");

  const load = useCallback(async (force = false) => {
    try {
      const b = await wbRequest<BoardData>("notes.board", { force });
      setBoard(b);
      setErr("");
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      if (msg.includes("未开启")) setBoard({ enabled: false, posts: [], notes: [], stats: {} });
      else setErr(msg);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(false); }, [load]);
  useWorkbenchSync("notes", () => { void load(false); });

  const posts = board?.posts || [];
  const subNotes = board?.notes || [];
  const stats = board?.stats || {};
  const cats = useMemo(() => Object.entries(stats.by_category || {}).sort((a, b) => b[1] - a[1]), [stats.by_category]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return posts.filter((p) => {
      const st = p.dismissed ? "dismissed" : (p.status || "pending");
      if (statusFilter === "todo" && !(p.needs_action && st === "pending" && !p.expired)) return false;
      if (statusFilter === "pending" && !(st === "pending")) return false;
      if (statusFilter === "done" && st !== "done") return false;
      if (statusFilter === "dismissed" && st !== "dismissed") return false;
      if (cat && (p.label || p.category || "其他") !== cat) return false;
      if (q) {
        const hay = `${p.title || ""} ${p.summary || ""} ${p.talker_name || ""} ${(p.messages || []).map((m) => m.text).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [posts, statusFilter, cat, query]);

  async function runAction(action: string, args: Record<string, unknown>, busyLabel = "处理中…") {
    setBusy(busyLabel); setErr("");
    try {
      const r = await wbRequest<{ board?: BoardData; result?: unknown }>("notes.action", { action, args });
      if (r?.board) setBoard({ ...r.board, enabled: true });
      else await load(true);
      return true;
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
      return false;
    } finally {
      setBusy("");
      setConfirmSync(false);
    }
  }

  async function changeStatus(p: WnPost, status: string) {
    await runAction("status", { id: p.id, status });
  }

  async function addSubNote(p: WnPost) {
    const text = (noteDrafts[p.id] || "").trim();
    if (!text) return;
    const ok = await runAction("note_add", { post_id: p.id, text, kind: noteKinds[p.id] || "note" });
    if (ok) {
      setNoteDrafts((prev) => ({ ...prev, [p.id]: "" }));
      setOpenId(p.id);
      showNotice("补充便签已添加");
    }
  }

  if (!loading && board && board.enabled === false) {
    return (
      <div className="wb-panel wb-notes-panel" aria-label="私人工作台 · 便利贴">
        <div className="wb-empty">
          <strong>微信便利贴未开启</strong>
          <span>开启后可在这里查看微信里收集的待办与提醒，也可在设置页随时关闭。</span>
          <button type="button" className="primary" onClick={() => {
            void setNotesEnabled(true).then(() => { setLoading(true); return load(true); }).catch((e) => showNotice(String(e)));
          }}>开启微信便利贴</button>
        </div>
      </div>
    );
  }

  return (
    <div className="wb-panel wb-notes-panel" aria-label="私人工作台 · 便利贴">
      <div className="wb-bar wb-bar-tight">
        <button type="button" className={statusFilter === "todo" ? "on" : ""} style={statusFilter === "todo" ? { background: "var(--ink)", color: "var(--bg)" } : undefined}
                onClick={() => setStatusFilter("todo")}>待办 {stats.todo ?? 0}</button>
        <button type="button" onClick={() => setStatusFilter("pending")} style={statusFilter === "pending" ? { background: "var(--ink)", color: "var(--bg)" } : undefined}>未完成 {stats.total ?? 0}</button>
        <button type="button" onClick={() => setStatusFilter("done")} style={statusFilter === "done" ? { background: "var(--ink)", color: "var(--bg)" } : undefined}>已完成 {stats.done ?? 0}</button>
        <button type="button" onClick={() => setStatusFilter("all")} style={statusFilter === "all" ? { background: "var(--ink)", color: "var(--bg)" } : undefined}>全部</button>
        <div className="wb-grow" />
        <button type="button" disabled={!!busy} onClick={() => void runAction("sync", { refresh_db: false, full: false }, "正在同步扫描…")}>
          {busy === "正在同步扫描…" ? "同步中…" : "同步扫描"}
        </button>
        <button type="button" className={confirmSync ? "danger" : "ghost"} disabled={!!busy}
                title="从微信本地库重新解密并采集（耗时较长）"
                onClick={() => {
                  if (!confirmSync) { setConfirmSync(true); return; }
                  void runAction("sync", { refresh_db: true, full: false }, "正在解密同步微信库…");
                }}>
          {busy === "正在解密同步微信库…" ? "解密同步中…" : confirmSync ? "确认解密同步？" : "解密同步"}
        </button>
      </div>
      <div className="wb-bar wb-bar-tight">
        <input className="wb-grow" type="search" placeholder="搜索便利贴内容或来源" aria-label="搜索便利贴"
               value={query} onChange={(e) => setQuery(e.target.value)} />
        <button type="button" className="ghost" disabled={!!busy} onClick={() => void load(true)}>刷新</button>
        <button type="button" className="ghost" onClick={() => setStatusFilter("dismissed")} style={statusFilter === "dismissed" ? { color: "var(--accent)" } : undefined}>已忽略</button>
      </div>
      {!!cats.length && (
        <div className="wb-chips">
          <button type="button" className={!cat ? "on" : ""} onClick={() => setCat("")}>全部分类</button>
          {cats.map(([k, n]) => (
            <button key={k} type="button" className={cat === k ? "on" : ""} onClick={() => setCat(cat === k ? "" : k)}>{k} {n}</button>
          ))}
        </div>
      )}
      {notice && <div className="wb-notice" role="status">{notice}</div>}
      {err && <div className="wb-err" role="alert">{err}<div style={{ marginTop: 4 }}><button type="button" onClick={() => void load(true)}>重试</button></div></div>}

      <div className="wb-scroll">
        {loading && <div className="wb-empty">正在读取便利贴…</div>}
        {!loading && !err && !filtered.length && (
          <div className="wb-empty">
            <strong>{statusFilter === "todo" ? "太棒了，当前没有紧急待办" : "没有匹配的便利贴"}</strong>
            <span>可切换到「全部」或「已忽略」查看历史，也可以点右上角「同步扫描」采集新消息。</span>
          </div>
        )}
        {!loading && filtered.map((p) => {
          const st = p.dismissed ? "dismissed" : (p.status || "pending");
          const isOpen = openId === p.id;
          const myNotes = subNotes.filter((n) => n.post_id === p.id || (n.anchor && Array.isArray(p.member_ids) && p.member_ids.includes(n.anchor)));
          return (
            <div className="wb-card" key={p.id} style={p.dismissed ? { opacity: 0.72 } : undefined}>
              <div className="wb-card-top">
                <div style={{ display: "flex", alignItems: "center", gap: 5, minWidth: 0, flexWrap: "wrap" }}>
                  <span className="wb-badge">{p.label || p.category || "消息"}</span>
                  {st === "done" && <span className="wb-badge ok">已完成</span>}
                  {st === "dismissed" && <span className="wb-badge">已忽略</span>}
                  {st === "pending" && p.expired && <span className="wb-badge warn">已过期</span>}
                  {st === "pending" && !p.expired && p.needs_action ? <span className="wb-badge accent">待办</span> : null}
                  {!!p.note_count && <span className="wb-badge">{p.note_count} 条补充</span>}
                </div>
                {!!p.deadline && (
                  <span className={p.expired && st === "pending" ? "wb-bad" : "wb-weak"} style={{ flex: "none", fontSize: 11 }}>
                    {p.deadline_is_action === false ? "时间 " : "截止 "}{fmtStamp(p.deadline)}
                  </span>
                )}
              </div>
              <div className="wb-note-title">{p.title || (p.messages?.[0]?.text || "").slice(0, 60) || "（无标题）"}</div>
              {p.action_hint && <div className="wb-muted">建议：{p.action_hint}</div>}
              {!!p.issues?.length && (
                <ul className="wb-note-issues">
                  {p.issues.slice(0, 3).map((iss, idx) => <li key={idx}>{iss}</li>)}
                </ul>
              )}
              <div className="wb-card-top">
                <span className="wb-weak">{p.talker_name || "微信消息"}</span>
                <div className="wb-actions">
                  <button type="button" className="ghost" onClick={() => setOpenId(isOpen ? "" : p.id)}>{isOpen ? "收起" : "详情"}</button>
                  {st === "pending" && (
                    <>
                      <button type="button" onClick={() => void changeStatus(p, "done")}>完成</button>
                      <button type="button" className="ghost" onClick={() => void changeStatus(p, "dismissed")}>忽略</button>
                    </>
                  )}
                  {st !== "pending" && (
                    <button type="button" onClick={() => void changeStatus(p, "pending")}>恢复</button>
                  )}
                </div>
              </div>

              {isOpen && (
                <div style={{ display: "flex", flexDirection: "column", gap: 7 }}>
                  {!!p.messages?.length && (
                    <div className="wb-msg-list">
                      {p.messages.map((m) => (
                        <div className="wb-msg-item" key={m.id}>
                          <div className="wb-msg-meta">{m.sender} · {fmtStamp(m.time)}{m.status === "done" ? " · 已处理" : ""}</div>
                          <div style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{m.text}</div>
                        </div>
                      ))}
                    </div>
                  )}
                  {!!p.links?.length && (
                    <div className="wb-actions">
                      {p.links.map((l, idx) => {
                        const url = typeof l === "string" ? l : String((l as { url?: string })?.url || "");
                        return url ? (
                          <button key={idx} type="button" className="ghost wb-link" onClick={() => void ipc.openExternal(url)}>打开链接 {idx + 1} ↗</button>
                        ) : null;
                      })}
                    </div>
                  )}
                  <div style={{ borderTop: "1px solid var(--rule)", paddingTop: 6, display: "flex", flexDirection: "column", gap: 5 }}>
                    <div className="wb-muted" style={{ fontWeight: 600 }}>补充便签与提问（{myNotes.length}）</div>
                    {myNotes.map((n) => (
                      <div key={n.id} className={`wb-subnote${n.resolved ? " resolved" : ""}`}>
                        <div style={{ display: "flex", justifyContent: "space-between", gap: 6 }}>
                          <span className="wb-weak">{n.kind === "ask" ? "提问" : "补充"} · {n.author || "我"}</span>
                          <span className="wb-actions">
                            <button type="button" className="ghost" onClick={() => void runAction("note_resolve", { id: n.id, resolved: !n.resolved })}>
                              {n.resolved ? "重开" : "解决"}
                            </button>
                            <button type="button" className={confirmNoteDel === n.id ? "danger" : "ghost"}
                                    onClick={() => {
                                      if (confirmNoteDel !== n.id) { setConfirmNoteDel(n.id); return; }
                                      setConfirmNoteDel("");
                                      void runAction("note_delete", { id: n.id });
                                    }}>
                              {confirmNoteDel === n.id ? "确认删？" : "删除"}
                            </button>
                          </span>
                        </div>
                        <div style={{ textDecoration: n.resolved ? "line-through" : "none", whiteSpace: "pre-wrap" }}>{n.text}</div>
                      </div>
                    ))}
                    <div className="wb-form-row">
                      <select aria-label={`补充类型 ${p.id}`} value={noteKinds[p.id] || "note"}
                              onChange={(e) => setNoteKinds({ ...noteKinds, [p.id]: e.target.value })}>
                        <option value="note">补充</option>
                        <option value="ask">提问</option>
                      </select>
                      <input className="wb-grow" placeholder="添加一条补充说明…" aria-label={`添加补充便签 ${p.id}`}
                             value={noteDrafts[p.id] || ""}
                             onChange={(e) => setNoteDrafts({ ...noteDrafts, [p.id]: e.target.value })}
                             onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) void addSubNote(p); }} />
                      <button type="button" className="primary" disabled={!!busy || !(noteDrafts[p.id] || "").trim()}
                              onClick={() => void addSubNote(p)}>添加</button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
