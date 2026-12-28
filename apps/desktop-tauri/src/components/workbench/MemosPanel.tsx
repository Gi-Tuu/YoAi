import { useCallback, useEffect, useMemo, useState } from "react";
import "./workbench.css";
import { fmtStamp, useNotice, useWorkbenchSync, wbRequest } from "./client";

interface MemoItem {
  id: string;
  title: string;
  tags: string;
  pinned: boolean;
  created: number;
  updated: number;
  chars: number;
  body: string;
  excerpt: string;
}

function tagList(tags: string): string[] {
  return String(tags || "").split(/[\s,，、]+/).map((s) => s.trim()).filter(Boolean);
}

export function MemosPanel() {
  const [items, setItems] = useState<MemoItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [notice, showNotice] = useNotice();
  const [query, setQuery] = useState("");
  const [tag, setTag] = useState("");
  const [edit, setEdit] = useState<{ id: string; title: string; tags: string; pinned: boolean; body: string } | null>(null);
  const [dirty, setDirty] = useState(false);
  const [confirmClose, setConfirmClose] = useState(false);
  const [confirmDel, setConfirmDel] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [dirPath, setDirPath] = useState("");
  const [scanned, setScanned] = useState<{ name: string; size: number }[] | null>(null);
  const [picked, setPicked] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const r = await wbRequest<{ items: MemoItem[] }>("memos.list");
      setItems(Array.isArray(r?.items) ? r.items : []);
      setErr("");
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);
  useWorkbenchSync("memos", () => { void load(); });

  const allTags = useMemo(() => {
    const s = new Set<string>();
    items.forEach((it) => tagList(it.tags).forEach((t) => s.add(t)));
    return Array.from(s);
  }, [items]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items.filter((it) => {
      if (tag && !tagList(it.tags).includes(tag)) return false;
      if (!q) return true;
      return `${it.title}\n${it.body}\n${it.tags}`.toLowerCase().includes(q);
    });
  }, [items, query, tag]);

  function openMemo(it: MemoItem) {
    setEdit({ id: it.id, title: it.title, tags: it.tags, pinned: it.pinned, body: it.body });
    setDirty(false); setConfirmClose(false); setConfirmDel(false); setImportOpen(false);
  }

  function newMemo() {
    setEdit({ id: "", title: "", tags: tag || "", pinned: false, body: "" });
    setDirty(true); setConfirmClose(false); setConfirmDel(false); setImportOpen(false);
  }

  async function saveMemo() {
    if (!edit) return;
    if (!edit.title.trim() && !edit.body.trim()) { showNotice("标题或正文至少写一点吧"); return; }
    setBusy(true);
    try {
      const r = await wbRequest<{ id: string; title: string }>("memos.save", {
        memo_id: edit.id, title: edit.title, body: edit.body, tags: edit.tags, pinned: edit.pinned,
      });
      await load();
      setEdit({ ...edit, id: r.id, title: r.title });
      setDirty(false); setConfirmClose(false);
      showNotice("备忘已保存");
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function removeMemo() {
    if (!edit || !edit.id) { setEdit(null); return; }
    if (!confirmDel) { setConfirmDel(true); return; }
    try {
      await wbRequest("memos.delete", { memo_id: edit.id });
      setEdit(null);
      await load();
      showNotice("备忘已删除");
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    }
  }

  async function togglePin(it: MemoItem) {
    try {
      await wbRequest("memos.save", { memo_id: it.id, pinned: !it.pinned });
      await load();
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    }
  }

  async function pickDir() {
    try {
      const r = await wbRequest<{ path: string }>("memos.pick_dir", {}, 190000);
      if (r?.path) { setDirPath(r.path); await scanDir(r.path); }
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    }
  }

  async function scanDir(path = dirPath) {
    if (!path.trim()) { showNotice("请先填写或选择文件夹路径"); return; }
    setBusy(true);
    try {
      const r = await wbRequest<{ items: { name: string; size: number }[] }>("memos.scan", { path: path.trim() });
      const list = r?.items || [];
      setScanned(list);
      setPicked(Object.fromEntries(list.map((f) => [f.name, true])));
      if (!list.length) showNotice("该文件夹下没有找到 txt / md 文件");
    } catch (e) {
      setScanned(null);
      showNotice(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function importPicked() {
    const names = (scanned || []).map((f) => f.name).filter((n) => picked[n]);
    if (!names.length) { showNotice("请先勾选要导入的文件"); return; }
    setBusy(true);
    try {
      const r = await wbRequest<{ items: unknown[] }>("memos.import", { path: dirPath.trim(), names });
      await load();
      setImportOpen(false); setScanned(null);
      showNotice(`成功导入 ${r?.items?.length ?? names.length} 篇备忘（标签：导入）`);
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  if (edit) {
    return (
      <div className="wb-panel wb-memos-panel" aria-label="私人工作台 · 备忘编辑器">
        <div className="wb-bar wb-bar-tight">
          <button type="button" className="ghost" onClick={() => {
            if (dirty && !confirmClose) { setConfirmClose(true); return; }
            setEdit(null); setDirty(false); setConfirmClose(false);
          }}>{confirmClose ? "放弃修改并返回？" : "‹ 返回列表"}</button>
          <div className="wb-grow" />
          <button type="button" className={confirmDel ? "danger" : "ghost"} onClick={() => void removeMemo()}>
            {confirmDel ? "确认删除？" : "删除"}
          </button>
          <button type="button" className="primary" disabled={busy} onClick={() => void saveMemo()}>保存</button>
        </div>
        {notice && <div className="wb-notice" role="status">{notice}</div>}
        <div className="wb-memo-editor-wrap">
          <input aria-label="备忘标题" placeholder="备忘标题" value={edit.title}
                 onChange={(e) => { setEdit({ ...edit, title: e.target.value }); setDirty(true); }} />
          <div className="wb-form-row">
            <input className="wb-grow" aria-label="备忘标签" placeholder="标签（空格分隔，如：工作 灵感）" value={edit.tags}
                   onChange={(e) => { setEdit({ ...edit, tags: e.target.value }); setDirty(true); }} />
            <label style={{ display: "flex", alignItems: "center", gap: 4, fontSize: 12, color: "var(--dim)", whiteSpace: "nowrap" }}>
              <input type="checkbox" checked={edit.pinned}
                     onChange={(e) => { setEdit({ ...edit, pinned: e.target.checked }); setDirty(true); }} />置顶
            </label>
          </div>
          <textarea className="wb-memo-editor" aria-label="备忘正文" placeholder="随手记点什么…"
                    value={edit.body} onChange={(e) => { setEdit({ ...edit, body: e.target.value }); setDirty(true); }} />
          <div className="wb-card-top">
            <span className="wb-weak">{edit.body.length} 字{dirty ? " · 未保存" : ""}</span>
            {dirty && <button type="button" className="primary" disabled={busy} onClick={() => void saveMemo()}>保存更改</button>}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="wb-panel wb-memos-panel" aria-label="私人工作台 · 备忘">
      <div className="wb-bar">
        <input className="wb-grow" type="search" placeholder="搜索标题、正文或标签" aria-label="搜索备忘"
               value={query} onChange={(e) => setQuery(e.target.value)} />
        <button type="button" onClick={() => { setImportOpen(!importOpen); setScanned(null); }}>导入</button>
        <button type="button" className="primary" onClick={newMemo}>+ 新建</button>
      </div>
      {!!allTags.length && (
        <div className="wb-chips">
          <button type="button" className={!tag ? "on" : ""} aria-pressed={!tag} onClick={() => setTag("")}>全部标签</button>
          {allTags.map((t) => (
            <button key={t} type="button" className={tag === t ? "on" : ""} aria-pressed={tag === t}
                    onClick={() => setTag(tag === t ? "" : t)}>#{t}</button>
          ))}
        </div>
      )}
      {notice && <div className="wb-notice" role="status">{notice}</div>}
      {err && <div className="wb-err" role="alert">{err}</div>}

      {importOpen && (
        <div className="wb-form" aria-label="从文件夹导入备忘">
          <div className="wb-card-top">
            <strong>从本地文件夹导入 txt / md</strong>
            <button type="button" className="ghost" onClick={() => setImportOpen(false)}>收起</button>
          </div>
          <div className="wb-form-row">
            <input className="wb-grow" aria-label="导入文件夹路径" placeholder="文件夹路径，如 D:\notes"
                   value={dirPath} onChange={(e) => setDirPath(e.target.value)}
                   onKeyDown={(e) => { if (e.key === "Enter") void scanDir(); }} />
            <button type="button" onClick={() => void pickDir()}>浏览…</button>
            <button type="button" disabled={busy} onClick={() => void scanDir()}>扫描</button>
          </div>
          {scanned && (
            <>
              <div className="wb-file-pick">
                {scanned.map((f) => (
                  <label key={f.name}>
                    <input type="checkbox" checked={!!picked[f.name]}
                           onChange={(e) => setPicked({ ...picked, [f.name]: e.target.checked })} />
                    <span className="wb-grow">{f.name}</span>
                    <span className="wb-weak">{(f.size / 1024).toFixed(1)} KB</span>
                  </label>
                ))}
              </div>
              <button type="button" className="primary" disabled={busy} onClick={() => void importPicked()}>
                导入选中（{Object.values(picked).filter(Boolean).length}）
              </button>
            </>
          )}
        </div>
      )}

      <div className="wb-scroll">
        {loading && <div className="wb-empty">正在读取备忘…</div>}
        {!loading && !items.length && (
          <div className="wb-empty">
            <strong>还没有备忘</strong>
            <span>随手记灵感，也可以点上方「导入」批量搬入本地 txt / md 笔记。</span>
            <button type="button" className="primary" onClick={newMemo}>写第一篇备忘</button>
          </div>
        )}
        {!loading && !!items.length && !filtered.length && <div className="wb-empty">没有匹配的备忘</div>}
        {filtered.map((it) => (
          <div className="wb-card" key={it.id}>
            <div className="wb-card-top">
              <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                {it.pinned && <span className="wb-badge accent">置顶</span>}
                <button type="button" className="wb-link wb-grow" style={{ fontWeight: 600, color: "var(--ink)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                        onClick={() => openMemo(it)}>{it.title}</button>
              </div>
              <div className="wb-actions" style={{ flex: "none" }}>
                <button type="button" className="ghost" onClick={() => void togglePin(it)}>
                  {it.pinned ? "取消置顶" : "置顶"}
                </button>
              </div>
            </div>
            {it.excerpt && <div className="wb-memo-excerpt" onClick={() => openMemo(it)} style={{ cursor: "pointer" }}>{it.excerpt}</div>}
            <div className="wb-card-top">
              <span className="wb-weak">{it.tags ? it.tags + " · " : ""}{it.updated ? fmtStamp(it.updated) : ""}</span>
              <span className="wb-weak">{it.chars} 字</span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
