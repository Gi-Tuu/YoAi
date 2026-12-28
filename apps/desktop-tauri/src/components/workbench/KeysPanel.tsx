import { useCallback, useEffect, useMemo, useState } from "react";
import "./workbench.css";
import { fmtStamp, useNotice, useWorkbenchSync, wbRequest } from "./client";

interface KeyItem {
  id: string;
  name: string;
  service: string;
  note: string;
  at: number;
  key: string;
  masked_key: string;
}

interface ProviderItem { id: string; name: string; base_url: string; model: string }

interface EditDraft { id: string; name: string; key: string; service: string; note: string }

export function KeysPanel() {
  const [items, setItems] = useState<KeyItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [notice, showNotice] = useNotice();
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState("");
  const [revealed, setRevealed] = useState<Record<string, boolean>>({});
  const [confirmDel, setConfirmDel] = useState("");
  const [draft, setDraft] = useState<EditDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [applyFor, setApplyFor] = useState<KeyItem | null>(null);
  const [providers, setProviders] = useState<ProviderItem[]>([]);
  const [provId, setProvId] = useState("");
  const [applyUrl, setApplyUrl] = useState("");
  const [applyModel, setApplyModel] = useState("");
  const [applyName, setApplyName] = useState("");

  const load = useCallback(async () => {
    try {
      const r = await wbRequest<{ items: KeyItem[] }>("keys.list");
      setItems(Array.isArray(r?.items) ? r.items : []);
      setErr("");
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);
  useWorkbenchSync("keys", () => { void load(); });

  const groups = useMemo(() => {
    const s = new Set<string>();
    for (const it of items) s.add(it.service || "未分组");
    return Array.from(s);
  }, [items]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items.filter((it) => {
      if (group && (it.service || "未分组") !== group) return false;
      if (!q) return true;
      return [it.name, it.service, it.note].some((v) => String(v || "").toLowerCase().includes(q));
    });
  }, [items, query, group]);

  function startNew() {
    setApplyFor(null);
    setDraft({ id: "", name: "", key: "", service: group || "未分组", note: "" });
  }

  function startEdit(it: KeyItem) {
    setApplyFor(null);
    setDraft({ id: it.id, name: it.name, key: "", service: it.service || "未分组", note: it.note || "" });
  }

  async function saveDraft() {
    if (!draft) return;
    if (!draft.name.trim()) { showNotice("请填写钥匙名称"); return; }
    if (!draft.id && !draft.key.trim()) { showNotice("请填写钥匙密钥"); return; }
    setBusy(true);
    try {
      await wbRequest("keys.save", {
        name: draft.name.trim(),
        key: draft.key.trim() ? draft.key.trim() : null,
        service: draft.service.trim() || "未分组",
        note: draft.note,
        key_id: draft.id,
      });
      setDraft(null);
      await load();
      showNotice("钥匙已保存（DPAPI 加密存储）");
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function copyKey(it: KeyItem) {
    try {
      await navigator.clipboard.writeText(it.key);
      showNotice(`已复制「${it.name}」的密钥`);
    } catch {
      showNotice("复制失败，请点击显示后手动复制");
    }
  }

  async function move(it: KeyItem, dir: -1 | 1) {
    const idx = items.findIndex((x) => x.id === it.id);
    if (idx < 0) return;
    const other = items[idx + dir];
    if (!other) return;
    setBusy(true);
    try {
      await wbRequest("keys.move", dir === -1 ? { key_id: it.id, before: other.id } : { key_id: it.id, after: other.id });
      await load();
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function removeKey(it: KeyItem) {
    if (confirmDel !== it.id) { setConfirmDel(it.id); return; }
    setConfirmDel("");
    try {
      await wbRequest("keys.delete", { key_id: it.id });
      await load();
      showNotice(`已删除钥匙「${it.name}」`);
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    }
  }

  async function openApply(it: KeyItem) {
    setDraft(null);
    setApplyFor(it);
    setApplyUrl(""); setApplyModel(""); setApplyName(""); setProvId("");
    try {
      const r = await wbRequest<{ items: ProviderItem[]; active_id: string }>("models.providers");
      const list = r?.items || [];
      setProviders(list);
      const cur = list.find((p) => p.id === r?.active_id) || list[0];
      if (cur) {
        setProvId(cur.id);
        setApplyUrl(cur.base_url);
        setApplyModel(cur.model);
        setApplyName(cur.name);
      }
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    }
  }

  function onPickProvider(id: string) {
    setProvId(id);
    const p = providers.find((x) => x.id === id);
    if (p) { setApplyUrl(p.base_url); setApplyModel(p.model); setApplyName(p.name); }
  }

  async function doApply() {
    if (!applyFor) return;
    setBusy(true);
    try {
      const r = await wbRequest<{ provider_name?: string; model?: string }>("keys.apply_model", {
        key_id: applyFor.id, provider_id: provId, base_url: applyUrl, model: applyModel, name: applyName, activate: true,
      });
      setApplyFor(null);
      showNotice(`已把「${applyFor.name}」填入模型配置（${r?.provider_name || r?.model || "当前模型"}）并立即生效`);
    } catch (e) {
      showNotice(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="wb-panel wb-keys-panel" aria-label="私人工作台 · 钥匙" style={{ position: "relative" }}>
      <div className="wb-bar">
        <input className="wb-grow" type="search" placeholder="搜索名称、分组、备注" aria-label="搜索钥匙"
               value={query} onChange={(e) => setQuery(e.target.value)} />
        <button type="button" className="primary" onClick={startNew}>+ 新增钥匙</button>
      </div>
      {groups.length > 1 && (
        <div className="wb-chips">
          <button type="button" className={!group ? "on" : ""} aria-pressed={!group} onClick={() => setGroup("")}>全部</button>
          {groups.map((g) => (
            <button key={g} type="button" className={group === g ? "on" : ""} aria-pressed={group === g}
                    onClick={() => setGroup(group === g ? "" : g)}>{g}</button>
          ))}
        </div>
      )}
      {notice && <div className="wb-notice" role="status">{notice}</div>}
      {err && <div className="wb-err" role="alert">{err}</div>}

      {(draft || applyFor) && (
        <div style={{ padding: "8px 10px 0", flex: "none" }}>
          {draft && (
            <div className="wb-form" aria-label={draft.id ? "编辑钥匙" : "新增钥匙"}>
              <div className="wb-card-top">
                <strong>{draft.id ? `编辑钥匙：${draft.name}` : "新增钥匙"}</strong>
                <button type="button" className="ghost" onClick={() => setDraft(null)}>取消</button>
              </div>
              <label>名称
                <input aria-label="钥匙名称" value={draft.name} placeholder="例如：Dots 主 Key"
                       onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
              </label>
              <label>密钥 {draft.id ? "（留空则不修改原密钥）" : ""}
                <input aria-label="钥匙密钥" type="password" autoComplete="off" value={draft.key}
                       placeholder={draft.id ? "输入新密钥才会覆盖" : "粘贴 API Key / Token"}
                       onChange={(e) => setDraft({ ...draft, key: e.target.value })} />
              </label>
              <div className="wb-form-row">
                <label style={{ flex: "0 0 38%" }}>分组
                  <input aria-label="钥匙分组" list="wb-key-groups" value={draft.service}
                         onChange={(e) => setDraft({ ...draft, service: e.target.value })} />
                  <datalist id="wb-key-groups">{groups.map((g) => <option key={g} value={g} />)}</datalist>
                </label>
                <label>备注
                  <input aria-label="钥匙备注" value={draft.note} placeholder="用途、额度说明"
                         onChange={(e) => setDraft({ ...draft, note: e.target.value })} />
                </label>
              </div>
              <div className="wb-actions">
                <button type="button" className="primary" disabled={busy} onClick={() => void saveDraft()}>保存</button>
                <span className="wb-weak">使用 Windows DPAPI 本机加密保存</span>
              </div>
            </div>
          )}
          {applyFor && (
            <div className="wb-form" aria-label="填入模型配置">
              <div className="wb-card-top">
                <strong>把「{applyFor.name}」填入模型配置</strong>
                <button type="button" className="ghost" onClick={() => setApplyFor(null)}>取消</button>
              </div>
              {providers.length > 0 ? (
                <label>目标模型服务商
                  <select aria-label="目标模型服务商" value={provId} onChange={(e) => onPickProvider(e.target.value)}>
                    {providers.map((p) => <option key={p.id} value={p.id}>{p.name}（{p.model}）</option>)}
                  </select>
                </label>
              ) : <div className="wb-muted">当前还没有模型服务商配置，将新建一个并启用。</div>}
              <label>接口地址 base_url
                <input aria-label="接口地址" value={applyUrl} onChange={(e) => setApplyUrl(e.target.value)} placeholder="https://…/v1" />
              </label>
              <label>模型名称
                <input aria-label="模型名称" value={applyModel} onChange={(e) => setApplyModel(e.target.value)} placeholder="模型 ID" />
              </label>
              <div className="wb-actions">
                <button type="button" className="primary" disabled={busy} onClick={() => void doApply()}>确认填入并启用</button>
              </div>
            </div>
          )}
        </div>
      )}

      <div className="wb-scroll">
        {loading && <div className="wb-empty">正在读取钥匙库…</div>}
        {!loading && !items.length && (
          <div className="wb-empty">
            <strong>钥匙库还是空的</strong>
            <span>保存常用 API Key，随时可以一键填入模型配置。</span>
            <button type="button" className="primary" onClick={startNew}>新增第一把钥匙</button>
          </div>
        )}
        {!loading && !!items.length && !filtered.length && <div className="wb-empty">没有匹配的钥匙</div>}
        {filtered.map((it) => {
          const show = !!revealed[it.id];
          return (
            <div className="wb-card" key={it.id}>
              <div className="wb-card-top">
                <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                  <span className="wb-badge">{it.service || "未分组"}</span>
                  <span className="wb-card-title" title={it.name}>{it.name}</span>
                </div>
                <div className="wb-actions" style={{ flex: "none", flexWrap: "nowrap" }}>
                  <button type="button" className="ghost" disabled={busy} title="上移"
                          onClick={() => void move(it, -1)} aria-label={`上移 ${it.name}`}>↑</button>
                  <button type="button" className="ghost" disabled={busy} title="下移"
                          onClick={() => void move(it, 1)} aria-label={`下移 ${it.name}`}>↓</button>
                </div>
              </div>
              <div className="wb-key-value">
                <code aria-label={`密钥 ${it.name}`}>{show ? (it.key || "(空)") : it.masked_key}</code>
                <button type="button" className="ghost" aria-label={show ? `隐藏 ${it.name}` : `显示 ${it.name}`}
                        onClick={() => setRevealed((prev) => ({ ...prev, [it.id]: !prev[it.id] }))}>
                  {show ? "隐藏" : "显示"}
                </button>
                <button type="button" className="ghost" aria-label={`复制 ${it.name}`} onClick={() => void copyKey(it)}>复制</button>
              </div>
              {it.note && <div className="wb-muted">{it.note}</div>}
              <div className="wb-card-top">
                <span className="wb-weak">{it.at ? `更新于 ${fmtStamp(it.at)}` : ""}</span>
                <div className="wb-actions">
                  <button type="button" onClick={() => startEdit(it)}>编辑</button>
                  <button type="button" onClick={() => void openApply(it)}>填入模型</button>
                  <button type="button" className={confirmDel === it.id ? "danger" : "ghost"}
                          onClick={() => void removeKey(it)}>
                    {confirmDel === it.id ? "确认删除？" : "删除"}
                  </button>
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
