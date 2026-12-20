import {MemoryReview,type Review} from "./MemoryReview";
import {createPortal} from "react-dom";
import {originOf} from "./memoryFlight";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { ipc } from "../lib/ipc";
import type {
  KnowledgeCandidate, KnowledgeEntry, KnowledgeGraph, KnowledgeKind, KnowledgeStateMsg,
} from "../types/ipc";
import { KnowledgeGraphCanvas } from "./KnowledgeGraphCanvas";
import "./knowledge.css";

export const KIND_LABEL: Record<KnowledgeKind, string> = {
  note: "笔记", fact: "事实", decision: "决策", convention: "约定",
  goal: "目标", file: "资料", insight: "洞察",
};

const KIND_OPTIONS = Object.keys(KIND_LABEL) as KnowledgeKind[];

export const RELATION_LABEL: Record<string, string> = {
  related: "相关", mentions: "提及", depends_on: "依赖", part_of: "属于",
  decided: "决定", source: "来源", contradicts: "冲突", tagged: "标签",
};

const EMPTY_GRAPH: KnowledgeGraph = { nodes: [], edges: [] };

function fmtDate(iso: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function emptyEntryForm(scope: string): EntryForm {
  return { title: "", content: "", kind: "note", tags: "", importance: 3, pinned: false, scope };
}

interface EntryForm {
  title: string;
  content: string;
  kind: KnowledgeKind;
  tags: string;
  importance: number;
  pinned: boolean;
  scope: string;
}

function EntryModal({
  entry, projects, defaultScope, onCancel, onSubmit,
}: {
  entry?: KnowledgeEntry;
  projects: { id: string; name: string }[];
  defaultScope: string;
  onCancel: () => void;
  onSubmit: (form: EntryForm) => void;
}) {
  const [form, setForm] = useState<EntryForm>(() => entry ? {
    title: entry.title, content: entry.content, kind: entry.kind,
    tags: entry.tags.join(", "), importance: entry.importance, pinned: entry.pinned, scope: entry.scope,
  } : emptyEntryForm(defaultScope));
  const [touched, setTouched] = useState(false);
  const editing = !!entry;
  function submit(ev: FormEvent) {
    ev.preventDefault();
    setTouched(true);
    if (!form.title.trim()) return;
    onSubmit(form);
  }
  return (
    <div className="kb-modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onCancel(); }}>
      <form className="kb-modal" role="dialog" aria-modal="true" aria-label={editing ? "编辑知识条目" : "新建知识条目"} onSubmit={submit}>
        <header className="kb-modal-head">
          <div>
            <span className="kb-eyebrow">{editing ? "EDIT ENTRY" : "NEW ENTRY"}</span>
            <h3>{editing ? "编辑知识条目" : "新建知识条目"}</h3>
          </div>
          <button type="button" className="kb-icon-btn" aria-label="关闭" onClick={onCancel}>×</button>
        </header>
        <div className="kb-modal-body">
          <label className="kb-field">
            <span>标题</span>
            <input aria-label="条目标题" value={form.title} autoFocus maxLength={120}
              placeholder="例如：发布前必须同步随包 Python 副本"
              onChange={(e) => setForm({ ...form, title: e.target.value })} />
            {touched && !form.title.trim() && <small className="kb-field-err">标题不能为空</small>}
          </label>
          <div className="kb-form-grid">
            <label className="kb-field">
              <span>类型</span>
              <select aria-label="条目类型" value={form.kind}
                onChange={(e) => setForm({ ...form, kind: e.target.value as KnowledgeKind })}>
                {KIND_OPTIONS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
              </select>
            </label>
            <label className="kb-field">
              <span>重要度</span>
              <select aria-label="重要度" value={form.importance}
                onChange={(e) => setForm({ ...form, importance: Number(e.target.value) })}>
                {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{"★".repeat(n)}{"☆".repeat(5 - n)}</option>)}
              </select>
            </label>
            <label className="kb-field">
              <span>归属</span>
              <select aria-label="归属范围" value={form.scope} disabled={editing}
                onChange={(e) => setForm({ ...form, scope: e.target.value })}>
                <option value="global">个人知识库</option>
                {projects.map((p) => <option key={p.id} value={p.id}>项目 · {p.name}</option>)}
              </select>
            </label>
          </div>
          <label className="kb-field">
            <span>标签 <em>逗号分隔，可留空</em></span>
            <input aria-label="标签" value={form.tags} placeholder="发布, 约定, 前端"
              onChange={(e) => setForm({ ...form, tags: e.target.value })} />
          </label>
          <label className="kb-field">
            <span>内容 <em>Markdown / 纯文本</em></span>
            <textarea aria-label="条目内容" rows={9} value={form.content} maxLength={20000}
              placeholder="写下决策背景、约定细节、关键文件路径或踩过的坑……提及其他条目的标题时会自动建立关系。"
              onChange={(e) => setForm({ ...form, content: e.target.value })} />
          </label>
          <label className="kb-check">
            <input type="checkbox" checked={form.pinned}
              onChange={(e) => setForm({ ...form, pinned: e.target.checked })} />
            <span>置顶（每次对话都会优先注入模型上下文）</span>
          </label>
        </div>
        <footer className="kb-modal-foot">
          <button type="button" onClick={onCancel}>取消</button>
          <button type="submit" className="kb-primary">{editing ? "保存修改" : "保存条目"}</button>
        </footer>
      </form>
    </div>
  );
}

function ImportModal({
  projects, defaultScope, onCancel, onSubmit,
}: {
  projects: { id: string; name: string }[];
  defaultScope: string;
  onCancel: () => void;
  onSubmit: (text: string, scope: string, tags: string, kind: string) => void;
}) {
  const [text, setText] = useState("");
  const [scope, setScope] = useState(defaultScope);
  const [tags, setTags] = useState("");
  const [kind, setKind] = useState("note");
  return (
    <div className="kb-modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onCancel(); }}>
      <form className="kb-modal" role="dialog" aria-modal="true" aria-label="导入知识"
        onSubmit={(e) => { e.preventDefault(); if (text.trim()) onSubmit(text, scope, tags, kind); }}>
        <header className="kb-modal-head">
          <div>
            <span className="kb-eyebrow">IMPORT</span>
            <h3>导入文本 / Markdown</h3>
          </div>
          <button type="button" className="kb-icon-btn" aria-label="关闭" onClick={onCancel}>×</button>
        </header>
        <div className="kb-modal-body">
          <p className="kb-import-hint">
            带 <code># 标题</code> 的 Markdown 会按标题拆成多条；普通文本按空行分段，每段一条（首行作为标题）。
            同一批条目共享标签，标题互相提及会自动连线。
          </p>
          <div className="kb-form-grid">
            <label className="kb-field">
              <span>归属</span>
              <select aria-label="导入归属" value={scope} onChange={(e) => setScope(e.target.value)}>
                <option value="global">个人知识库</option>
                {projects.map((p) => <option key={p.id} value={p.id}>项目 · {p.name}</option>)}
              </select>
            </label>
            <label className="kb-field">
              <span>类型</span>
              <select aria-label="导入类型" value={kind} onChange={(e) => setKind(e.target.value)}>
                {KIND_OPTIONS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
              </select>
            </label>
          </div>
          <label className="kb-field">
            <span>标签 <em>逗号分隔</em></span>
            <input aria-label="导入标签" value={tags} placeholder="项目, 调研"
              onChange={(e) => setTags(e.target.value)} />
          </label>
          <label className="kb-field">
            <span>内容</span>
            <textarea aria-label="导入内容" rows={11} value={text} autoFocus
              placeholder={"# 项目架构\nYoAi 是桌面端 AI Agent……\n\n# 发布流程\n提交、同步随包副本、打包……"}
              onChange={(e) => setText(e.target.value)} />
          </label>
        </div>
        <footer className="kb-modal-foot">
          <button type="button" onClick={onCancel}>取消</button>
          <button type="submit" className="kb-primary" disabled={!text.trim()}>开始导入</button>
        </footer>
      </form>
    </div>
  );
}

const modes=["图谱","列表","时间线"];
export function KnowledgePage({dark=false,motion=true,sessions=[],openSession}:{
  dark?:boolean;motion?:boolean;sessions?:{id:string;name:string}[];openSession?:(id:string)=>void
}={}) {
  const [forget,forgetKeys]=useState<string[]>([]);
  const [review,reviewing]=useState<Review|null>(null);
  const [mode,changeMode]=useState(()=>{
    try{return modes.find(v=>v===localStorage.getItem("yoai-kb-view"))??modes[0]}catch{return modes[0]}
  });
  const [leaving,setLeaving]=useState<Record<string,string>>({});
  const graphMode=mode==="图谱";
  const [scope, setScope] = useState("");
  const [data, setData] = useState<KnowledgeStateMsg | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [tagFilter, setTagFilter] = useState("");
  const [modal, setModal] = useState<
    | { kind: "entry"; entry?: KnowledgeEntry }
    | { kind: "import" }
    | { kind: "inbox" }
    | { kind: "delete"; entry: KnowledgeEntry }
    | null
  >(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const [focusRequest, setFocusRequest] = useState<{ id: string; nonce: number } | null>(null);
  const [linkTarget, setLinkTarget] = useState("");
  const [linkRelation, setLinkRelation] = useState("related");
  const refreshScope=useRef(false);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;

  useEffect(() => {
    const off = ipc.onMessage((msg) => {
      if (msg.type === "error" && msg.stage === "knowledge") {
        setLeaving({});
        setNotice({ ok: false, text: msg.message });
      } else if (msg.type === "knowledge.state") {
        if(msg.scope!==scopeRef.current&&!msg.error){
          if(refreshScope.current)void ipc.getKnowledgeState(scopeRef.current);
          refreshScope.current=false;
          return;
        }
        refreshScope.current=false;
        setLeaving({});
        setData(msg);
        if (msg.error) setNotice({ ok: false, text: msg.error });
        else if (typeof msg.imported === "number" && msg.imported > 0) {
          setNotice({ ok: true, text: `已导入 ${msg.imported} 条知识` });
        }
      } else if (msg.type === "knowledge.ack") {
        refreshScope.current=msg.ok;
        if(!msg.ok)setLeaving({});
        if (msg.message) setNotice({ ok: msg.ok, text: msg.message });
        if (msg.ok && msg.command === "knowledge.add" && msg.id) {
          setSelectedId(msg.id);
          setFocusRequest({ id: msg.id, nonce: Date.now() });
          setModal(null);
        }
        if (msg.ok && msg.command === "knowledge.update") setModal(null);
        if (msg.ok && msg.command === "knowledge.import") setModal(null);
        if (msg.ok && msg.command === "knowledge.delete") {
          setSelectedId(null);
          setModal((prev) => (prev?.kind === "delete" ? null : prev));
        }
      } else if (msg.type === "knowledge.changed") {
        if (msg.message) setNotice({ ok: true, text: msg.message });
        void ipc.getKnowledgeState(scopeRef.current);
      }
    });
    void ipc.getKnowledgeState(scopeRef.current);
    return off;
  }, []);

  useEffect(() => {
    if (!notice) return;
    const t = window.setTimeout(() => setNotice(null), 4200);
    return () => window.clearTimeout(t);
  }, [notice]);

  const entries = data?.entries ?? [];
  const projects = data?.projects ?? [];
  const candidates = data?.candidates ?? [];
  const graph = data?.graph ?? EMPTY_GRAPH;
  const edges = data?.edges ?? [];
  const stats = data?.stats ?? { entries: 0, shown: 0, edges: 0, tags: 0 };

  // 收件箱里的候选处理完后自动收起弹窗
  useEffect(() => {
    if (modal?.kind === "inbox" && candidates.length === 0) setModal(null);
  }, [modal, candidates.length]);

  const scopeName = useMemo(() => {
    const map = new Map<string, string>([["", "全部"], ["global", "个人知识库"]]);
    for (const p of projects) map.set(p.id, p.name);
    return map;
  }, [projects]);

  async function acceptCandidate(c: KnowledgeCandidate) {
    await depart(c,true);
  }

  async function dismissCandidate(c: KnowledgeCandidate) {
    await depart(c,false);
  }

  async function depart(c:KnowledgeCandidate,keep:boolean){
    const target=scopeRef.current;
    setLeaving(prev=>({...prev,[c.id]:keep?"keep":"discard"}));
    if(motion&&window.matchMedia&&!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)
      await new Promise(resolve=>setTimeout(resolve,340));
    try{
      if(keep)await ipc.acceptKnowledgeCandidate(c.id,target);
      else await ipc.dismissKnowledgeCandidate(c.id,target);
    }catch(error){setLeaving({});setNotice({ok:false,text:String(error)})}
  }

  const allTags = useMemo(() => {
    const counts = new Map<string, number>();
    for (const e of entries) for (const t of e.tags) counts.set(t, (counts.get(t) ?? 0) + 1);
    return Array.from(counts.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [entries]);

  const q = query.trim().toLowerCase();
  const filtered = useMemo(() => {
    return entries.filter((e) => {
      if (kindFilter && e.kind !== kindFilter) return false;
      if (tagFilter && !e.tags.includes(tagFilter)) return false;
      if (!q) return true;
      return e.title.toLowerCase().includes(q) || e.content.toLowerCase().includes(q)
        || e.tags.some((t) => t.toLowerCase().includes(q));
    });
  }, [entries, kindFilter, tagFilter, q]);

  const highlightIds = useMemo(() => {
    if (!q && !kindFilter && !tagFilter) return null;
    return new Set(filtered.map((e) => e.id));
  }, [filtered, q, kindFilter, tagFilter]);

  const selectedEntry = selectedId ? entries.find((e) => e.id === selectedId) ?? null : null;
  const origin=selectedEntry?originOf(selectedEntry.id):null;
  const session=sessions.find(s=>s.id===origin);
  const byTime=mode==="时间线";
  const ordered=byTime?[...filtered].sort((a,b)=>Date.parse(b.created_at)-Date.parse(a.created_at)):filtered;
  const day=(e:KnowledgeEntry)=>e.created_at?new Date(e.created_at).toLocaleDateString("zh-CN",{year:"numeric",month:"long",day:"numeric"}):"日期未知";
  const selectedNode = selectedId ? graph.nodes.find((n) => n.id === selectedId) ?? null : null;
  const selectedTag = selectedNode?.kind === "tag" ? selectedNode.tags[0] ?? null : null;
  const selectedTagEntries = selectedTag
    ? entries.filter((e) => e.tags.includes(selectedTag)) : [];

  const selectedEdges = useMemo(() => {
    if (!selectedId) return [];
    return edges.filter((e) => e.source === selectedId || e.target === selectedId);
  }, [edges, selectedId]);

  function switchScope(next: string) {
    if (next === scope) return;
    scopeRef.current=next;
    setScope(next);
    setSelectedId(null);
    setTagFilter("");
    setKindFilter("");
    void ipc.getKnowledgeState(next);
  }

  function selectEntry(id: string | null, focus = false) {
    setSelectedId(id);
    if (id && focus) setFocusRequest({ id, nonce: Date.now() });
  }

  function defaultScopeForCreate(): string {
    if (scope === "global" || projects.some((p) => p.id === scope)) return scope;
    return "global";
  }

  function submitEntry(form: EntryForm) {
    if (modal?.kind !== "entry") return;
    if (modal.entry) {
      void ipc.updateKnowledge({
        id: modal.entry.id, title: form.title.trim(), content: form.content,
        kind: form.kind, tags: form.tags, importance: form.importance, pinned: form.pinned,
      });
    } else {
      void ipc.addKnowledge({
        title: form.title.trim(), content: form.content, kind: form.kind,
        tags: form.tags, importance: form.importance, pinned: form.pinned, scope: form.scope,
      });
    }
  }

  function submitLink() {
    if (!selectedEntry || !linkTarget) return;
    void ipc.linkKnowledge(selectedEntry.id, linkTarget, linkRelation, scope);
    setLinkTarget("");
  }

  const scopeTabs: { id: string; label: string }[] = [
    { id: "", label: "全部" },
    { id: "global", label: "个人知识库" },
    ...(projects.length ? projects.map((p) => ({ id: p.id, label: p.name })) : []),
  ];

  return (
    <div className="kb-page" data-night={dark} data-motion={motion} data-view={mode}>
      <header className="kb-head">
        <div className="kb-title">
          <span className="kb-eyebrow">{dark?"记忆星海":"水墨古树"}</span>
          <h2>项目记忆</h2>

        </div>
        <div className="kb-head-actions">
          <div className="kb-search">
            <svg aria-hidden="true" viewBox="0 0 24 24" width="15" height="15" fill="none"
              stroke="currentColor" strokeWidth="1.7" strokeLinecap="round">
              <circle cx="11" cy="11" r="6.5" /><path d="M16 16l4.5 4.5" />
            </svg>
            <input aria-label="搜索知识" placeholder="搜索标题、内容或标签…" value={query}
              onChange={(e) => setQuery(e.target.value)} />
            {query && <button type="button" aria-label="清空搜索" onClick={() => setQuery("")}>×</button>}
          </div>
          {(scope === "" || scope === "global") && (
            <button type="button" className="kb-ghost" title="把个人档案里的事实回填为知识条目（可重复执行，按标题去重）"
              onClick={() => { void ipc.backfillPersonalFacts("global"); }}>回填个人事实</button>
          )}
          <button type="button" className="kb-ghost" disabled={!data} onClick={()=>reviewing({kind:"待整理",items:[]})}>待整理</button>
          {candidates.length > 0 && (
            <button type="button" className="kb-inbox-pill" aria-label={`待确认候选 ${candidates.length} 条`}
              onClick={() => setModal({ kind: "inbox" })}>
              <span className="kb-inbox-dot" />待确认 {candidates.length}
            </button>
          )}
          <button type="button" className="kb-ghost" onClick={() => setModal({ kind: "import" })}>导入</button>
          <button type="button" className="kb-primary" onClick={() => setModal({ kind: "entry" })}>＋ 新建条目</button>
        </div>
      </header>

      <div className="kb-toolbar">
        <div className="kb-scope-tabs" role="tablist" aria-label="知识范围">
          {scopeTabs.map((t) => (
            <button key={t.id || "all"} type="button" role="tab" aria-selected={scope === t.id}
              className={scope === t.id ? "active" : ""} onClick={() => switchScope(t.id)}>
              {t.label}
            </button>
          ))}
        </div>
        <div className="kb-stats" aria-label="知识库统计">
          <span><b>{scope?entries.length:stats.entries}</b> 条目</span>
          <span><b>{stats.edges}</b> 关系</span>
          <span><b>{stats.tags}</b> 标签</span>
          {candidates.length > 0 && <span><b>{candidates.length}</b> 待确认</span>}
        </div>
      </div>

      <div className="kb-view-tabs" role="group" aria-label="记忆视图">
        {modes.map(v=><button key={v} type="button" aria-pressed={mode===v} onClick={()=>{
          changeMode(v);if(selectedTag)setSelectedId(null);
          try{localStorage.setItem("yoai-kb-view",v)}catch{/* use in-memory choice */}
        }}>{v}</button>)}
        {entries.length>=400&&<small>仅显示置顶及最近更新的 400 条</small>}
      </div>
      <div className="kb-body" data-detail={!!selectedEntry}>
        {graphMode&&<>
        <section className="kb-graph-panel" aria-label="关系图谱">
          <div className="kb-graph-aura" aria-hidden="true" />
          <KnowledgeGraphCanvas dark={dark} motion={motion}
            graph={graph}
            selectedId={selectedId}
            highlightIds={highlightIds}
            focusRequest={focusRequest}
            onSelect={(id) => { setSelectedId(id); setLinkTarget(""); }}
          />
          {graph.truncated && (
            <div className="kb-graph-note">节点较多，仅展示最近 {graph.nodes.filter((n) => n.kind === "entry").length} 个条目</div>
          )}
          <div className="kb-graph-hint">拖动探索 · 滚轮缩放 · 双击复位</div>
        </section></>}

        <aside className="kb-side" aria-label="知识详情">
          {selectedTag ? (
            <div className="kb-detail">
              <button type="button" className="kb-back" onClick={() => setSelectedId(null)}>← 返回概览</button>
              <span className="kb-tag-pill large">#{selectedTag}</span>
              <h3>{selectedTag}</h3>
              <p className="kb-muted">标签枢纽 · 关联 {selectedTagEntries.length} 条知识</p>
              <ul className="kb-neighbor-list">
                {selectedTagEntries.map((e) => (
                  <li key={e.id}>
                    <button type="button" onClick={() => selectEntry(e.id, true)}>
                      <span className={`kb-kind-dot k-${e.kind}`} />
                      <span>{e.title}</span>
                      <small>{KIND_LABEL[e.kind]}</small>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ) : selectedEntry ? (
            <div className="kb-detail">
              <button type="button" className="kb-back" onClick={() => setSelectedId(null)}>← 返回概览</button>
              <div className="kb-detail-top">
                <span className={`kb-kind k-${selectedEntry.kind}`}>{KIND_LABEL[selectedEntry.kind]}</span>
                <span className="kb-scope-badge">{scopeName.get(selectedEntry.scope) ?? "项目"}</span>
                {selectedEntry.pinned && <span className="kb-pin-badge">置顶</span>}
                <span className="kb-stars" title={`重要度 ${selectedEntry.importance}/5`}>
                  {"★".repeat(selectedEntry.importance)}
                  <i>{"★".repeat(5 - selectedEntry.importance)}</i>
                </span>
              </div>
              <h3>{selectedEntry.title}</h3>
              {selectedEntry.content
                ? <div className="kb-content">{selectedEntry.content}</div>
                : <p className="kb-muted">（这条记忆还没有正文）</p>}
              {selectedEntry.tags.length > 0 && (
                <div className="kb-tags">
                  {selectedEntry.tags.map((t) => (
                    <button key={t} type="button" className="kb-tag-pill" title={`筛选 #${t}`}
                      onClick={() => { setTagFilter(tagFilter === t ? "" : t); }}>
                      #{t}
                    </button>
                  ))}
                </div>
              )}
              <div className="kb-meta-line">
                收录于 {fmtDate(selectedEntry.created_at)} · 更新于 {fmtDate(selectedEntry.updated_at)}<br/>
                来源 · {({manual:"手动录入",agent:"智能体保存",auto:"对话收录",import:"导入资料"} as Record<string,string>)[selectedEntry.source]||selectedEntry.source||"未记录"}
                {session&&openSession?<button className="kb-origin" onClick={()=>openSession(session.id)}>回到会话 · {session.name} ↗</button>:<span> · 无可用会话链接</span>}
              </div>
              {selectedEntry.paused&&<p className="kb-muted">存在冲突 · 已暂停用于回答</p>}
              {selectedEntry.origins?.map(id=>{
                const source=sessions.find(s=>s.id===originOf(id));
                return id!==selectedEntry.id&&source&&openSession?<button key={id} className="kb-origin" onClick={()=>openSession(source.id)}>合并来源 · {source.name} ↗</button>:null;
              })}
              {!!selectedEntry.fact_keys?.length&&<small className="kb-muted">关联个人事实 · {selectedEntry.fact_keys.join("、")}{selectedEntry.fact_keys.some(k=>data?.personal?.find(f=>f.key===k)?.value!==selectedEntry.content)?" · 待核对":""}</small>}
              <div className="kb-detail-actions">
                <button type="button" onClick={()=>reviewing({kind:"纠正",items:[selectedEntry]})}>纠正</button>
                <button type="button" onClick={()=>reviewing({kind:"历史",items:[selectedEntry]})}>历史</button>
                <button type="button" onClick={() => setModal({ kind: "entry", entry: selectedEntry })}>编辑</button>
                <button type="button" onClick={() => {
                  void ipc.updateKnowledge({ id: selectedEntry.id, pinned: !selectedEntry.pinned });
                }}>{selectedEntry.pinned ? "取消置顶" : "置顶"}</button>
                <button type="button" className="kb-danger" onClick={() => {forgetKeys([]);setModal({ kind: "delete", entry: selectedEntry })}}>删除</button>
              </div>

              <section className="kb-relations">
                <h4>关系 <small>{selectedEdges.length}</small></h4>
                {selectedEdges.length === 0 && <p className="kb-muted">还没有显式关系；正文提到其他条目标题会自动连接。</p>}
                <ul className="kb-neighbor-list">
                  {selectedEdges.map((edge) => {
                    const otherId = edge.source === selectedEntry.id ? edge.target : edge.source;
                    const other = entries.find((e) => e.id === otherId);
                    if (!other) return null;
                    return (
                      <li key={edge.id}>
                        <button type="button" className="kb-neighbor-main" onClick={() => selectEntry(other.id, true)}>
                          <span className={`kb-kind-dot k-${other.kind}`} />
                          <span>{other.title}</span>
                          <small>{RELATION_LABEL[edge.relation] ?? edge.relation}</small>
                        </button>
                        <button type="button" className="kb-unlink" aria-label={`删除与 ${other.title} 的关系`}
                          title="删除关系" onClick={() => { void ipc.unlinkKnowledge(edge.id, scope); }}>×</button>
                      </li>
                    );
                  })}
                </ul>
                <div className="kb-link-form">
                  <select aria-label="关联到条目" value={linkTarget} onChange={(e) => setLinkTarget(e.target.value)}>
                    <option value="">关联到…</option>
                    {entries.filter((e) => e.id !== selectedEntry.id).map((e) => (
                      <option key={e.id} value={e.id}>{e.title}</option>
                    ))}
                  </select>
                  <select aria-label="关系类型" value={linkRelation} onChange={(e) => setLinkRelation(e.target.value)}>
                    {["related", "depends_on", "part_of", "decided", "source", "contradicts"].map((r) => (
                      <option key={r} value={r}>{RELATION_LABEL[r]}</option>
                    ))}
                  </select>
                  <button type="button" disabled={!linkTarget} onClick={submitLink}>添加关系</button>
                </div>
              </section>
            </div>
          ) : null}
          {(!graphMode||(!selectedEntry&&!selectedTag))&&(
            <div className="kb-browse">
              <div className="kb-browse-head">
                <h3>知识条目 <small>{filtered.length}{filtered.length !== entries.length ? ` / ${entries.length}` : ""}</small></h3>
                <button type="button" className="kb-icon-btn" title="刷新" aria-label="刷新知识库"
                  onClick={() => { void ipc.getKnowledgeState(scope); }}>↻</button>
              </div>
              <div className="kb-filters">
                <select aria-label="按类型筛选" value={kindFilter} onChange={(e) => setKindFilter(e.target.value)}>
                  <option value="">全部类型</option>
                  {KIND_OPTIONS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
                </select>
                <select aria-label="按标签筛选" value={tagFilter} onChange={(e) => setTagFilter(e.target.value)}>
                  <option value="">全部标签</option>
                  {allTags.map(([t, count]) => <option key={t} value={t}>#{t}（{count}）</option>)}
                </select>
                {(kindFilter || tagFilter) && (
                  <button type="button" className="kb-clear-filters" onClick={() => { setKindFilter(""); setTagFilter(""); }}>
                    清除筛选
                  </button>
                )}
              </div>
              {filtered.length === 0 ? (
                <div className="kb-side-empty">
                  {entries.length === 0 ? (
                    <>
                      <span className="kb-empty-mark">✦</span>
                      <strong>还没有知识条目</strong>
                      <p>在对话里让 YoAi 记住项目决策，或手动新建 / 导入 Markdown 资料。</p>
                      <div className="kb-empty-actions">
                        <button type="button" className="kb-primary" onClick={() => setModal({ kind: "entry" })}>新建第一条</button>
                        <button type="button" className="kb-ghost" onClick={() => setModal({ kind: "import" })}>导入资料</button>
                      </div>
                    </>
                  ) : (
                    <>
                      <strong>没有匹配的条目</strong>
                      <p>试试换关键词，或清除类型 / 标签筛选。</p>
                      <button type="button" className="kb-ghost" onClick={() => {
                        setQuery(""); setKindFilter(""); setTagFilter("");
                      }}>清除搜索与筛选</button>
                    </>
                  )}
                </div>
              ) : (
                <ul className="kb-entry-list">
                  {ordered.map((e,i) => (
                    <li key={e.id}>
                      {byTime&&(!i||day(e)!==day(ordered[i-1]!))&&<h4>{day(e)}</h4>}
                      <button type="button" className={selectedId === e.id ? "active" : ""}
                        onClick={() => selectEntry(e.id, true)}>
                        <span className="kb-entry-row">
                          <span className={`kb-kind-dot k-${e.kind}`} />
                          <strong>{e.title}</strong>{e.paused&&<small>已暂停</small>}
                          {e.pinned && <span className="kb-mini-pin" title="置顶">◆</span>}
                        </span>
                        {e.content && <span className="kb-entry-snippet">{e.content.replace(/\s+/g, " ").slice(0, 74)}</span>}
                        <span className="kb-entry-meta">
                          <span>{KIND_LABEL[e.kind]}</span>
                          {scope === "" && <span>{scopeName.get(e.scope) ?? "项目"}</span>}
                          {e.tags.slice(0, 3).map((t) => <span key={t} className="kb-mini-tag">#{t}</span>)}
                          <em>{fmtDate(byTime?e.created_at:e.updated_at)}</em>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </aside>
      </div>



      {review&&data&&createPortal(<MemoryReview data={data} initial={review} dark={dark} motion={motion}
        close={()=>reviewing(null)} openSession={sid=>{
          if(sessions.some(s=>s.id===sid))openSession?.(sid);else setNotice({ok:false,text:"来源会话已不存在"})
        }}
        inbox={()=>{reviewing(null);setModal({kind:"inbox"})}}
        done={id=>{reviewing(null);selectEntry(id,true)}}/>,document.body)}
      {notice && (
        <div className={`kb-notice ${notice.ok ? "ok" : "err"}`} role="status">{notice.text}</div>
      )}

      {modal?.kind === "entry" && (
        <EntryModal entry={modal.entry} projects={projects} defaultScope={defaultScopeForCreate()}
          onCancel={() => setModal(null)}
          onSubmit={submitEntry} />
      )}
      {modal?.kind === "import" && (
        <ImportModal projects={projects} defaultScope={defaultScopeForCreate()}
          onCancel={() => setModal(null)}
          onSubmit={(text, importScope, tags, kind) => { void ipc.importKnowledge(text, importScope, tags, kind); }} />
      )}
      {modal?.kind === "inbox" && (
        <div className="kb-modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) setModal(null); }}>
          <div className="kb-modal" role="dialog" aria-modal="true" aria-label="待确认知识候选">
            <header className="kb-modal-head">
              <div>
                <span className="kb-eyebrow">INBOX</span>
                <h3>待确认知识候选</h3>
              </div>
              <button type="button" className="kb-icon-btn" aria-label="关闭" onClick={() => setModal(null)}>×</button>
            </header>
            <div className="kb-modal-body">
              <p className="kb-import-hint">
                这里汇集所有项目和个人候选。保留后才会写入对应范围，全部保留将处理下方所有候选。
              </p>
              <ul className="kb-inbox-list">
                {candidates.map((c) => (
                  <li key={c.id} className="kb-inbox-item" data-exit={leaving[c.id]}>
                    <div className="kb-inbox-head">
                      <span className={`kb-kind k-${c.kind}`}>{KIND_LABEL[c.kind] ?? c.kind}</span>
                      <strong>{c.title}</strong>
                      <span className="kb-inbox-conf">{Math.round((c.confidence || 0) * 100)}%</span>
                    </div>
                    <p className="kb-inbox-content">{c.content}</p>
                    <div className="kb-inbox-meta">
                      <span>{scopeName.get(c.scope) ?? "项目"}</span>
                      {c.reason && <span>{c.reason}</span>}
                      {c.source && <span>{c.source}</span>}
                    </div>
                    <div className="kb-inbox-actions">
                      <button type="button" className="kb-ghost" disabled={Object.keys(leaving).length>0} aria-label={`丢弃 ${c.title}`}
                        onClick={() => { void dismissCandidate(c); }}>丢弃</button>
                      <button type="button" className="kb-primary" disabled={Object.keys(leaving).length>0} aria-label={`保留 ${c.title}`}
                        onClick={() => { void acceptCandidate(c); }}>保留</button>
                    </div>
                  </li>
                ))}
              </ul>
            </div>
            <footer className="kb-modal-foot">
              <button type="button" onClick={() => setModal(null)}>关闭</button>
              <button type="button" className="kb-primary" disabled={candidates.length === 0||Object.keys(leaving).length>0}
                onClick={() => { void ipc.acceptAllKnowledgeCandidates(""); }}>
                全部保留（{candidates.length}）
              </button>
            </footer>
          </div>
        </div>
      )}
      {modal?.kind === "delete" && (
        <div className="kb-modal-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) setModal(null); }}>
          <div className="kb-modal small" role="alertdialog" aria-modal="true" aria-label="删除知识条目">
            <header className="kb-modal-head">
              <div>
                <span className="kb-eyebrow">DELETE</span>
                <h3>删除知识条目？</h3>
              </div>
              <button type="button" className="kb-icon-btn" aria-label="关闭" onClick={() => setModal(null)}>×</button>
            </header>
            <div className="kb-modal-body">
              {data?.personal?.filter(f=>modal.entry.fact_keys?.includes(f.key)).map(f=><label className="kb-check" key={f.key}>
                <input type="checkbox" checked={forget.includes(f.key)} onChange={e=>forgetKeys(e.target.checked?[...forget,f.key]:forget.filter(k=>k!==f.key))}/>
                同时永久遗忘个人事实「{f.key}」 · {f.value}</label>)}
              <p className="kb-delete-text">「{modal.entry.title}」及其关联和相关版本历史会被永久删除，无法恢复。</p>
            </div>
            <footer className="kb-modal-foot">
              <button type="button" onClick={() => setModal(null)}>取消</button>
              <button type="button" className="kb-danger-solid"
                onClick={() => { if(!forget.length)void ipc.deleteKnowledge(modal.entry.id,scope);
                  else void ipc.send({v:1,type:"knowledge.revise",action:"forget",ids:[modal.entry.id],scope,
                    stamps:{[modal.entry.id]:modal.entry.stamp??""},
                    facts:Object.fromEntries(forget.map(k=>[k,data?.personal?.find(f=>f.key===k)?.stamp??""]))}); }}>确认删除</button>
            </footer>
          </div>
        </div>
      )}
    </div>
  );
}